"""Regression tests for the ``save_song`` remote command.

Live's LOM has no ``Song.save()`` (or ``is_dirty``) on Live 12.4.2: calling it
raised ``AttributeError: 'Song' object has no attribute 'save'``. Saving is a
UI-only action. The remote handler must fail honestly with guidance instead of
pretending to save, and no MCP/server table may advertise it as a mutation.
"""
from __future__ import absolute_import

import sys
import types
from pathlib import Path

import pytest

# The remote package imports Live's _Framework at import time; stub it just
# enough to import the pure-Python handler (same pattern as test_profile_osc).
if "_Framework.ControlSurface" not in sys.modules:
    _framework = types.ModuleType("_Framework")
    _control_surface = types.ModuleType("_Framework.ControlSurface")

    class _ControlSurface(object):
        pass

    _control_surface.ControlSurface = _ControlSurface
    _framework.ControlSurface = _control_surface
    sys.modules.setdefault("_Framework", _framework)
    sys.modules.setdefault("_Framework.ControlSurface", _control_surface)

from AbleBridgePlus.handlers import session as remote_session  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class _FakeSong:
    """A Song object with no save method, like the real Live 12.4.2 LOM."""

    def save(self):  # pragma: no cover - the assertion is the point
        raise AssertionError("the handler must not call song.save()")


class _FakeCtrl:
    def __init__(self):
        self.messages = []

    def log_message(self, message):
        self.messages.append(message)


def test_save_song_refuses_honestly_without_calling_song_save():
    ctrl = _FakeCtrl()
    with pytest.raises(NotImplementedError) as info:
        remote_session.save_song(_FakeSong(), ctrl)

    message = str(info.value)
    assert "cannot save" in message
    assert "no save()" in message
    assert "Ctrl+S" in message and "Cmd+S" in message
    # NotImplementedError subclasses RuntimeError, which the remote control
    # surface forwards to the client instead of a generic internal error.
    assert isinstance(info.value, RuntimeError)
    assert any("save_song" in m for m in ctrl.messages)


def test_save_song_fails_the_same_without_a_controller():
    with pytest.raises(NotImplementedError):
        remote_session.save_song(object())


def test_save_song_is_no_longer_advertised_as_a_modifying_command():
    from MCP_Server.constants import MODIFYING_COMMANDS, READ_ONLY_COMMANDS

    assert "save_song" not in MODIFYING_COMMANDS
    assert "save_song" in READ_ONLY_COMMANDS


def test_remote_script_has_no_nonexistent_song_save_or_is_dirty_calls():
    """Scan the in-Live script for the LOM calls that do not exist."""
    bad_calls = ("song.save(", "song.is_dirty", "song.save_as(")
    offenders = []
    for path in (ROOT / "AbleBridgePlus").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for bad in bad_calls:
            if bad in text:
                offenders.append((str(path.relative_to(ROOT)), bad))
    assert offenders == [], offenders
