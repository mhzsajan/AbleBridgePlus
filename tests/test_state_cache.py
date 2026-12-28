"""Regression tests for the on-disk server state cache.

``_save_cache`` writes ``last_updated`` with ``isoformat()``. Loading that file
back used to assign the raw string to ``SessionState.last_updated``, so the
first ``get_state()`` after a restart raised
``AttributeError: 'str' object has no attribute 'isoformat'``.
"""
import json
import os
from datetime import datetime

from MCP_Server.state import GlobalState, _parse_cached_datetime


def test_state_cache_roundtrip_restores_datetime(monkeypatch, tmp_path):
    monkeypatch.setenv("ABLEBRIDGE_CACHE_DIR", str(tmp_path))
    first = GlobalState()
    first.update_session(tempo=137.0, session_name="Show")
    assert first.session.last_updated is not None
    assert os.path.exists(tmp_path / "state.json")

    second = GlobalState()

    assert isinstance(second.session.last_updated, datetime)
    assert second.session.last_updated == first.session.last_updated
    state = second.get_state()
    assert state["session"]["tempo"] == 137.0
    assert state["session"]["session_name"] == "Show"
    assert state["session"]["last_updated"] == first.session.last_updated.isoformat()


def test_invalid_cached_timestamp_is_ignored_not_crashing(monkeypatch, tmp_path):
    monkeypatch.setenv("ABLEBRIDGE_CACHE_DIR", str(tmp_path))
    with open(tmp_path / "state.json", "w", encoding="utf-8") as f:
        json.dump({"session": {"tempo": 128.0, "last_updated": "not-a-date"}}, f)

    state = GlobalState()

    assert state.session.tempo == 128.0
    assert state.session.last_updated is None
    # get_state() must stay usable even with a damaged timestamp.
    assert state.get_state()["session"]["last_updated"] is None


def test_parse_cached_datetime_handles_formats():
    assert _parse_cached_datetime(None) is None
    assert _parse_cached_datetime("") is None
    assert _parse_cached_datetime("garbage") is None
    parsed = _parse_cached_datetime("2026-12-28T20:00:00")
    assert isinstance(parsed, datetime)
    assert parsed.isoformat() == "2026-12-28T20:00:00"
    aware = _parse_cached_datetime("2026-12-28T20:00:00Z")
    assert aware.tzinfo is not None
