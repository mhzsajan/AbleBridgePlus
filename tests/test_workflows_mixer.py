"""Regression tests for compound mixer workflows.

Two live-set hazards are pinned here:

* ``batch_set_mixer`` sent ``track_index`` to the return-track remote commands
  (which read ``return_track_index`` and default to return 0), so every return
  edit silently hit the first return; master pan/mute/solo fell through to
  regular-track commands and mutated track 0 instead.
* ``setup_send_return`` loaded the effect and renamed the wrong target
  (regular tracks, not returns) and read ``tracks`` from ``get_return_tracks``
  (the key is ``return_tracks``), producing send index -1, so sends were never
  set.
"""
import asyncio
import json

from MCP_Server.tools import _base, studio_memory, workflows


class _FakeAbleton:
    def __init__(self, responses=None):
        self.responses = dict(responses or {})
        self.calls = []

    def send_command(self, command_type, params=None):
        self.calls.append((command_type, dict(params or {})))
        handler = self.responses.get(command_type)
        if callable(handler):
            return handler(params or {})
        if handler is not None:
            return handler
        return {}

    def commands(self):
        return [c for c, _ in self.calls]


def _tools(monkeypatch, fake):
    monkeypatch.setattr(workflows, "get_ableton_connection", lambda: fake)
    monkeypatch.setattr(workflows, "resolve_device_uri",
                        lambda name: "ableton:/devices/{0}".format(name.lower()))
    monkeypatch.setattr(studio_memory, "journal_append", lambda *a, **k: None)
    monkeypatch.setattr(_base, "_get_live_connection", lambda: None)
    captured = {}

    class _MCP:
        def tool(self, *args, **kwargs):
            name = kwargs.get("name")

            def deco(fn):
                captured[name or fn.__name__] = fn
                return fn
            return deco

    workflows.register_tools(_MCP())
    return captured


def _call(tool, **kwargs):
    return json.loads(asyncio.run(tool(ctx=None, **kwargs)))


# ---------------------------------------------------------------------------
# batch_set_mixer
# ---------------------------------------------------------------------------


def test_batch_set_mixer_return_uses_return_track_index(monkeypatch):
    fake = _FakeAbleton()
    tools = _tools(monkeypatch, fake)

    payload = _call(tools["batch_set_mixer"], settings=[{
        "track_index": 2, "track_type": "return",
        "volume": 0.4, "pan": -0.25, "mute": True, "solo": False,
    }])

    assert payload["errors"] == []
    assert payload["params_applied"] == 4
    by_cmd = {cmd: params for cmd, params in fake.calls}
    assert by_cmd["set_return_track_volume"] == {
        "return_track_index": 2, "volume": 0.4}
    assert by_cmd["set_return_track_pan"] == {
        "return_track_index": 2, "pan": -0.25}
    assert by_cmd["set_return_track_mute"] == {
        "return_track_index": 2, "mute": True}
    assert by_cmd["set_return_track_solo"] == {
        "return_track_index": 2, "solo": False}
    # None of the return edits may go to the regular-track commands.
    assert not any(cmd.startswith("set_track_") for cmd in fake.commands())


def test_batch_set_mixer_master_rejects_pan_mute_solo_without_mutating_track0(monkeypatch):
    fake = _FakeAbleton()
    tools = _tools(monkeypatch, fake)

    payload = _call(tools["batch_set_mixer"], settings=[{
        "track_index": 0, "track_type": "master",
        "volume": 0.7, "pan": 0.5, "mute": True, "solo": True,
    }])

    assert payload["params_applied"] == 1
    assert {e.get("param") for e in payload["errors"]} == {"pan", "mute", "solo"}
    assert all("master" in e["error"] for e in payload["errors"])
    assert fake.calls == [("set_master_volume", {"volume": 0.7})]


def test_batch_set_mixer_invalid_track_type_sends_nothing(monkeypatch):
    fake = _FakeAbleton()
    tools = _tools(monkeypatch, fake)

    payload = _call(tools["batch_set_mixer"], settings=[{
        "track_index": 0, "track_type": "bus", "volume": 0.5,
    }])

    assert payload["params_applied"] == 0
    assert payload["errors"]
    assert fake.calls == []


def test_batch_set_mixer_validates_ranges_before_sending(monkeypatch):
    fake = _FakeAbleton()
    tools = _tools(monkeypatch, fake)

    payload = _call(tools["batch_set_mixer"], settings=[{
        "track_index": 0, "volume": 2.0, "pan": -9.0,
    }])

    assert payload["params_applied"] == 0
    assert {e.get("param") for e in payload["errors"]} == {"volume", "pan"}
    assert fake.calls == []


# ---------------------------------------------------------------------------
# setup_send_return
# ---------------------------------------------------------------------------


def test_setup_send_return_targets_return_track_and_sets_sends(monkeypatch):
    fake = _FakeAbleton({"create_return_track": {"index": 2, "name": "C"}})
    tools = _tools(monkeypatch, fake)

    payload = _call(tools["setup_send_return"], effect_name="Reverb",
                    return_name="FX Verb", source_tracks=[0, 2],
                    send_level=0.4)

    assert payload == {
        "return_index": 2, "effect": "Reverb", "name": "FX Verb",
        "sends_set": 2,
    }
    assert fake.calls[0] == ("create_return_track", {})
    assert ("load_device_on_return", {
        "return_index": 2, "item_uri": "ableton:/devices/reverb",
    }) in fake.calls
    assert ("rename_return", {
        "return_index": 2, "name": "FX Verb",
    }) in fake.calls
    sends = [p for c, p in fake.calls if c == "set_track_send"]
    assert sends == [
        {"track_index": 0, "send_index": 2, "value": 0.4},
        {"track_index": 2, "send_index": 2, "value": 0.4},
    ]
    # The old code sent these wrong-target commands to regular tracks.
    assert "load_instrument_or_effect" not in fake.commands()
    assert "set_track_name" not in fake.commands()
    assert "get_return_tracks" not in fake.commands()


def test_setup_send_return_validates_source_tracks_before_creating_anything(monkeypatch):
    fake = _FakeAbleton()
    tools = _tools(monkeypatch, fake)

    payload = _call(tools["setup_send_return"], effect_name="Delay",
                    source_tracks=[0, -1])

    assert payload["status"] == "error"
    assert "source_tracks" in payload["message"]
    assert fake.calls == []
