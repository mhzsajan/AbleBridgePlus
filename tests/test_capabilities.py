"""Unit tests for the Live-build capability registry.

``MCP_Server.capabilities`` is the one place that answers "does this Live build
support X?", replacing the module-level flags that used to live in
``tools/mixer.py``, ``tools/clips.py`` and ``connections/m4l.py``.

These tests pin:

* the registry API (unknown capability, probe-once caching, TTL, reset),
* that every probe/cache decision goes through it,
* that the two refactored tools still emit byte-identical payloads, with the
  prose now sourced from the registry.

No Ableton connection is used: the tools are driven against a fake client and
the probe doubles as the read they already performed.
"""

import asyncio
import json
import logging

import pytest

from MCP_Server import capabilities
from MCP_Server.connections import m4l as m4l_conn
from MCP_Server.connections.ableton import CommandError
from MCP_Server.tools import _base, clips, mixer, studio_memory


DELAY_UNSUPPORTED_MESSAGE = (
    "Track delay compensation is not exposed by this Live version's Python API "
    "(MixerDevice.track_delay is missing in Live 12.4.2). Adjust it in the "
    "Live UI instead."
)

TRACK_DELAY_PAYLOAD = {
    "status": "unsupported",
    "track_index": 2,
    "reason": ("Track delay compensation is not exposed by this Live "
               "version's Python API (MixerDevice.track_delay is missing "
               "in Live 12.4.2)."),
    "workaround": "Set delay compensation in the Live UI (Track > Delay)",
}

CLIP_SLOT_COLOR_MESSAGE = (
    "Clip slot color is read-only in this Live version's Python API. Use "
    "set_clip_color on the clip instead after it is created."
)


@pytest.fixture(autouse=True)
def _isolated_registry(monkeypatch):
    """Give every test a cold cache and a private provider table.

    Modules register their probes at import time; the copy keeps those, while
    anything a test registers disappears with the monkeypatch.
    """
    monkeypatch.setattr(capabilities, "_providers",
                        dict(capabilities._providers))
    capabilities.reset()
    yield
    capabilities.reset()


# ---------------------------------------------------------------------------
# Registry API
# ---------------------------------------------------------------------------


def test_unknown_capability_names_the_known_ones():
    with pytest.raises(capabilities.UnknownCapability) as info:
        capabilities.get("no_such_capability")
    assert info.value.name == "no_such_capability"
    assert "track_delay" in str(info.value)

    with pytest.raises(capabilities.UnknownCapability):
        capabilities.describe("no_such_capability")
    assert capabilities.peek("no_such_capability") is None


def test_probe_is_cached_and_runs_once_per_process():
    calls = []

    def probe():
        calls.append(1)
        return capabilities.Capability("probe_test", supported=True)

    first = capabilities.get("probe_test", probe=probe)
    second = capabilities.get("probe_test", probe=probe)

    assert first is second
    assert calls == [1], "the probe should be cached, not re-run per call"
    assert capabilities.is_supported("probe_test", probe=probe) is True
    assert calls == [1]


def test_registered_provider_is_used_without_passing_a_probe():
    calls = []

    def probe():
        calls.append(1)
        return capabilities.Capability("registered_test", supported=False,
                                       reason="why", workaround="instead")

    capabilities.register("registered_test", probe)

    capability = capabilities.get("registered_test")

    assert capability.supported is False
    assert capability.explanation == "why instead"
    assert calls == [1]


def test_ttl_and_refresh_force_a_fresh_probe():
    calls = []

    def probe():
        calls.append(1)
        return capabilities.Capability("ttl_test", supported=True)

    capabilities.get("ttl_test", probe=probe)
    # ttl=0 means "never fresh": a measurement is taken on every lookup.
    capabilities.get("ttl_test", probe=probe, ttl=0)
    # refresh ignores even an unexpired verdict.
    capabilities.get("ttl_test", probe=probe, refresh=True)

    assert calls == [1, 1, 1]


def test_registered_default_ttl_is_used_and_can_be_overridden():
    calls = []

    def probe():
        calls.append(1)
        return capabilities.Capability("ttl_default_test", supported=True)

    capabilities.register("ttl_default_test", probe, ttl=0)

    capabilities.get("ttl_default_test")
    capabilities.get("ttl_default_test")
    assert calls == [1, 1], "the registered ttl should apply to plain gets"

    # An explicit ttl on the call overrides the registered default.
    override_calls = []

    def override_probe():
        override_calls.append(1)
        return capabilities.Capability("ttl_override_test", supported=True)

    capabilities.register("ttl_override_test", override_probe, ttl=None)
    capabilities.get("ttl_override_test")
    capabilities.get("ttl_override_test")
    assert override_calls == [1], "registered ttl=None holds for the process"
    capabilities.get("ttl_override_test", ttl=0)
    assert override_calls == [1, 1]


def test_probe_result_must_be_a_capability_with_the_same_name():
    with pytest.raises(TypeError):
        capabilities.get("bad_probe", probe=lambda: {"supported": True})
    with pytest.raises(ValueError):
        capabilities.get(
            "bad_probe",
            probe=lambda: capabilities.Capability("other", supported=True))


def test_reset_forgets_one_capability_or_all():
    calls = []

    def make_probe(name):
        def probe():
            calls.append(name)
            return capabilities.Capability(name, supported=True)
        return probe

    capabilities.register("reset_one", make_probe("reset_one"))
    capabilities.register("reset_all", make_probe("reset_all"))

    capabilities.get("reset_one")
    capabilities.get("reset_all")
    capabilities.reset("reset_one")
    capabilities.get("reset_one")
    capabilities.get("reset_all")  # still cached
    assert calls == ["reset_one", "reset_all", "reset_one"]

    capabilities.reset()
    capabilities.get("reset_one")
    capabilities.get("reset_all")
    assert calls == ["reset_one", "reset_all", "reset_one",
                     "reset_one", "reset_all"]


def test_store_remembers_an_externally_measured_verdict():
    capabilities.store(capabilities.Capability(
        "stored_test", supported=False, reason="gone", workaround="reload"))

    assert capabilities.peek("stored_test").supported is False
    # A provider would not be consulted: the stored verdict is fresh.
    assert capabilities.get("stored_test", probe=lambda: 1 / 0).reason == "gone"


def test_a_raising_probe_is_not_cached():
    calls = []

    def probe():
        calls.append(1)
        raise CommandError("boom")

    with pytest.raises(CommandError):
        capabilities.get("raising_test", probe=probe)
    with pytest.raises(CommandError):
        capabilities.get("raising_test", probe=probe)
    assert calls == [1, 1]
    assert capabilities.peek("raising_test") is None


# ---------------------------------------------------------------------------
# The prose lives in the registry, exactly as the tools used to emit it
# ---------------------------------------------------------------------------


def test_static_descriptions_match_the_documented_payloads():
    assert capabilities.unsupported_payload(
        capabilities.TRACK_DELAY, track_index=2) == TRACK_DELAY_PAYLOAD
    assert capabilities.explanation(
        capabilities.CLIP_SLOT_COLOR) == CLIP_SLOT_COLOR_MESSAGE


def test_m4l_registers_itself_with_the_registry(monkeypatch):
    # The device is not shipped, so the probe takes the cheap no-socket path.
    monkeypatch.setattr(m4l_conn, "M4L_AVAILABILITY_TTL_SECONDS", 10.0)
    # No probe and no ttl: the registry must know the capability by name and
    # use the TTL m4l.py registered with it.
    capability = capabilities.get(capabilities.M4L_BRIDGE)

    assert capability.supported is False
    assert capability.reason == m4l_conn.M4L_DEVICE_ABSENT_REASON
    # ``fix`` is the registry's workaround; m4l.py maps it back for its payload.
    assert capability.workaround == m4l_conn.M4L_DEVICE_ABSENT_FIX


# ---------------------------------------------------------------------------
# Harness: drive the refactored tools against a fake Ableton client
# ---------------------------------------------------------------------------


class _FakeAbleton:
    """Records commands and answers from a per-command table."""

    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []
        self.kwargs = []

    def send_command(self, command_type, params=None, **kwargs):
        self.calls.append((command_type, dict(params or {})))
        self.kwargs.append((command_type, dict(kwargs)))
        handler = self.responses.get(command_type)
        if handler is None:
            return {}
        if callable(handler):
            return handler(params or {})
        return handler

    def commands(self):
        return [call[0] for call in self.calls]


class _Registrar:
    def __init__(self):
        self.tools = {}

    def tool(self, *args, **kwargs):
        name = kwargs.get("name")

        def deco(fn):
            self.tools[name or fn.__name__] = fn
            return fn
        return deco


def _tool_map(module, monkeypatch, fake):
    """Register ``module``'s tools with auto-checkpointing and the journal off."""
    monkeypatch.setattr(studio_memory, "journal_append", lambda *a, **k: None)
    monkeypatch.setattr(_base, "_get_live_connection", lambda: None)
    registrar = _Registrar()
    module.register_tools(registrar)
    monkeypatch.setattr(module, "get_ableton_connection", lambda: fake)
    return registrar.tools


def _run(tool, **kwargs):
    return json.loads(asyncio.run(tool(ctx=None, **kwargs)))


def _raises(exc):
    def _handler(_params):
        raise exc
    return _handler


# ---------------------------------------------------------------------------
# mixer.set/get_track_delay: payload unchanged, verdict in the registry
# ---------------------------------------------------------------------------


def test_mixer_track_delay_emits_the_documented_payload(monkeypatch, caplog):
    fake = _FakeAbleton({
        "get_track_delay": _raises(CommandError(DELAY_UNSUPPORTED_MESSAGE)),
    })
    tools = _tool_map(mixer, monkeypatch, fake)
    monkeypatch.setattr(mixer, "_TRACK_DELAY_SUPPORTED", None)

    with caplog.at_level(logging.ERROR, logger="AbletonBridge"):
        payload = _run(tools["get_track_delay"], track_index=2)

    assert payload == TRACK_DELAY_PAYLOAD
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []
    assert capabilities.peek(capabilities.TRACK_DELAY).supported is False


def test_mixer_track_delay_verdict_is_probed_once_across_tools(monkeypatch):
    fake = _FakeAbleton({
        "get_track_delay": _raises(CommandError(DELAY_UNSUPPORTED_MESSAGE)),
    })
    tools = _tool_map(mixer, monkeypatch, fake)
    monkeypatch.setattr(mixer, "_TRACK_DELAY_SUPPORTED", None)

    _run(tools["get_track_delay"], track_index=0)
    payload = _run(tools["set_track_delay"], track_index=1, delay=25.0)

    assert payload["status"] == "unsupported"
    assert payload["track_index"] == 1
    assert fake.commands() == ["get_track_delay"]


def test_mixer_track_delay_supported_path_is_unchanged(monkeypatch):
    fake = _FakeAbleton({
        "get_track_delay": lambda p: {"track_index": p["track_index"],
                                     "track_delay": -12.0},
        "set_track_delay": lambda p: {"track_index": p["track_index"],
                                      "track_delay": float(p["delay"])},
    })
    tools = _tool_map(mixer, monkeypatch, fake)
    monkeypatch.setattr(mixer, "_TRACK_DELAY_SUPPORTED", None)

    read = _run(tools["get_track_delay"], track_index=3)
    written = _run(tools["set_track_delay"], track_index=3, delay=5.0)

    assert read == {"track_index": 3, "track_delay": -12.0}
    assert written["message"] == "Set track 3 delay to 5.0 ms"
    # The probe read is reused, then the write: no extra round trip.
    assert fake.commands() == ["get_track_delay", "set_track_delay"]
    assert capabilities.peek(capabilities.TRACK_DELAY).supported is True


# ---------------------------------------------------------------------------
# clips.set_clip_slot_properties: the read-only colour payload is unchanged
# ---------------------------------------------------------------------------


def test_clips_clip_slot_color_emits_the_documented_payload(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _run(tools["set_clip_slot_properties"], track_index=0,
                   clip_index=3, color_index=17)

    assert payload == {
        "status": "unsupported",
        "message": CLIP_SLOT_COLOR_MESSAGE,
        "track_index": 0,
        "clip_index": 3,
        "unsupported": ["color_index"],
        "color_index": 17,
        "suggested_tool": "set_clip_color",
    }
    assert fake.commands() == [], "the read-only colour write was forwarded"
    assert capabilities.peek(capabilities.CLIP_SLOT_COLOR).supported is False


def test_clips_color_plus_stop_button_keeps_the_applied_result(monkeypatch):
    fake = _FakeAbleton({
        "set_clip_slot_properties": {"track_index": 0, "clip_index": 1,
                                     "has_stop_button": False},
    })
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _run(tools["set_clip_slot_properties"], track_index=0,
                   clip_index=1, has_stop_button=False, color_index=5)

    assert payload["status"] == "unsupported"
    assert payload["message"] == CLIP_SLOT_COLOR_MESSAGE
    assert payload["applied"]["has_stop_button"] is False
    assert "color_index" not in fake.calls[0][1]


if __name__ == "__main__":
    pytest.main([__file__])
