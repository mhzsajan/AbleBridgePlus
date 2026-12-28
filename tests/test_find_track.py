"""Tests for the read-only ``find_track`` tool."""
import asyncio
import json

from MCP_Server.tools import tracks


class _FakeAbleton:
    def __init__(self):
        self.calls = []

    def send_command(self, command_type, params=None):
        self.calls.append((command_type, dict(params or {})))
        if command_type == "get_all_tracks_info":
            return {
                "tracks": [
                    {"index": 0, "name": "Kick", "is_audio": True,
                     "is_midi": False, "is_group_track": False,
                     "mute": False, "solo": False},
                    {"index": 1, "name": "Kick In", "is_audio": True,
                     "is_midi": False, "is_group_track": False,
                     "mute": True, "solo": False},
                    {"index": 2, "name": "Drums", "is_audio": False,
                     "is_midi": False, "is_group_track": True,
                     "mute": False, "solo": True},
                    {"index": 3, "name": "Bass", "is_audio": True,
                     "is_midi": False, "is_group_track": False,
                     "mute": False, "solo": False},
                ],
                "count": 4,
            }
        if command_type == "get_return_tracks":
            return {
                "return_tracks": [
                    {"index": 0, "name": "Kick Verb", "mute": False,
                     "solo": False},
                    {"index": 1, "name": "Delay", "mute": False,
                     "solo": False},
                ],
                "count": 2,
            }
        if command_type == "get_master_track_info":
            return {"name": "Master", "volume": 0.85, "panning": 0.0,
                    "devices": []}
        raise AssertionError("unexpected command: {0}".format(command_type))


def _tools(monkeypatch, fake):
    captured = {}

    class _MCP:
        def tool(self, *args, **kwargs):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

    tracks.register_tools(_MCP())
    monkeypatch.setattr(tracks, "get_ableton_connection", lambda: fake)
    return captured


def _call(tool, **kwargs):
    return json.loads(asyncio.run(tool(ctx=None, **kwargs)))


def test_substring_search_is_case_insensitive_across_track_kinds(monkeypatch):
    fake = _FakeAbleton()
    tools = _tools(monkeypatch, fake)

    payload = _call(tools["find_track"], name="kIcK")

    assert payload["query"] == "kIcK"
    assert payload["exact"] is False
    assert payload["count"] == 3
    names = [m["name"] for m in payload["matches"]]
    assert names == ["Kick", "Kick In", "Kick Verb"]

    regular = payload["matches"][0]
    assert regular["index"] == 0
    assert regular["is_group"] is False
    assert regular["is_return"] is False
    assert regular["is_master"] is False
    assert regular["is_audio"] is True
    assert regular["is_midi"] is False

    ret = payload["matches"][2]
    assert ret["index"] == 0
    assert ret["is_return"] is True
    assert ret["is_master"] is False
    assert ret["is_group"] is False

    assert [cmd for cmd, _ in fake.calls] == [
        "get_all_tracks_info", "get_return_tracks", "get_master_track_info"]


def test_exact_match_returns_only_full_name_case_insensitively(monkeypatch):
    fake = _FakeAbleton()
    tools = _tools(monkeypatch, fake)

    payload = _call(tools["find_track"], name="kick", exact=True)

    assert payload["exact"] is True
    assert payload["count"] == 1
    assert payload["matches"][0]["name"] == "Kick"
    assert payload["matches"][0]["index"] == 0


def test_finds_group_track_and_master_track_flags(monkeypatch):
    fake = _FakeAbleton()
    tools = _tools(monkeypatch, fake)

    group = _call(tools["find_track"], name="Drum")
    assert group["count"] == 1
    assert group["matches"][0]["index"] == 2
    assert group["matches"][0]["is_group"] is True

    master = _call(tools["find_track"], name="Master", exact=True)
    assert master["count"] == 1
    entry = master["matches"][0]
    assert entry["index"] is None
    assert entry["name"] == "Master"
    assert entry["is_master"] is True
    assert entry["is_return"] is False
    assert entry["is_group"] is False


def test_no_match_returns_empty_list(monkeypatch):
    fake = _FakeAbleton()
    tools = _tools(monkeypatch, fake)

    payload = _call(tools["find_track"], name="Nonexistent")

    assert payload["count"] == 0
    assert payload["matches"] == []


def test_empty_name_is_rejected_before_connecting(monkeypatch):
    fake = _FakeAbleton()
    tools = _tools(monkeypatch, fake)

    payload = _call(tools["find_track"], name="   ")

    assert payload["status"] == "error"
    assert "non-empty" in payload["message"]
    assert fake.calls == []
