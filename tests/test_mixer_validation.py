"""Tests for mixer tool pre-flight validation.

Covers the three defects seen against Live 12.4.2:

* track delay tools raise + spam ERROR logs because MixerDevice.track_delay
  is not in that version's Python API,
* set_track_send forwards an out-of-range index and gets
  "Send index out of range" back,
* set_track_arm forwards to group / input-less tracks and gets
  "Track cannot be armed (group track or no input)".

No Ableton connection is used: the TCP client is replaced by a fake.
"""

import asyncio
import json
import logging

import pytest

from MCP_Server.connections.ableton import CommandError
from MCP_Server.tools import mixer


DELAY_UNSUPPORTED_MESSAGE = (
    "Track delay compensation is not exposed by this Live version's Python API "
    "(MixerDevice.track_delay is missing in Live 12.4.2). Adjust it in the "
    "Live UI instead."
)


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


def _raises(exc):
    def _handler(_params):
        raise exc
    return _handler


def _load_tools(monkeypatch, fake):
    """Register mixer tools against a fake connection and return them."""
    tools = {}

    class _MCP:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

    monkeypatch.setattr(mixer, "get_ableton_connection", lambda: fake)
    monkeypatch.setattr(mixer, "_TRACK_DELAY_SUPPORTED", None)
    # Never let a mutation touch a real session's journal / checkpoint.
    monkeypatch.setattr("MCP_Server.tools.studio_memory.journal_append",
                        lambda *a, **k: None)
    monkeypatch.setattr("MCP_Server.tools._base._get_live_connection",
                        lambda: None)
    mixer.register_tools(_MCP())
    return tools


def _run(tool, **kwargs):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(tool(ctx=None, **kwargs))
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# Track delay: capability-gated, structured "unsupported", probed once
# ---------------------------------------------------------------------------


def test_get_track_delay_unsupported_is_structured(monkeypatch, caplog):
    fake = _FakeAbleton({
        "get_track_delay": _raises(CommandError(DELAY_UNSUPPORTED_MESSAGE)),
    })
    tools = _load_tools(monkeypatch, fake)

    with caplog.at_level(logging.ERROR, logger="AbletonBridge"):
        payload = json.loads(_run(tools["get_track_delay"], track_index=0))

    assert payload["status"] == "unsupported"
    assert payload["track_index"] == 0
    assert "MixerDevice.track_delay" in payload["reason"]
    assert payload["workaround"] == "Set delay compensation in the Live UI (Track > Delay)"
    # Honest answer, not an ERROR-logged failure.
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


def test_track_delay_capability_is_probed_once(monkeypatch):
    fake = _FakeAbleton({
        "get_track_delay": _raises(CommandError(DELAY_UNSUPPORTED_MESSAGE)),
    })
    tools = _load_tools(monkeypatch, fake)

    _run(tools["get_track_delay"], track_index=0)
    second = json.loads(_run(tools["get_track_delay"], track_index=1))

    assert second["status"] == "unsupported"
    # One probe for the whole process, however many calls follow.
    assert fake.commands() == ["get_track_delay"]


def test_set_track_delay_unsupported_never_forwards_the_write(monkeypatch):
    fake = _FakeAbleton({
        "get_track_delay": _raises(CommandError(DELAY_UNSUPPORTED_MESSAGE)),
    })
    tools = _load_tools(monkeypatch, fake)

    payload = json.loads(_run(tools["set_track_delay"], track_index=2, delay=25.0))

    assert payload["status"] == "unsupported"
    assert payload["track_index"] == 2
    assert "set_track_delay" not in fake.commands()


def test_track_delay_behaviour_unchanged_when_supported(monkeypatch):
    fake = _FakeAbleton({
        "get_track_delay": lambda p: {"track_index": p["track_index"],
                                      "track_delay": -12.0},
        "set_track_delay": lambda p: {"track_index": p["track_index"],
                                      "track_delay": float(p["delay"])},
    })
    tools = _load_tools(monkeypatch, fake)

    read = json.loads(_run(tools["get_track_delay"], track_index=3))
    written = json.loads(_run(tools["set_track_delay"], track_index=3, delay=5.0))

    assert read == {"track_index": 3, "track_delay": -12.0}
    assert written["status"] == "ok"
    assert written["message"] == "Set track 3 delay to 5.0 ms"
    # The successful probe is reused: no second read before the write.
    assert fake.commands() == ["get_track_delay", "set_track_delay"]


# ---------------------------------------------------------------------------
# Track arm: group / input-less tracks rejected before the round-trip
# ---------------------------------------------------------------------------


def test_set_track_arm_rejects_group_track(monkeypatch):
    fake = _FakeAbleton({
        "get_track_info": lambda p: {
            "index": p["track_index"], "name": "Drums",
            "is_group_track": True, "is_audio_track": False,
            "is_midi_track": False,
        },
    })
    tools = _load_tools(monkeypatch, fake)

    payload = json.loads(_run(tools["set_track_arm"], track_index=4, arm=True))

    assert payload["status"] == "error"
    assert "Invalid input" in payload["message"]
    assert "group track" in payload["message"]
    assert "Drums" in payload["message"]
    assert "set_track_arm" not in fake.commands()


def test_set_track_arm_rejects_track_without_input(monkeypatch):
    fake = _FakeAbleton({
        "get_track_info": lambda p: {
            "index": p["track_index"], "name": "Bus",
            "is_group_track": False, "is_audio_track": False,
            "is_midi_track": False,
        },
    })
    tools = _load_tools(monkeypatch, fake)

    payload = json.loads(_run(tools["set_track_arm"], track_index=1, arm=True))

    assert payload["status"] == "error"
    assert "no armable input" in payload["message"]
    assert "Bus" in payload["message"]
    assert "set_track_arm" not in fake.commands()


def test_set_track_arm_forwards_armable_track(monkeypatch):
    fake = _FakeAbleton({
        "get_track_info": lambda p: {
            "index": p["track_index"], "name": "Kick",
            "is_group_track": False, "is_audio_track": True,
            "is_midi_track": False,
        },
        "set_track_arm": lambda p: {"track_index": p["track_index"],
                                    "arm": p["arm"]},
    })
    tools = _load_tools(monkeypatch, fake)

    payload = json.loads(_run(tools["set_track_arm"], track_index=0, arm=True))

    assert payload["status"] == "ok"
    assert payload["message"] == "Track 0 is now armed"
    assert fake.calls[-1] == ("set_track_arm", {"track_index": 0, "arm": True})


def test_set_track_arm_still_forwards_when_preflight_lookup_fails(monkeypatch):
    """The lookup is advisory: an unreadable track must not block arming."""
    fake = _FakeAbleton({
        "get_track_info": _raises(CommandError("Track index out of range")),
        "set_track_arm": lambda p: {"track_index": p["track_index"],
                                    "arm": p["arm"]},
    })
    tools = _load_tools(monkeypatch, fake)

    payload = json.loads(_run(tools["set_track_arm"], track_index=3, arm=True))

    assert payload["status"] == "ok"
    assert "set_track_arm" in fake.commands()


# ---------------------------------------------------------------------------
# Track send: index bounded by the return track count, checked locally
# ---------------------------------------------------------------------------


def test_set_track_send_valid_index_forwards(monkeypatch):
    fake = _FakeAbleton({
        "get_session_info": lambda p: {"return_track_count": 2},
        "set_track_send": lambda p: {"value": p["value"]},
    })
    tools = _load_tools(monkeypatch, fake)

    payload = json.loads(_run(tools["set_track_send"], track_index=0,
                              send_index=1, value=0.4))

    assert payload["status"] == "ok"
    assert payload["message"] == "Set track 0 send 1 to 0.4"
    assert fake.commands() == ["get_session_info", "set_track_send"]
    # Names are only fetched when the index is actually invalid.
    assert "get_return_tracks" not in fake.commands()


def test_set_track_send_rejects_out_of_range_index(monkeypatch):
    fake = _FakeAbleton({
        "get_session_info": lambda p: {"return_track_count": 2},
        "get_return_tracks": lambda p: {
            "return_tracks": [{"index": 0, "name": "Reverb"},
                              {"index": 1, "name": "Delay"}],
            "count": 2,
        },
        "set_track_send": _raises(AssertionError("must not be forwarded")),
    })
    tools = _load_tools(monkeypatch, fake)

    payload = json.loads(_run(tools["set_track_send"], track_index=0,
                              send_index=5, value=0.4))

    assert payload["status"] == "error"
    assert "Invalid input" in payload["message"]
    assert "send_index must be between 0 and 1" in payload["message"]
    assert "0='Reverb'" in payload["message"]
    assert "1='Delay'" in payload["message"]
    assert "got 5" in payload["message"]
    assert "set_track_send" not in fake.commands()


def test_set_track_send_rejects_any_index_when_no_return_tracks(monkeypatch):
    fake = _FakeAbleton({
        "get_session_info": lambda p: {"return_track_count": 0},
        "set_track_send": _raises(AssertionError("must not be forwarded")),
    })
    tools = _load_tools(monkeypatch, fake)

    payload = json.loads(_run(tools["set_track_send"], track_index=0,
                              send_index=0, value=0.2))

    assert payload["status"] == "error"
    assert "no return tracks" in payload["message"]
    assert fake.commands() == ["get_session_info"]
    assert "set_track_send" not in fake.commands()


def test_track_delay_probe_suppresses_error_log(monkeypatch, caplog):
    """The expected capability failure must not be logged at ERROR level."""
    fake = _FakeAbleton({
        "get_track_delay": _raises(CommandError(DELAY_UNSUPPORTED_MESSAGE)),
    })
    tools = _load_tools(monkeypatch, fake)

    with caplog.at_level(logging.DEBUG, logger="AbletonBridge"):
        payload = json.loads(_run(tools["get_track_delay"], track_index=0))

    assert payload["status"] == "unsupported"
    probe_kwargs = [kw for cmd, kw in fake.kwargs if cmd == "get_track_delay"]
    assert probe_kwargs and probe_kwargs[0].get("quiet_errors") is True
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


# ---------------------------------------------------------------------------
# set_mixer: validate everything before writing; never report no-ops
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("param,value", [
    ("pan", 0.25), ("mute", True), ("solo", True),
])
def test_set_mixer_rejects_unsupported_master_params_without_writing(
        monkeypatch, param, value):
    fake = _FakeAbleton()
    tools = _load_tools(monkeypatch, fake)

    payload = json.loads(_run(tools["set_mixer"], track_index=0,
                              track_type="master", **{param: value}))

    assert payload["status"] == "error"
    assert "master" in payload["message"]
    assert param in payload["message"]
    assert fake.commands() == [], "rejected master parameter still wrote"


def test_set_mixer_master_volume_still_works(monkeypatch):
    fake = _FakeAbleton({"set_master_volume": lambda p: {"volume": p["volume"]}})
    tools = _load_tools(monkeypatch, fake)

    payload = json.loads(_run(tools["set_mixer"], track_index=0,
                              track_type="master", volume=0.5))

    assert payload["status"] == "ok"
    assert "volume=0.5" in payload["message"]
    assert fake.calls == [("set_master_volume", {"volume": 0.5})]


def test_set_mixer_validates_all_params_before_sending_any(monkeypatch):
    """An invalid later argument must not leave the volume half-applied."""
    fake = _FakeAbleton()
    tools = _load_tools(monkeypatch, fake)

    payload = json.loads(_run(tools["set_mixer"], track_index=0,
                              volume=0.5, pan=2.0))

    assert payload["status"] == "error"
    assert "pan" in payload["message"]
    assert fake.commands() == [], "mutated volume before rejecting bad pan"


def test_set_mixer_return_track_uses_return_track_index(monkeypatch):
    fake = _FakeAbleton({"set_return_track_volume": lambda p: {},
                         "set_return_track_pan": lambda p: {},
                         "set_return_track_mute": lambda p: {}})
    tools = _load_tools(monkeypatch, fake)

    payload = json.loads(_run(tools["set_mixer"], track_index=1,
                              track_type="return", volume=0.4,
                              pan=-0.5, mute=True))

    assert payload["status"] == "ok"
    assert ("set_return_track_volume",
            {"return_track_index": 1, "volume": 0.4}) in fake.calls
    assert ("set_return_track_pan",
            {"return_track_index": 1, "pan": -0.5}) in fake.calls
    assert ("set_return_track_mute",
            {"return_track_index": 1, "mute": True}) in fake.calls
    assert not any(cmd == "set_track_volume" for cmd in fake.commands())


def test_set_mixer_rejects_unknown_track_type(monkeypatch):
    fake = _FakeAbleton()
    tools = _load_tools(monkeypatch, fake)

    payload = json.loads(_run(tools["set_mixer"], track_index=0,
                              track_type="bus", volume=0.5))

    assert payload["status"] == "error"
    assert "track_type" in payload["message"]
    assert fake.commands() == []


if __name__ == "__main__":
    pytest.main([__file__])