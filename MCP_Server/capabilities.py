"""What does this Live build actually support?

Some parts of Live's Python API simply do not exist in some Live versions:
``MixerDevice.track_delay`` is missing in Live 12.4.2, ``ClipSlot.color_index``
is read-only there, and the optional Max for Live bridge is not shipped in this
build at all. Each of those used to be remembered by a private flag in the
module that happened to need it, and the user-facing prose explaining the gap
was hardcoded next to the tool that returned it.

This module is the one place that answers the question. It provides:

* named capabilities (:data:`TRACK_DELAY`, :data:`CLIP_SLOT_COLOR`,
  :data:`M4L_BRIDGE`),
* a single probe/cache mechanism (:func:`register`, :func:`get`,
  :func:`reset`) so a verdict is measured once per process unless the caller
  asks for a TTL or an explicit refresh,
* :class:`Capability`, the small structured value tools turn into their
  documented ``{"status": "unsupported", ...}`` payloads.

Nothing here connects to Live by itself: probes are supplied by the feature
module that knows how to ask (mixer, clips, m4l), and a capability may be
entirely static (see :data:`CLIP_SLOT_COLOR`).
"""

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple, Union

# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------
TRACK_DELAY = "track_delay"
CLIP_SLOT_COLOR = "clip_slot_color"
M4L_BRIDGE = "m4l_bridge"

KNOWN_CAPABILITIES = (TRACK_DELAY, CLIP_SLOT_COLOR, M4L_BRIDGE)


# ---------------------------------------------------------------------------
# The prose every user-facing payload is built from
# ---------------------------------------------------------------------------
# Moved verbatim out of tools/mixer.py and tools/clips.py: existing payload
# assertions pin these strings, so this is a move, not a rewrite.
TRACK_DELAY_REASON = (
    "Track delay compensation is not exposed by this Live version's Python API "
    "(MixerDevice.track_delay is missing in Live 12.4.2)."
)
TRACK_DELAY_WORKAROUND = "Set delay compensation in the Live UI (Track > Delay)"

CLIP_SLOT_COLOR_REASON = (
    "Clip slot color is read-only in this Live version's Python API."
)
CLIP_SLOT_COLOR_WORKAROUND = (
    "Use set_clip_color on the clip instead after it is created."
)


def is_track_delay_unsupported(message: str) -> bool:
    """True when a Live response means ``MixerDevice.track_delay`` is absent.

    Lives here rather than in the mixer tools because it is a fact about the
    Live build, not about the tool.
    """
    text = (message or "").lower()
    return "track_delay" in text or "track delay compensation" in text


class UnknownCapability(LookupError):
    """No verdict and no way to measure one: name unregistered, no probe."""

    def __init__(self, name: str):
        self.name = name
        super().__init__(
            "capability {0!r} is not registered and no probe was supplied "
            "(known: {1})".format(name, ", ".join(KNOWN_CAPABILITIES)))


# ---------------------------------------------------------------------------
# The capability value
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Capability:
    """One answer to "can this Live build do X?".

    ``reason`` explains the gap, ``workaround`` says what the user can do
    instead, and ``value`` carries the raw probe reading when the probe
    doubles as the read a tool wanted (track delay does this). ``value`` is
    only meaningful on the result of the call that performed the probe.
    """

    name: str
    supported: bool
    reason: str = ""
    workaround: str = ""
    value: Any = None

    @property
    def explanation(self) -> str:
        """The reason and workaround as the single sentence some tools emit."""
        return " ".join(part for part in (self.reason, self.workaround) if part)

    def unsupported_payload(self, **fields: Any) -> Dict[str, Any]:
        """``{"status": "unsupported", <fields>, "reason": ..., "workaround": ...}``."""
        payload: Dict[str, Any] = {"status": "unsupported"}
        payload.update(fields)
        payload["reason"] = self.reason
        payload["workaround"] = self.workaround
        return payload


# Capabilities whose verdict is a fact about the API surface rather than
# something to measure against the running Live: always unsupported here, but
# described through the same object so tools never hardcode the text.
_STATIC: Dict[str, Capability] = {
    TRACK_DELAY: Capability(TRACK_DELAY, False,
                            TRACK_DELAY_REASON, TRACK_DELAY_WORKAROUND),
    CLIP_SLOT_COLOR: Capability(CLIP_SLOT_COLOR, False,
                                CLIP_SLOT_COLOR_REASON,
                                CLIP_SLOT_COLOR_WORKAROUND),
}


# ---------------------------------------------------------------------------
# Probe/cache mechanism
# ---------------------------------------------------------------------------
# One lock covers both maps. Tool calls are already serialized upstream, and a
# probe is a short command; holding the lock across it guarantees the probe
# really runs once even if two threads (or a test) race on a cold registry.
_lock = threading.RLock()

# Sentinel distinguishing "caller did not pass ttl" (use the registered
# default) from an explicit ``ttl=None`` (this verdict never expires).
_UNSET = object()

# name -> (probe, default ttl). ``probe`` is a zero-argument callable returning
# a Capability, or a ready-made Capability for a statically known answer.
_Provider = Union[Callable[[], Capability], Capability]
_providers: Dict[str, Tuple[_Provider, Optional[float]]] = {}

# name -> (Capability, monotonic timestamp of the probe)
_cache: Dict[str, Tuple[Capability, float]] = {}


def register(name: str,
             probe: Union[Callable[[], Capability], Capability],
             ttl: Optional[float] = None) -> None:
    """Make ``name`` resolvable without passing a probe to :func:`get`.

    ``ttl`` is the expiry used by a later :func:`get` that does not pass its
    own (None means the verdict holds for the process, the default).
    """
    with _lock:
        _providers[name] = (probe, ttl)


def get(name: str,
        probe: Optional[Callable[[], Capability]] = None,
        ttl: Any = _UNSET,
        refresh: bool = False) -> Capability:
    """Return the capability for ``name``, probing only when needed.

    A cached verdict is reused for the whole process (``ttl=None``, the
    default) or until it is older than ``ttl`` seconds. ``refresh=True``
    forces a fresh probe. ``probe`` overrides the registered provider for this
    call (used when the probe needs call-specific context, such as a track
    index).

    Raises :class:`UnknownCapability` when nothing is cached, registered or
    supplied.
    """
    with _lock:
        provider = probe
        default_ttl: Optional[float] = None
        if provider is None:
            registered = _providers.get(name)
            if registered is not None:
                provider, default_ttl = registered
        effective_ttl = default_ttl if ttl is _UNSET else ttl

        entry = _cache.get(name)
        if entry is not None and not refresh:
            cached, measured_at = entry
            if (effective_ttl is None
                    or (time.monotonic() - measured_at) < effective_ttl):
                return cached

        if provider is None:
            raise UnknownCapability(name)

        capability = provider() if callable(provider) else provider
        if not isinstance(capability, Capability):
            raise TypeError(
                "capability {0!r} probed to {1!r}, expected Capability".format(
                    name, capability))
        if capability.name != name:
            raise ValueError(
                "capability {0!r} probed to a different name {1!r}".format(
                    name, capability.name))

        _cache[name] = (capability, time.monotonic())
        return capability


def peek(name: str) -> Optional[Capability]:
    """The cached (or statically described) verdict, without probing."""
    with _lock:
        entry = _cache.get(name)
        if entry is not None:
            return entry[0]
        return _STATIC.get(name)


def store(capability: Capability) -> Capability:
    """Remember a verdict measured outside :func:`get`.

    Used when a probe succeeded but the live handshake then failed: the
    failure should make later calls fail fast instead of re-probing.
    """
    with _lock:
        _cache[capability.name] = (capability, time.monotonic())
    return capability


def is_supported(name: str,
                 probe: Optional[Callable[[], Capability]] = None,
                 ttl: Any = _UNSET,
                 refresh: bool = False) -> bool:
    """Convenience wrapper: does this build support ``name`` right now?"""
    return bool(get(name, probe=probe, ttl=ttl, refresh=refresh).supported)


def reset(name: Optional[str] = None) -> None:
    """Forget cached verdicts (one capability, or all when ``name`` is None).

    Registered probes are kept: this resets measurements, not knowledge of how
    to measure. Tests and "install the device then retry" paths use it.
    """
    with _lock:
        if name is None:
            _cache.clear()
        else:
            _cache.pop(name, None)


def describe(name: str) -> Capability:
    """The static description of ``name`` (its documented reason/workaround)."""
    with _lock:
        descriptor = _STATIC.get(name)
        if descriptor is None:
            entry = _cache.get(name)
            descriptor = entry[0] if entry is not None else None
    if descriptor is None:
        raise UnknownCapability(name)
    return descriptor


def unsupported_payload(name: str, **fields: Any) -> Dict[str, Any]:
    """The documented ``{"status": "unsupported", ...}`` body for ``name``."""
    return describe(name).unsupported_payload(**fields)


def explanation(name: str) -> str:
    """The documented one-sentence explanation for ``name``."""
    return describe(name).explanation
