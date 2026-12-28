"""Regression tests for ``create_named_locator`` beat/seconds conversion.

``Song.current_song_time`` is SECONDS, while ``create_named_locator(beat, name)``
takes a musical BEAT. The handler used to assign the beat number directly to
``current_song_time``, so at any tempo other than 60 BPM the locator landed in
the wrong place. It now converts through ``song.jump_by(beat)`` (tempo-map
aware) and restores the original playhead on exit.
"""
from __future__ import absolute_import

import sys
import types

import pytest

# The remote package imports Live's _Framework at import time; stub it just
# enough to import the pure-Python handler (same pattern as test_save_song).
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


class _Cue(object):
    def __init__(self, song, time, name):
        self._song = song
        self.time = time
        self._name = name

    @property
    def name(self):
        return self._name

    @name.setter
    def name(self, value):
        if self._song.refuse_rename:
            raise RuntimeError("Live refuses cue rename")
        self._name = value


class _FakeSong(object):
    """Tempo-map aware fake Song.

    ``segments`` is a list of ``(end_beat, bpm)`` pairs; the last end_beat is
    None. Beats are converted to seconds piecewise linearly.
    """

    def __init__(self, segments=((None, 120.0),), start_seconds=0.0):
        self.segments = list(segments)
        self.current_song_time = float(start_seconds)
        self.cue_points = []
        self.jump_calls = []
        self.refuse_rename = False
        self._next_cue = 1

    def seconds_at_beat(self, beat):
        seconds = 0.0
        start_beat = 0.0
        for end_beat, bpm in self.segments:
            if end_beat is None or beat <= end_beat:
                return seconds + (beat - start_beat) * 60.0 / float(bpm)
            seconds += (end_beat - start_beat) * 60.0 / float(bpm)
            start_beat = end_beat
        return seconds

    def beat_at_seconds(self, seconds):
        elapsed = 0.0
        start_beat = 0.0
        for end_beat, bpm in self.segments:
            seg_seconds = ((end_beat - start_beat) * 60.0 / float(bpm)
                           if end_beat is not None else None)
            if seg_seconds is None or seconds <= elapsed + seg_seconds:
                return start_beat + (seconds - elapsed) * float(bpm) / 60.0
            elapsed += seg_seconds
            start_beat = end_beat
        return start_beat

    def jump_by(self, beats):
        self.jump_calls.append(beats)
        target_beat = self.beat_at_seconds(self.current_song_time) + beats
        self.current_song_time = self.seconds_at_beat(target_beat)

    def set_or_delete_cue(self):
        beat = round(self.beat_at_seconds(self.current_song_time), 6)
        for i, cue in enumerate(self.cue_points):
            if abs(float(cue.time) - beat) < 1e-6:
                del self.cue_points[i]
                return
        self.cue_points.append(
            _Cue(self, beat, "Cue {0}".format(self._next_cue)))
        self._next_cue += 1


class _FakeCtrl(object):
    def __init__(self):
        self.messages = []

    def log_message(self, message):
        self.messages.append(message)


def test_constant_tempo_120_converts_beat_8_to_4_seconds():
    song = _FakeSong(segments=((None, 120.0),), start_seconds=12.25)
    result = remote_session.create_named_locator(song, 8, "Verse")

    assert result["created"] is True
    assert result["renamed"] is True
    assert result["error"] is None
    assert result["beat"] == 8.0
    assert result["position"] == pytest.approx(4.0)
    assert result["position_seconds"] == pytest.approx(4.0)
    assert song.jump_calls == [8.0]
    assert len(song.cue_points) == 1
    assert song.cue_points[0].time == pytest.approx(8.0)
    assert song.cue_points[0].name == "Verse"
    # Original playhead restored.
    assert song.current_song_time == pytest.approx(12.25)


def test_tempo_change_is_honoured_through_jump_by():
    # 4 beats at 60 BPM (4s), then 120 BPM: beat 8 lands at 4 + 2 = 6 seconds.
    song = _FakeSong(segments=((4.0, 60.0), (None, 120.0)),
                     start_seconds=2.5)
    result = remote_session.create_named_locator(song, 8, "Chorus")

    assert result["created"] is True
    assert result["renamed"] is True
    assert result["position"] == pytest.approx(6.0)
    assert result["position_seconds"] == pytest.approx(6.0)
    assert song.cue_points[0].time == pytest.approx(8.0)
    assert song.cue_points[0].name == "Chorus"
    assert song.current_song_time == pytest.approx(2.5)


def test_original_playhead_is_restored_even_when_cue_already_exists():
    song = _FakeSong(segments=((None, 120.0),), start_seconds=15.0)
    song.cue_points.append(_Cue(song, 8.0, "Existing"))
    result = remote_session.create_named_locator(song, 8, "Verse")

    assert result["created"] is False
    assert "A cue already existed at beat 8.0" in result["error"]
    assert len(song.cue_points) == 0  # set_or_delete_cue toggled it off
    assert result["position"] == pytest.approx(4.0)
    assert song.current_song_time == pytest.approx(15.0)


def test_rename_refusal_is_reported_honestly_and_playhead_restored():
    song = _FakeSong(segments=((None, 120.0),), start_seconds=9.0)
    song.refuse_rename = True
    result = remote_session.create_named_locator(song, 8, "Verse")

    assert result["created"] is True
    assert result["renamed"] is False
    assert "Live refused cue rename" in result["error"]
    assert song.cue_points[0].time == pytest.approx(8.0)
    assert song.cue_points[0].name != "Verse"
    assert song.current_song_time == pytest.approx(9.0)


def test_restore_failure_does_not_mask_success():
    class _StubbornSong(_FakeSong):
        def __init__(self):
            _FakeSong.__init__(self, segments=((None, 120.0),),
                               start_seconds=9.0)
            self._blocked = False

        def __setattr__(self, key, value):
            if key == "current_song_time" and getattr(self, "_blocked", False):
                if value == 9.0:
                    raise RuntimeError("playhead locked")
            object.__setattr__(self, key, value)

    song = _StubbornSong()
    # Lock only after the conversion has moved away from the initial value.
    song._blocked = True
    ctrl = _FakeCtrl()
    result = remote_session.create_named_locator(song, 8, "Verse", ctrl)

    # The 0.0 assignment happens at the start; allow it by unlocking there.
    assert result["created"] is True
    assert result["renamed"] is True
    assert any("Could not restore playhead" in m for m in ctrl.messages)


def test_invalid_beat_returns_error_without_moving():
    song = _FakeSong()
    result = remote_session.create_named_locator(song, "not-a-number", "X")
    assert result["created"] is False
    assert "Invalid beat/name" in result["error"]
    assert song.jump_calls == []
    assert song.current_song_time == 0.0
