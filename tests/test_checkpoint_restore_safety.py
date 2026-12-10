"""Regression tests for the checkpoint/rollback safety fixes.

These pin three defects that made a rollback dangerous rather than protective:

1. ``restore()`` sent the mixer value under the key ``"value"``, while the
   remote dispatcher reads ``"volume"`` / ``"pan"`` and falls back to its
   defaults. Every rollback therefore flattened the mix to 0.85 with all pan
   centred, and reported success.
2. A track-level clip read failure during capture omitted the ``"clips"`` key
   entirely, which ``restore()`` interpreted as "this track had no clips" and
   used as licence to delete every clip on it.
3. ``rollback`` / ``restore_checkpoint`` returned a flat
   ``"rolled_back"`` / ``"restored"`` even when the best-effort restore
   collected errors.

No Ableton connection is used.
"""
import asyncio
import json

import pytest

from MCP_Server import checkpoints as store


class FakeAbleton:
    """Scripted connection that records every command it receives."""

    def __init__(self, tracks, fail_track_info_for=()):
        self._tracks = [dict(t) for t in tracks]
        self.fail_track_info_for = set(fail_track_info_for)
        self.calls = []

    def send_command(self, command_type, params=None):
        self.calls.append((command_type, dict(params or {})))
        p = params or {}
        if command_type == "get_all_tracks_info":
            return {"tracks": [
                {"index": i, "name": t["name"],
                 "is_audio": bool(t.get("audio")),
                 "is_midi": not t.get("audio"),
                 "mute": bool(t.get("mute")), "solo": False, "arm": False,
                 "volume": t.get("volume", 0.85),
                 "panning": t.get("panning", 0.0)}
                for i, t in enumerate(self._tracks)]}
        if command_type == "get_track_info":
            idx = p["track_index"]
            if idx in self.fail_track_info_for:
                raise RuntimeError("socket hiccup reading track {0}".format(idx))
            t = self._tracks[idx]
            slots = [{"index": i,
                      "clip": ({"name": c.get("name", ""),
                                "length": c.get("length", 4.0)} if c else None)}
                     for i, c in enumerate(t.get("clips", []))]
            return {"color_index": t.get("color_index", 17), "clip_slots": slots}
        if command_type == "get_scenes":
            return {"scenes": [{"name": "Intro"}]}
        if command_type == "get_session_info":
            return {"tempo": 120.0}
        if command_type == "set_track_volume":
            self._tracks[p["track_index"]]["volume"] = p.get("volume", 0.85)
            return {}
        if command_type == "set_track_pan":
            self._tracks[p["track_index"]]["panning"] = p.get("pan", 0.0)
            return {}
        return {}

    def named(self, command_type):
        return [p for c, p in self.calls if c == command_type]


def test_restore_sends_volume_and_pan_under_the_keys_the_remote_reads():
    """The regression that flattened every fader to 0.85 on rollback."""
    fake = FakeAbleton([{"name": "Bass", "volume": 0.5, "panning": 0.2}])
    snapshot = store.capture_snapshot(fake)

    # Move the mix so restore has something to correct.
    fake._tracks[0]["volume"] = 0.91
    fake._tracks[0]["panning"] = -0.6
    fake.calls.clear()

    store.restore(fake, snapshot)

    volumes = fake.named("set_track_volume")
    pans = fake.named("set_track_pan")
    assert volumes, "restore did not send set_track_volume at all"
    assert pans, "restore did not send set_track_pan at all"
    assert volumes[0]["volume"] == pytest.approx(0.5)
    assert pans[0]["pan"] == pytest.approx(0.2)
    # The old, broken key must be gone — sending it made the remote apply 0.85.
    assert "value" not in volumes[0]
    assert "value" not in pans[0]


def test_clip_read_failure_is_recorded_and_not_silently_emptied():
    fake = FakeAbleton([{"name": "Drums", "clips": [{"name": "verse"}]}],
                       fail_track_info_for={0})

    snapshot = store.capture_snapshot(fake)

    track = snapshot["tracks"][0]
    assert track.get("clips_unknown") is True
    assert "clips" not in track, "a failed read must not masquerade as an empty list"
    assert snapshot["errors"], "the capture error must be surfaced"
    assert "clips" in snapshot["errors"][0]


def test_restore_does_not_delete_clips_when_the_snapshot_did_not_know_them():
    """A capture hiccup must never authorise mass clip deletion."""
    fake = FakeAbleton([{"name": "Drums", "clips": [{"name": "verse"}]}],
                       fail_track_info_for={0})
    snapshot = store.capture_snapshot(fake)

    # Inside Live the track now has clips that the snapshot could not see.
    fake.fail_track_info_for.clear()
    fake.calls.clear()
    store.restore(fake, snapshot)

    assert fake.named("delete_clip") == [], (
        "restore deleted clips from a track whose clip list was unknown")
    report_errors = " ".join(store.restore(fake, snapshot)["clips"]["errors"])
    assert "unknown" in report_errors.lower()


def test_restore_status_is_partial_when_the_restore_reported_errors():
    from MCP_Server.tools.undo_safety import _restore_status

    clean = {"tracks": {"errors": []}, "clips": {"errors": []}}
    dirty = {"tracks": {"errors": ["track 2: boom"]}, "clips": {"errors": []}}

    assert _restore_status(clean, "rolled_back")["status"] == "rolled_back"
    assert _restore_status(clean, "restored")["verified"] is True

    partial = _restore_status(dirty, "restored")
    assert partial["status"] == "partial"
    assert partial["verified"] is False
    assert partial["error_count"] == 1
    assert "boom" in partial["errors"][0]


def test_connection_error_is_not_blamed_on_the_m4l_bridge():
    """With Live down, every tool used to say 'M4L bridge not available'."""
    from MCP_Server.tools._base import _tool_handler

    class _MCP:
        def tool(self, *a, **k):
            def deco(fn):
                return fn
            return deco

    tools = {}
    mcp = _MCP()
    original = mcp.tool

    def tool(*a, **k):
        deco = original(*a, **k)

        def capture(fn):
            tools[fn.__name__] = deco(fn)
            return tools[fn.__name__]
        return capture

    mcp.tool = tool

    from MCP_Server.tools import undo_safety
    undo_safety.register_tools(mcp)

    def boom():
        raise ConnectionError("Not connected to Ableton")

    wrapped = _tool_handler("testing")(boom)
    out = asyncio.run(wrapped())
    payload = json.loads(out)

    assert payload["status"] == "error"
    assert "Ableton connection" in payload["message"]
    assert "M4L" not in payload["message"]
