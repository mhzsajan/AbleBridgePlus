"""Tests for the read-only ``verify_output_routing_profile`` tool."""
import asyncio
import copy
import json

import pytest

from MCP_Server.tools import _base, output_routing


class _FakeAbleton:
    def __init__(self, tracks, routing, master):
        self.tracks = tracks
        self.routing = routing
        self.master = master
        self.calls = []

    def send_command(self, command_type, params=None):
        self.calls.append((command_type, dict(params or {})))
        if command_type == "get_all_tracks_info":
            return {
                "tracks": [{"index": t["index"], "name": t["name"]}
                           for t in self.tracks],
                "count": len(self.tracks),
            }
        if command_type == "get_track_routing":
            return dict(self.routing[params["track_index"]])
        if command_type == "get_master_routing":
            return dict(self.master)
        raise AssertionError("unexpected command: {0}".format(command_type))


def _store(path):
    return {"version": 1, "presets": {"test": copy.deepcopy(path)}}


def _tools(monkeypatch, fake, store):
    captured = {}

    class _MCP:
        def tool(self, *args, **kwargs):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

    monkeypatch.setattr(output_routing, "_load_store", lambda: copy.deepcopy(store))
    output_routing.register_tools(_MCP())
    monkeypatch.setattr(output_routing, "get_ableton_connection", lambda: fake)
    return captured


def _call(tool, **kwargs):
    return json.loads(asyncio.run(tool(ctx=None, **kwargs)))


def _preset(tracks, master=None):
    return {
        "name": "test",
        "track_count": len(tracks),
        "tracks": tracks,
        "master": master,
    }


def _live():
    tracks = [{"index": 0, "name": "Kick"}, {"index": 1, "name": "Bass"}]
    routing = {
        0: {"track_name": "Kick", "output_routing_type": "Ext. Out",
            "output_routing_channel": "1/2"},
        1: {"track_name": "Bass", "output_routing_type": "Main",
            "output_routing_channel": "1/2"},
    }
    master = {"output_routing_type": "Main", "output_routing_channel": "1/2"}
    return tracks, routing, master


def test_matching_profile_reports_ok_and_is_read_only(monkeypatch):
    tracks, routing, master = _live()
    fake = _FakeAbleton(tracks, routing, master)
    preset = _preset([
        {"index": 0, "name": "Kick", "output_type": "Ext. Out",
         "output_channel": "1/2"},
        {"index": 1, "name": "Bass", "output_type": "Main",
         "output_channel": "1/2"},
    ], master={"output_type": "Main", "output_channel": "1/2"})
    tools = _tools(monkeypatch, fake, _store(preset))

    payload = _call(tools["verify_output_routing_profile"], name="test")

    assert payload["status"] == "ok"
    assert payload["ok"] is True
    assert payload["preset"] == "test"
    assert payload["track_count"] == 2
    assert payload["preset_track_count"] == 2
    assert payload["matched"] == 2
    assert payload["mismatches"] == []
    assert payload["missing_in_live"] == []
    assert payload["not_in_preset"] == []
    assert payload["master"]["match"] is True
    assert payload["master"]["expected"] == {
        "output_type": "Main", "output_channel": "1/2"}
    assert payload["master"]["actual"] == {
        "output_type": "Main", "output_channel": "1/2"}
    assert payload["read_errors"] == []

    commands = {cmd for cmd, _ in fake.calls}
    assert commands == {"get_all_tracks_info", "get_track_routing",
                        "get_master_routing"}
    assert all(not cmd.startswith("set_") for cmd, _ in fake.calls)


def test_mismatch_missing_extra_and_master_differences_fail_overall(monkeypatch):
    tracks = [{"index": 0, "name": "Kick"}, {"index": 1, "name": "Bass"},
              {"index": 3, "name": "New Track"}]
    routing = {
        0: {"track_name": "Kick", "output_routing_type": "Ext. Out",
            "output_routing_channel": "3/4"},
        1: {"track_name": "Bass", "output_routing_type": "Main",
            "output_routing_channel": "1/2"},
        3: {"track_name": "New Track", "output_routing_type": "Main",
            "output_routing_channel": "1/2"},
    }
    master = {"output_routing_type": "Ext. Out",
              "output_routing_channel": "41/42"}
    fake = _FakeAbleton(tracks, routing, master)
    preset = _preset([
        {"index": 0, "name": "Kick", "output_type": "Ext. Out",
         "output_channel": "1/2"},
        {"index": 1, "name": "Bass", "output_type": "Main",
         "output_channel": "1/2"},
        {"index": 2, "name": "Gone Track", "output_type": "Main",
         "output_channel": "1/2"},
    ], master={"output_type": "Main", "output_channel": "1/2"})
    tools = _tools(monkeypatch, fake, _store(preset))

    payload = _call(tools["verify_output_routing_profile"], name="test")

    assert payload["status"] == "ok"
    assert payload["ok"] is False
    assert payload["track_count"] == 3
    assert payload["matched"] == 1
    assert payload["mismatches"] == [{
        "index": 0,
        "name": "Kick",
        "expected": {"output_type": "Ext. Out", "output_channel": "1/2"},
        "actual": {"output_type": "Ext. Out", "output_channel": "3/4"},
    }]
    assert payload["missing_in_live"] == [{
        "index": 2,
        "name": "Gone Track",
        "expected": {"output_type": "Main", "output_channel": "1/2"},
    }]
    assert payload["not_in_preset"] == [{
        "index": 3,
        "name": "New Track",
        "actual": {"output_type": "Main", "output_channel": "1/2"},
    }]
    assert payload["master"]["match"] is False
    assert payload["master"]["actual"] == {
        "output_type": "Ext. Out", "output_channel": "41/42"}
    assert all(not cmd.startswith("set_") for cmd, _ in fake.calls)


def test_missing_master_entry_does_not_fail_matching_tracks(monkeypatch):
    tracks, routing, master = _live()
    fake = _FakeAbleton(tracks, routing, master)
    preset = _preset([
        {"index": 0, "name": "Kick", "output_type": "Ext. Out",
         "output_channel": "1/2"},
        {"index": 1, "name": "Bass", "output_type": "Main",
         "output_channel": "1/2"},
    ], master=None)
    tools = _tools(monkeypatch, fake, _store(preset))

    payload = _call(tools["verify_output_routing_profile"], name="test")

    assert payload["ok"] is True
    assert payload["master"]["expected"] is None
    assert payload["master"]["match"] is None
    assert "note" in payload["master"]


def test_unknown_preset_returns_error_without_touching_live(monkeypatch):
    tracks, routing, master = _live()
    fake = _FakeAbleton(tracks, routing, master)
    tools = _tools(monkeypatch, fake, {"version": 1, "presets": {}})

    payload = _call(tools["verify_output_routing_profile"], name="missing")

    assert payload["status"] == "error"
    assert "not found" in payload["message"]
    assert fake.calls == []
