"""Playback-position tools must document their real units: seconds.

Verified live on Live 12.4.2: set_playback_position(608.5) landed at 608.5 s
with tempo automation around 105 BPM, because the remote handler assigns
``song.current_song_time = position`` and that LOM property is in seconds.
The old docstrings/messages promised beats, so callers calculated beat
positions and landed at the wrong part of the show.
"""
import asyncio
import json
import inspect

from MCP_Server.tools import _base, session, studio_memory


class _FakeAbleton:
    def __init__(self):
        self.calls = []

    def send_command(self, command_type, params=None):
        self.calls.append((command_type, dict(params or {})))
        return {}


def _tools(monkeypatch, fake):
    monkeypatch.setattr(studio_memory, "journal_append", lambda *a, **k: None)
    monkeypatch.setattr(_base, "_get_live_connection", lambda: None)
    captured = {}

    class _MCP:
        def tool(self, *args, **kwargs):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

    session.register_tools(_MCP())
    monkeypatch.setattr(session, "get_ableton_connection", lambda: fake)
    return captured


def _call(tool, **kwargs):
    return asyncio.run(tool(ctx=None, **kwargs))


def test_set_playback_position_documents_seconds_not_beats():
    source = inspect.getsource(session)
    for fn_name in ("set_playback_position", "set_song_time"):
        marker = "def {0}(".format(fn_name)
        start = source.index(marker)
        end = source.find("\n    @mcp.tool()", start + 1)
        block = source[start:end if end != -1 else len(source)]
        assert "seconds" in block.lower(), fn_name
        # The parameter docs must not still tell callers the value is in beats.
        assert "target position in beats" not in block.lower(), fn_name
        assert "position in beats" not in block.lower(), fn_name


def test_set_playback_position_forwards_seconds_and_reports_seconds(monkeypatch):
    fake = _FakeAbleton()
    tools = _tools(monkeypatch, fake)

    raw = _call(tools["set_playback_position"], position=608.5)

    payload = json.loads(raw)
    assert fake.calls == [("set_playback_position", {"position": 608.5})]
    assert payload["status"] == "ok"
    assert "608.5 seconds" in payload["message"]
    assert "beat" not in payload["message"].lower()


def test_set_playback_position_rejects_negative_and_bool(monkeypatch):
    for bad in (-1.0, True):
        fake = _FakeAbleton()
        tools = _tools(monkeypatch, fake)
        payload = json.loads(_call(tools["set_playback_position"], position=bad))
        assert payload["status"] == "error"
        assert fake.calls == []


def test_remote_handlers_document_seconds():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "AbleBridgePlus" /
           "handlers" / "session.py").read_text(encoding="utf-8")
    assert "def set_playback_position(song, position, ctrl=None):" in src
    assert "current_song_time is seconds" in src
    assert "current_song_time)" in src
