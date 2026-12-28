"""Show preflight — a read-only "is this set safe to play tonight?" audit.

`show_preflight` is the pre-show counterpart to `doctor`: doctor asks whether
the BRIDGE is healthy, preflight asks whether the LIVE SET is healthy. It is
strictly read-only — it only sends the read commands listed in
``_READ_COMMANDS`` and never touches a fader, scene or clip — so it is safe to
run minutes before doors, or mid-show if something sounds wrong.

Every finding is one check with its own status (``pass`` / ``warn`` / ``fail``)
and a plain-language detail. Checks are independent: a check that raises is
reported as a failed check and the rest of the report still comes back, since
a half-built report is far more useful at 7pm than a stack trace.
"""
import errno
import json
import logging
import os
import re
import socket
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from mcp.server.fastmcp import Context

from MCP_Server.tools._base import _tool_handler
from MCP_Server.connections.ableton import get_ableton_connection
import MCP_Server.state as state

logger = logging.getLogger("MCP_Server.preflight")

PASS = "pass"
WARN = "warn"
FAIL = "fail"
_STATUSES = (PASS, WARN, FAIL)

# Only these commands may ever leave this module. Anything that is not a pure
# read would make the audit unsafe to run during a show, so the list is also
# asserted in the unit tests.
_READ_COMMANDS = frozenset([
    "get_session_info",
    "get_all_tracks_info",
    "get_playing_clips",
    "get_track_routing",
    "get_track_info",
])

# A browser cache older than this is reported as stale: the device list drifts
# whenever packs are installed or Live updates.
_CACHE_STALE_SECONDS = 6 * 3600

# Track names that imply something outside Live is wired into the show. The
# house rig names these explicitly (e.g. "FX DELAY +OSC [192.168.1.3:2223]" or
# "VSync2 Group"), so an operator can see at a glance which endpoints a set
# expects to exist.
_EXTERNAL_NAME_PATTERNS = (
    re.compile(r"\[\s*\d{1,3}(?:\.\d{1,3}){3}:\d{1,5}\s*\]"),  # [ip:port]
    re.compile(r"\bOSC\b", re.IGNORECASE),
    re.compile(r"vsync|videosync", re.IGNORECASE),
    re.compile(r"ableset", re.IGNORECASE),
    re.compile(r"touchdesigner|\bNDI\b|resolume", re.IGNORECASE),
    re.compile(r"\bMIDI\b[^|]*\b(?:CC|QUE)\b", re.IGNORECASE),
)

# Version literals that must agree. Duplicated (deliberately, and narrowly)
# from tests/test_version_sync.py: the server has to be able to answer this
# question at runtime, without importing the test suite.
_VERSION_SOURCES = (
    ("pyproject.toml", r'^version\s*=\s*"([^"]+)"'),
    ("MCP_Server/version.py", r'^__version__\s*=\s*"([^"]+)"'),
    ("AbleBridgePlus/version.py", r'^SCRIPT_VERSION\s*=\s*"([^"]+)"'),
)


# ---------------------------------------------------------------------------
# Active endpoint reachability
# ---------------------------------------------------------------------------
# A track name that declares an endpoint ("FX DELAY +OSC [192.168.1.3:2223]")
# is only a wish until something answers on that address: a rig can be patched
# correctly and still have the video machine switched off. This check probes
# the declared addresses. Defaults are deliberately short - the point is an
# answer before doors, not a network monitor - and both the per-probe timeout
# and the number of probes are capped so a large set cannot stall the report.
_PROBE_TIMEOUT_S = 0.25
_PROBE_BUDGET = 8
_PROBE_TOTAL_BUDGET_S = 2.0
_PROBE_TIMEOUT_ENV = "ABLEBRIDGE_PREFLIGHT_PROBE_TIMEOUT_MS"
_PROBE_BUDGET_ENV = "ABLEBRIDGE_PREFLIGHT_PROBE_BUDGET"

REACHABLE = "reachable"
UNREACHABLE = "unreachable"
UNKNOWN = "unknown"
_ENDPOINT_STATES = (REACHABLE, UNREACHABLE, UNKNOWN)

# A minimal OSC message: address "/ping" and typetag ",", each null-padded to
# a 4-byte boundary. This is the only packet preflight emits outside Ableton,
# and it goes only to addresses a track name declares. See _probe_endpoint for
# what (little) a UDP packet can prove.
_OSC_PING = b"/ping\x00\x00\x00,\x00\x00\x00"

# Error numbers that are *positive evidence* the address is not reachable now,
# as opposed to "we did not hear back". They deserve a warning:
#
#   EHOSTUNREACH / ENETUNREACH  the kernel has no route to that host/network,
#                               i.e. the device is not on this network at all.
#   ECONNREFUSED                the host answered with a TCP RST: it is up, but
#                               nothing is listening on that port.
#   EPIPE                       on a *connected* UDP socket a write fails with
#                               EPIPE after the kernel already received an ICMP
#                               port/host-unreachable for an earlier datagram -
#                               the same evidence as ECONNREFUSED, delivered
#                               asynchronously.
#
# Deliberately NOT here: timeouts (ETIMEDOUT / socket.timeout / EAGAIN /
# EINPROGRESS), DNS failures and permission errors. A timeout means "no
# answer", and a healthy OSC service is allowed to ignore /ping, so silence is
# not evidence. A DNS or permission failure says something about *our* ability
# to look the address up or open a socket, not about the device. Those stay
# ``unknown`` and never affect the verdict.
_UNREACHABLE_ERRNO_LABELS: Dict[int, str] = {}
for _errno_name, _errno_label in (
        ("EHOSTUNREACH", "host unreachable"),
        ("ENETUNREACH", "network unreachable"),
        ("ECONNREFUSED", "connection refused"),
        ("EPIPE", "broken pipe (icmp unreachable)")):
    _errno_value = getattr(errno, _errno_name, None)
    if _errno_value is not None:
        _UNREACHABLE_ERRNO_LABELS[_errno_value] = _errno_label

_DEFINITIVE_UNREACHABLE_ERRNOS = frozenset(_UNREACHABLE_ERRNO_LABELS)

# TCP refusal only proves there is no TCP *listener*. An OSC/NDI/Resolume-style
# service may be UDP-only and perfectly alive, so on the TCP phase only
# "the host/network has no route" is evidence of an unreachable endpoint.
_TCP_UNREACHABLE_ERRNOS = frozenset(
    getattr(errno, name) for name in ("EHOSTUNREACH", "ENETUNREACH")
    if getattr(errno, name, None) is not None
)


def _os_error_is_unreachable(error: OSError) -> bool:
    """True when an OSError is evidence of an unreachable address."""
    return getattr(error, "errno", None) in _DEFINITIVE_UNREACHABLE_ERRNOS


def _tcp_error_is_unreachable(error: OSError) -> bool:
    """True when a TCP connect error proves the host/network is unreachable.

    A TCP ECONNREFUSED is deliberately excluded: it proves only that nothing
    listens on TCP, which is normal for a healthy UDP-only OSC service.
    """
    return getattr(error, "errno", None) in _TCP_UNREACHABLE_ERRNOS


def _os_error_reason(phase: str, error: OSError) -> str:
    """Operator-facing reason for an errno that proves unreachability."""
    label = _UNREACHABLE_ERRNO_LABELS.get(
        getattr(error, "errno", None), "unreachable")
    return "{0} {1} ({2})".format(phase, label, error)


_BRACKETED_ENDPOINT_RE = re.compile(r"\[([^\[\]]+)\]")
_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
_HOSTNAME_RE = re.compile(
    r"^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")
# Bare host:port is accepted only when the host is an IPv4 literal or a dotted
# hostname. That is what makes it unambiguous: "DELAY 1:2" and "MIDI CC:3" are
# track-name noise, while "192.168.1.3:2223" and "videosync.local:9000" are
# addresses. Bracketed forms are parsed separately and lose nothing.
_BARE_ENDPOINT_RE = re.compile(
    r"(?<![\w.@-])(?P<host>(?:\d{1,3}\.){3}\d{1,3}"
    r"|(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63})"
    r":(?P<port>\d{1,5})(?!\d)")


def _parse_host_port(text: str) -> Optional[Tuple[str, int]]:
    """Turn ``host:port`` into a normalised pair, or None if it is not one."""
    host, sep, port_text = str(text).rpartition(":")
    if not sep or not port_text.isdigit():
        return None
    host = host.strip()
    if not host:
        return None
    try:
        port = int(port_text)
    except ValueError:  # defensive; isdigit() already filtered this
        return None
    if not 0 < port < 65536:
        return None
    if host == "localhost" or _IPV4_RE.match(host) or _HOSTNAME_RE.match(host):
        return host.lower(), port
    return None


def _declared_endpoints(session: Dict[str, Any]) -> List[Tuple[str, int, str]]:
    """Ordered, de-duplicated ``(host, port, declaring track name)``.

    Both ``[host:port]`` and unambiguous bare ``host:port`` forms are read;
    the same address declared by several tracks is probed only once.
    """
    found: Dict[Tuple[str, int], str] = {}
    tracks = session.get("tracks") or []
    for track in tracks:
        if not isinstance(track, dict):
            continue
        name = track.get("name")
        name = name if isinstance(name, str) else str(name or "")
        if not name:
            continue
        for match in _BRACKETED_ENDPOINT_RE.finditer(name):
            parsed = _parse_host_port(match.group(1))
            if parsed and parsed not in found:
                found[parsed] = name
        for match in _BARE_ENDPOINT_RE.finditer(name):
            parsed = _parse_host_port(match.group(0))
            if parsed and parsed not in found:
                found[parsed] = name
    return [(host, port, found[(host, port)]) for host, port in found]


def _probe_timeout() -> float:
    """Per-probe timeout in seconds: env override, else the module default."""
    raw = os.environ.get(_PROBE_TIMEOUT_ENV)
    if raw:
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = 0.0
        if value > 0:
            return value / 1000.0
    return _PROBE_TIMEOUT_S


def _probe_budget() -> int:
    """How many endpoints may be probed: env override, else the default."""
    raw = os.environ.get(_PROBE_BUDGET_ENV)
    if raw:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    return _PROBE_BUDGET


def _probe_endpoint(host: str, port: int,
                    timeout: float = _PROBE_TIMEOUT_S) -> Tuple[str, str]:
    """Probe one ``host:port`` and return ``(state, reason)``.

    Transport choice, and its honest limits:

    * OSC speaks UDP. A UDP-only service never accepts a TCP connection and
      normally will not answer an unknown ``/ping``, so silence proves nothing.
      We therefore try a TCP connect first (a success is proof that something
      accepts connections on that port) and, when that fails, send one tiny
      OSC ``/ping`` on a *connected* UDP socket. With a connected socket the
      kernel turns an ICMP unreachable into ``ECONNREFUSED``/``EPIPE``, which
      is real evidence that nothing is listening.
    * ``unreachable`` is reserved for positive evidence: on the UDP phase a
      refusal/RST or an errno in ``_DEFINITIVE_UNREACHABLE_ERRNOS``, and on
      the TCP phase only a routing failure (EHOSTUNREACH / ENETUNREACH).
      A TCP ECONNREFUSED is NOT enough on its own: a healthy UDP-only OSC
      service refuses TCP by design. A show rig that is not even on this
      network (or whose UDP port explicitly returns ICMP unreachable) is
      exactly what an operator needs to see.
    * Everything else degrades to ``unknown``: timeouts (ETIMEDOUT,
      socket.timeout, EAGAIN, EINPROGRESS), DNS failures, permission errors,
      a filtered port, or a service that simply ignores ``/ping``. ``unknown``
      never counts against the show, because a rig may legitimately use UDP
      services that do not reply.
    """
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        timeout = _PROBE_TIMEOUT_S
    tcp_timeout = max(0.02, timeout * 0.6)
    udp_timeout = max(0.02, timeout * 0.4)

    try:
        tcp_infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    except socket.gaierror as e:
        return UNKNOWN, "dns lookup failed ({0})".format(e)
    except OSError as e:
        return UNKNOWN, "address lookup failed ({0})".format(e)

    tcp_notes: List[str] = []
    definitive_negative = False
    for family, socktype, proto, _canon, sockaddr in tcp_infos[:2]:
        sock = None
        try:
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(tcp_timeout)
            sock.connect(sockaddr)
            return REACHABLE, "tcp connect accepted"
        except ConnectionRefusedError:
            # No TCP listener; could still be a healthy UDP-only service.
            tcp_notes.append("tcp refused")
        except socket.timeout:
            tcp_notes.append("tcp timed out")
        except OSError as e:
            if _tcp_error_is_unreachable(e):
                definitive_negative = True
                tcp_notes.append(_os_error_reason("tcp", e))
            else:
                tcp_notes.append("tcp error ({0})".format(e))
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    tcp_reason = ", ".join(sorted(set(tcp_notes))) or "tcp not tried"

    try:
        udp_infos = socket.getaddrinfo(host, port, 0, socket.SOCK_DGRAM)
    except OSError as e:  # gaierror is an OSError
        return UNKNOWN, "{0}; udp lookup failed ({1})".format(tcp_reason, e)

    udp_notes: List[str] = []
    for family, socktype, proto, _canon, sockaddr in udp_infos[:2]:
        sock = None
        try:
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(udp_timeout)
            sock.connect(sockaddr)
            sock.send(_OSC_PING)
            try:
                sock.recv(1024)
                return REACHABLE, "udp reply received"
            except socket.timeout:
                udp_notes.append("udp, no reply expected")
        except ConnectionRefusedError:
            definitive_negative = True
            udp_notes.append("udp icmp port unreachable")
        except socket.timeout:
            udp_notes.append("udp timed out")
        except OSError as e:
            if _os_error_is_unreachable(e):
                definitive_negative = True
                udp_notes.append(_os_error_reason("udp", e))
            else:
                udp_notes.append("udp error ({0})".format(e))
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    udp_reason = ", ".join(sorted(set(udp_notes))) or "udp not tried"
    reason = "{0}; {1}".format(tcp_reason, udp_reason)
    if definitive_negative:
        return UNREACHABLE, reason
    return UNKNOWN, reason


def _probe_safely(host: str, port: int, timeout: float) -> Tuple[str, str]:
    """_probe_endpoint with every failure folded into ``unknown``."""
    try:
        state, reason = _probe_endpoint(host, port, timeout)
    except Exception as e:  # permission, resolver, platform quirks: all unknown
        logger.debug("preflight probe of %s:%s failed", host, port, exc_info=True)
        return UNKNOWN, "probe failed ({0}: {1})".format(type(e).__name__, e)
    if state not in _ENDPOINT_STATES:
        return UNKNOWN, "probe returned an unexpected state ({0})".format(state)
    return state, str(reason)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _summarise(items: List[str], limit: int = 6) -> str:
    """Join findings for a detail string, capping the list so it stays legible."""
    items = list(items)
    if not items:
        return ""
    shown = "; ".join(items[:limit])
    if len(items) > limit:
        shown += "; (+{0} more)".format(len(items) - limit)
    return shown


def _repo_root() -> Path:
    """Repository root: MCP_Server/tools/preflight.py -> parents[2]."""
    return Path(__file__).resolve().parents[2]


def _collect_versions() -> Dict[str, Optional[str]]:
    """Read every declared release version from disk (None when unreadable)."""
    versions: Dict[str, Optional[str]] = {}
    root = _repo_root()
    for rel_path, pattern in _VERSION_SOURCES:
        try:
            text = (root / rel_path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            versions[rel_path] = None
            continue
        match = re.search(pattern, text, re.MULTILINE)
        versions[rel_path] = match.group(1) if match else None
    return versions


def _browser_cache_snapshot() -> Dict[str, Any]:
    """Cheap read of the in-memory browser cache (state only, no Ableton)."""
    try:
        with state.browser_cache_lock:
            count = len(state.browser_cache_flat)
            timestamp = state.browser_cache_timestamp
            populating = bool(state.browser_cache_populating)
    except Exception:  # never let a cache detail sink the report
        logger.debug("browser cache snapshot failed", exc_info=True)
        return {"count": 0, "age_seconds": None, "populating": False}
    return {
        "count": count,
        "age_seconds": (time.time() - timestamp) if timestamp else None,
        "populating": populating,
    }


# ---------------------------------------------------------------------------
# Session snapshot (read-only, one batched pass)
# ---------------------------------------------------------------------------

def _collect_session() -> Dict[str, Any]:
    """Gather everything the checks need, tolerating partial failure.

    Top-level command failures are recorded in ``fetch_errors`` and degrade the
    ``session_data`` check; a single track that cannot be read is recorded per
    track and only degrades the checks that depend on it.
    """
    data: Dict[str, Any] = {
        "session_info": {},
        "tracks": [],
        "routing": {},
        "track_details": {},
        "playing_clips": [],
        "fetch_errors": [],
        "unread_tracks": [],
    }

    try:
        ableton = get_ableton_connection()
    except Exception as e:
        data["fetch_errors"].append("ableton_connection: {0}".format(e))
        return data

    def _send(command: str, params: Optional[Dict[str, Any]] = None):
        if command not in _READ_COMMANDS:  # defence in depth; never expected
            raise RuntimeError("preflight may not send {0}".format(command))
        result = ableton.send_command(command, params or {})
        return result if isinstance(result, dict) else {}

    top_level = (
        ("get_session_info", "session_info"),
        ("get_all_tracks_info", "tracks_payload"),
        ("get_playing_clips", "playing"),
    )
    payloads: Dict[str, Any] = {}
    for command, key in top_level:
        try:
            payloads[key] = _send(command)
        except Exception as e:
            logger.warning("preflight: %s failed: %s", command, e)
            data["fetch_errors"].append("{0}: {1}".format(command, e))
            payloads[key] = {}

    data["session_info"] = payloads.get("session_info") or {}

    tracks_payload = payloads.get("tracks_payload") or {}
    tracks = tracks_payload.get("tracks") if isinstance(tracks_payload, dict) else tracks_payload
    data["tracks"] = tracks if isinstance(tracks, list) else []

    playing = payloads.get("playing") or {}
    clips = playing.get("playing_clips") if isinstance(playing, dict) else playing
    data["playing_clips"] = clips if isinstance(clips, list) else []

    # Per-track reads: routing for the routing check, clip slots for the
    # content check. Both are read-only and individually guarded.
    for track in data["tracks"]:
        index = track.get("index")
        if index is None:
            continue
        try:
            routing = _send("get_track_routing", {"track_index": index})
            if routing:
                data["routing"][index] = routing
        except Exception as e:
            data["unread_tracks"].append("{0} ({1}): routing unreadable".format(
                track.get("name"), e))
        if track.get("is_group_track"):
            # Group tracks cannot hold clips, so skip the extra round trip.
            continue
        try:
            detail = _send("get_track_info", {"track_index": index})
            slots = detail.get("clip_slots") or []
            data["track_details"][index] = {
                "clip_count": sum(1 for s in slots if s.get("has_clip")),
            }
        except Exception as e:
            data["unread_tracks"].append("{0} ({1}): clip slots unreadable".format(
                track.get("name"), e))

    return data


# ---------------------------------------------------------------------------
# Checks — each takes the snapshot and returns {status, detail}
# ---------------------------------------------------------------------------

def _check_session_data(session: Dict[str, Any]) -> Dict[str, str]:
    """Did the read pass actually get the data the other checks need?"""
    errors = session.get("fetch_errors") or []
    tracks = session.get("tracks") or []
    if not errors:
        return {"status": PASS,
                "detail": "{0} tracks, {1} playing clips read from Ableton".format(
                    len(tracks), len(session.get("playing_clips") or []))}
    if not tracks:
        return {"status": FAIL,
                "detail": "session data unavailable: {0}".format(_summarise(errors))}
    return {"status": WARN,
            "detail": "partial session data: {0}".format(_summarise(errors))}


def _check_group_track_devices(session: Dict[str, Any]) -> Dict[str, str]:
    """Group tracks holding devices process the summed child signal."""
    offenders: List[str] = []
    for track in session.get("tracks") or []:
        if not track.get("is_group_track"):
            continue
        devices = track.get("devices") or []
        if devices:
            names = [d.get("name") or d.get("class_name") or "device" for d in devices]
            offenders.append("{0} -> {1}".format(track.get("name"), ", ".join(names)))
    if offenders:
        return {"status": WARN,
                "detail": "devices loaded on group/bus tracks (they process the "
                          "summed child signal): {0}".format(_summarise(offenders))}
    return {"status": PASS, "detail": "no devices on group/bus tracks"}


def _check_output_routing(session: Dict[str, Any]) -> Dict[str, str]:
    """Missing output routing, or routing to a target Live no longer offers.

    Ableton keeps a track's saved output even after the target disappears
    (renamed group, unplugged interface), so "type not in available types" is
    the read-only signal that a track is routed into the void. A MIDI track
    with no audio output is normal (control/lyrics tracks), so it is reported
    without being flagged; an audio or group track with no output is a warning.
    """
    tracks = session.get("tracks") or []
    routing = session.get("routing") or {}
    missing: List[str] = []
    stale: List[str] = []
    unread: List[str] = []
    silent_midi: List[str] = []

    for track in tracks:
        index = track.get("index")
        name = track.get("name")
        info = routing.get(index)
        if not isinstance(info, dict):
            unread.append(str(name))
            continue
        current = info.get("output_routing_type")
        available = [a for a in (info.get("available_output_types") or []) if a]
        is_midi = bool(track.get("is_midi") or track.get("is_midi_track"))
        if not current:
            missing.append("{0}: no output routing".format(name))
        elif current == "No Output":
            if is_midi:
                silent_midi.append(str(name))
            else:
                missing.append("{0}: no output routing".format(name))
        elif current == "Sends Only":
            continue  # deliberate parallel-FX routing, not a fault
        elif available and current not in available:
            stale.append("{0}: '{1}' is not an available output".format(name, current))

    if stale:
        return {"status": FAIL,
                "detail": "tracks routed to a target Live does not offer: "
                          "{0}".format(_summarise(stale))}
    if missing or unread:
        parts = []
        if missing:
            parts.append(_summarise(missing))
        if unread:
            parts.append("routing unreadable for: {0}".format(_summarise(unread)))
        return {"status": WARN, "detail": " | ".join(parts)}
    detail = "all {0} tracks route to a valid output".format(len(tracks))
    if silent_midi:
        detail += " ({0} silent MIDI track(s): {1})".format(
            len(silent_midi), _summarise(silent_midi))
    return {"status": PASS, "detail": detail}


def _check_mute_solo_state(session: Dict[str, Any]) -> Dict[str, str]:
    """Clips playing on muted tracks, and solo/mute set on the same track."""
    tracks = {t.get("index"): t for t in (session.get("tracks") or [])}
    silenced: List[str] = []
    seen = set()
    for clip in session.get("playing_clips") or []:
        index = clip.get("track_index")
        track = tracks.get(index)
        if not track or not track.get("mute"):
            continue
        if index in seen:
            continue
        seen.add(index)
        silenced.append("{0}: '{1}' is {2} on a muted track".format(
            track.get("name"), clip.get("clip_name") or "clip",
            clip.get("status") or "playing"))
    contradictions: List[str] = []
    for track in tracks.values():
        if track.get("solo") and track.get("mute"):
            contradictions.append(str(track.get("name")))

    if silenced or contradictions:
        parts = []
        if silenced:
            parts.append(_summarise(silenced))
        if contradictions:
            parts.append("soloed and muted at the same time: {0}".format(
                _summarise(contradictions)))
        return {"status": WARN, "detail": " | ".join(parts)}
    return {"status": PASS,
            "detail": "no muted/playing or solo/mute conflicts"}


def _check_external_integrations(session: Dict[str, Any]) -> Dict[str, str]:
    """List the external endpoints this set's track names declare."""
    found: List[str] = []
    for track in session.get("tracks") or []:
        name = track.get("name") or ""
        hits = []
        for pattern in _EXTERNAL_NAME_PATTERNS:
            match = pattern.search(name)
            if match:
                hits.append(match.group(0).strip())
        if hits:
            found.append("{0} [{1}]".format(name, ", ".join(sorted(set(hits)))))
    if found:
        return {"status": PASS,
                "detail": "external endpoints wired by track names: "
                          "{0}".format(_summarise(found))}
    return {"status": PASS,
            "detail": "no external-integration track names found (no OSC/AbleSet/"
                      "VSync endpoints declared)"}


def _check_endpoint_reachability(session: Dict[str, Any]) -> Dict[str, str]:
    """Actively probe the endpoints the track names declare.

    Deliberately separate from ``external_integrations``: that check stays a
    pure listing, while this one answers "is it alive *right now*". An
    unreachable endpoint warns (never fails): a device being switched off
    mid-rehearsal is normal, but the operator should know before doors. A
    probe that cannot reach a conclusion is reported as unknown and does not
    affect the verdict.
    """
    endpoints = _declared_endpoints(session)
    if not endpoints:
        return {"status": PASS,
                "detail": "no endpoint addresses (host:port) declared in track "
                          "names - nothing to probe"}

    timeout = session.get("probe_timeout")
    if timeout is None:
        timeout = _probe_timeout()
    budget = session.get("probe_budget")
    if budget is None:
        budget = _probe_budget()
    total_budget = session.get("probe_total_budget")
    if total_budget is None:
        total_budget = _PROBE_TOTAL_BUDGET_S
    try:
        budget = max(1, int(budget))
    except (TypeError, ValueError):
        budget = _PROBE_BUDGET
    try:
        total_budget = max(0.0, float(total_budget))
    except (TypeError, ValueError):
        total_budget = _PROBE_TOTAL_BUDGET_S

    results: List[Tuple[str, int, str, str, str]] = []
    skipped: List[str] = []
    started = time.monotonic()
    for host, port, track_name in endpoints:
        if len(results) >= budget or (time.monotonic() - started) >= total_budget:
            skipped.append("{0}:{1}".format(host, port))
            continue
        state, reason = _probe_safely(host, port, timeout)
        results.append((host, port, track_name, state, reason))

    def _describe(item: Tuple[str, int, str, str, str]) -> str:
        host, port, track_name, state, reason = item
        return "{0}:{1} {2} ({3}; declared by '{4}')".format(
            host, port, state, reason, track_name)

    unreachable = [r for r in results if r[3] == UNREACHABLE]
    reachable = [r for r in results if r[3] == REACHABLE]
    unknown = [r for r in results if r[3] == UNKNOWN]

    parts: List[str] = []
    if unreachable:
        parts.append("unreachable: {0}".format(
            _summarise([_describe(r) for r in unreachable])))
    if reachable:
        parts.append("reachable: {0}".format(_summarise(
            ["{0}:{1}".format(r[0], r[1]) for r in reachable])))
    if unknown:
        parts.append("unknown: {0}".format(
            _summarise([_describe(r) for r in unknown])))
    if skipped:
        parts.append("not probed (probe budget): {0}".format(_summarise(skipped)))

    return {"status": WARN if unreachable else PASS, "detail": " | ".join(parts)}


def _check_browser_cache(session: Dict[str, Any]) -> Dict[str, str]:
    """Device/browser cache presence and age, straight from state."""
    cache = session.get("browser_cache") or {}
    count = int(cache.get("count") or 0)
    age = cache.get("age_seconds")
    if cache.get("populating"):
        return {"status": PASS, "detail": "browser cache scan in progress ({0} items)".format(count)}
    if count == 0:
        return {"status": WARN,
                "detail": "browser cache is empty - search_browser and URI "
                          "lookups will fail until refresh_browser_cache runs"}
    if age is not None and age > _CACHE_STALE_SECONDS:
        return {"status": WARN,
                "detail": "{0} items, {1:.1f}h old - refresh_browser_cache after "
                          "installing packs or updating Live".format(count, age / 3600.0)}
    if age is None:
        return {"status": PASS, "detail": "{0} items cached".format(count)}
    return {"status": PASS,
            "detail": "{0} items, refreshed {1:.0f}s ago".format(count, age)}


def _check_version_consistency(session: Dict[str, Any]) -> Dict[str, str]:
    """pyproject vs MCP_Server/version.py vs the remote script's version."""
    versions = session.get("versions")
    if not isinstance(versions, dict):
        versions = _collect_versions()
    readable = {k: v for k, v in versions.items() if v}
    if not readable:
        return {"status": WARN,
                "detail": "could not read any version declaration ({0})".format(
                    ", ".join(versions) or "no files found")}
    distinct = sorted(set(readable.values()))
    if len(distinct) > 1:
        return {"status": WARN,
                "detail": "version drift - {0}".format(
                    _summarise("{0}={1}".format(k, v) for k, v in readable.items()))}
    missing = [k for k, v in versions.items() if not v]
    if missing:
        return {"status": WARN,
                "detail": "version {0} agrees where readable, but {1} could not be "
                          "read".format(distinct[0], ", ".join(missing))}
    return {"status": PASS,
            "detail": "all {0} declarations agree on {1}".format(
                len(readable), distinct[0])}


def _check_session_content(session: Dict[str, Any]) -> Dict[str, str]:
    """At least one track holding clips, and scenes to play them from."""
    tracks = session.get("tracks") or []
    details = session.get("track_details") or {}
    session_info = session.get("session_info") or {}
    scenes = session_info.get("scene_count")
    scene_text = "{0} scenes".format(scenes) if scenes is not None else "scene count unknown"

    if not tracks:
        return {"status": FAIL, "detail": "the Live Set has no tracks at all"}

    with_clips = [index for index, detail in details.items()
                  if isinstance(detail, dict) and (detail.get("clip_count") or 0) > 0]
    # Group tracks cannot hold clips and are not read for slots.
    expected = [t for t in tracks if not t.get("is_group_track")]
    read_failed = max(0, len(expected) - len(details))

    if with_clips:
        return {"status": PASS,
                "detail": "{0} of {1} playable tracks hold session clips, "
                          "{2}".format(len(with_clips), len(expected), scene_text)}
    if read_failed:
        return {"status": WARN,
                "detail": "no session clips found, but clip slots were unreadable on "
                          "{0} of {1} non-group tracks - result is inconclusive "
                          "({2})".format(read_failed, len(expected), scene_text)}
    return {"status": WARN,
            "detail": "no session-view clips on any of {0} tracks ({1}) - fine for "
                      "an arrangement-based show, suspicious for a clip-launch "
                      "set".format(len(tracks), scene_text)}


# Registry order is the order the checks are reported in.
_CHECKS = (
    ("session_data", _check_session_data),
    ("group_track_devices", _check_group_track_devices),
    ("output_routing", _check_output_routing),
    ("mute_solo_state", _check_mute_solo_state),
    ("external_integrations", _check_external_integrations),
    ("endpoint_reachability", _check_endpoint_reachability),
    ("browser_cache", _check_browser_cache),
    ("version_consistency", _check_version_consistency),
    ("session_content", _check_session_content),
)


def _combine_status(checks: List[Dict[str, str]]) -> str:
    """Worst status wins: any fail -> fail, else any warn -> warn, else pass."""
    statuses = {c.get("status") for c in checks}
    if FAIL in statuses:
        return FAIL
    if WARN in statuses:
        return WARN
    return PASS


def _normalise(name: str, result: Any) -> Dict[str, str]:
    """Force a check's return value into {name, status, detail}."""
    if not isinstance(result, dict):
        return {"name": name, "status": WARN,
                "detail": "check returned no verdict ({0})".format(type(result).__name__)}
    status = result.get("status")
    if status not in _STATUSES:
        status = WARN
    return {"name": name, "status": status,
            "detail": str(result.get("detail") or "")}


def _run_checks(session: Dict[str, Any]) -> List[Dict[str, str]]:
    """Run every check in isolation; one crash never aborts the report."""
    report: List[Dict[str, str]] = []
    for name, check in _CHECKS:
        try:
            result = check(session)
        except Exception as e:
            logger.warning("preflight check %s crashed: %s", name, e)
            result = {"status": FAIL,
                      "detail": "check crashed: {0}: {1}".format(type(e).__name__, e)}
        report.append(_normalise(name, result))
    return report


def register_tools(mcp):

    @mcp.tool()
    @_tool_handler("running show preflight")
    def show_preflight(ctx: Context) -> str:
        """
        Read-only pre-show audit: is this Live Set safe to play tonight?

        Answers the question before doors without changing anything in Live.
        Checks: devices on group/bus tracks, tracks with no output routing or
        routing to a target Live no longer offers, clips playing on muted
        tracks (and solo+mute contradictions), external endpoints declared by
        track names (OSC/AbleSet/VSync), whether those declared endpoints
        actually answer on the network (short, bounded probe; unreachable =
        warn, inconclusive = unknown), browser-cache presence and age,
        version drift between pyproject.toml, MCP_Server/version.py and the
        remote script, and whether the set actually contains tracks with clips.

        Every check is independent: a check that fails or crashes is reported
        on its own and the rest of the report still comes back. Returns JSON
        with overall `status` (pass/warn/fail), per-status counts, and a
        `checks` list of {name, status, detail}.
        """
        session = _collect_session()
        # Cheap local facts, gathered after the Ableton pass so a connection
        # failure cannot stop them from being reported.
        session["versions"] = _collect_versions()
        session["browser_cache"] = _browser_cache_snapshot()

        checks = _run_checks(session)
        counts = {status: sum(1 for c in checks if c["status"] == status)
                  for status in _STATUSES}
        overall = _combine_status(checks)

        result = {
            "tool": "show_preflight",
            "read_only": True,
            "status": overall,
            "summary": "{0} checks: {1} pass, {2} warn, {3} fail".format(
                len(checks), counts[PASS], counts[WARN], counts[FAIL]),
            "counts": counts,
            "checks": checks,
        }
        if session.get("unread_tracks"):
            result["unread_tracks"] = list(session["unread_tracks"])
        return json.dumps(result, default=str)
