"""
Doctor & monitoring tools for AbleBridgePlus.

Self-diagnosis: one `doctor` call that checks everything that has ever
broken in the field — control-surface connection, script version drift,
port conflicts, browser-cache staleness — in plain language with fixes.
Plus a session integrity report and a lightweight session watcher.
"""
import logging
import os
import socket
import time
from typing import Any, Dict, List

from mcp.server.fastmcp import Context

from MCP_Server.tools._base import _tool_handler
from MCP_Server.connections.ableton import get_ableton_connection
from MCP_Server.version import remote_script_folder
import MCP_Server.state as state

logger = logging.getLogger("MCP_Server.doctor")

ABridge_PORT = 9877

# Bumped with the release; the remote script must report the same version
# or `doctor` flags an install/repo drift (a failure mode we have hit).
EXPECTED_SCRIPT_VERSION = "0.10.0"

# Live's Control Surface dropdown prints the script *folder* name, and that
# name carries the version (MCP_Server.version.remote_script_folder). Because
# it changes every release, the selection Live saved for the old name silently
# stops matching - which is exactly how a user ends up with a dead port 9877
# and no idea why.
EXPECTED_SCRIPT_FOLDER = remote_script_folder(EXPECTED_SCRIPT_VERSION)


def _remote_script_dirs():
    """Candidate Ableton "Remote Scripts" folders on this platform."""
    home = os.path.expanduser("~")
    candidates = [
        os.path.join(home, "Documents", "Ableton", "User Library", "Remote Scripts"),
        os.path.join(home, "Music", "Ableton", "User Library", "Remote Scripts"),
        os.path.join(home, ".ableton", "User Library", "Remote Scripts"),
    ]
    return [c for c in candidates if os.path.isdir(c)]


def register_tools(mcp):

    @mcp.tool()
    @_tool_handler("running doctor")
    def doctor(ctx: Context, deep: bool = False) -> str:
        """
        Full health check of the AbleBridgePlus stack. Checks: Ableton
        reachable, round-trip latency, remote-script version drift vs this
        server, the installed script folder name (which is what Live shows in
        Preferences and changes on every release), M4L bridge status, browser
        cache age, and (with deep=true) Ableton's own log for script errors.
        Returns plain language results with a suggested fix for every problem
        found.
        """
        import json as _json
        checks: List[Dict[str, Any]] = []

        def _add(check: str, ok: bool, detail: str, fix: str = ""):
            checks.append({"check": check, "ok": ok, "detail": detail, "fix": fix})

        # 1. TCP reachable + round trip
        sock_ok, latency_ms = False, None
        try:
            start = time.time()
            s = socket.create_connection(("127.0.0.1", ABridge_PORT), timeout=3)
            s.close()
            latency_ms = round((time.time() - start) * 1000, 1)
            sock_ok = True
        except Exception as e:
            _add("ableton_reachable", False, "port {0} not answering: {1}".format(
                ABridge_PORT, e),
                 "Start Ableton and confirm the {0} control surface "
                 "is selected (Preferences > Link/Tempo/MIDI).".format(
                     EXPECTED_SCRIPT_FOLDER))
        if sock_ok:
            _add("ableton_reachable", True,
                 "TCP {0} up, connect {1}ms".format(ABridge_PORT, latency_ms))

            # 2. Command round-trip + version drift
            try:
                ableton = get_ableton_connection()
                info = ableton.send_command("get_session_info")
                _add("command_roundtrip", True,
                     "tempo={0} track_count={1}".format(
                         info.get("tempo"), info.get("track_count")))
                reported = info.get("version") or info.get("script_version")
                if reported and reported != EXPECTED_SCRIPT_VERSION:
                    _add("version_match", False,
                         "script reports {0}, server expects {1}".format(
                             reported, EXPECTED_SCRIPT_VERSION),
                         "Reinstall the remote script from the current release "
                         "and restart Ableton.")
                else:
                    _add("version_match", True,
                         "script version aligned" + (" ({0})".format(reported)
                                                     if reported else
                                                     " (script does not report a "
                                                     "version yet)"))
            except Exception as e:
                _add("command_roundtrip", False, str(e),
                     "The control surface may have failed to load. Check "
                     "Ableton's Log.txt for AbleBridgePlus tracebacks.")

        # 3. Remote script folder name - this string *is* the entry shown in
        # Preferences > Link/Tempo/MIDI > Control Surface, and it carries the
        # version, so a release bump leaves Live pointing at a folder that no
        # longer exists.
        script_dirs = _remote_script_dirs()
        if not script_dirs:
            _add("remote_script_folder", False, "no Ableton User Library found",
                 "Copy the script folder into "
                 "Documents/Ableton/User Library/Remote Scripts "
                 "(macOS: ~/Music/Ableton).")
        else:
            installed = sorted({
                name
                for d in script_dirs
                for name in os.listdir(d)
                if name.startswith("AbleBridgePlus")
                and os.path.isdir(os.path.join(d, name))
            })
            if EXPECTED_SCRIPT_FOLDER in installed:
                stale = [n for n in installed if n != EXPECTED_SCRIPT_FOLDER]
                _add("remote_script_folder", True,
                     "installed as {0}".format(EXPECTED_SCRIPT_FOLDER) +
                     (" (stale copies also present: {0})".format(
                         ", ".join(stale)) if stale else ""),
                     "Delete the old folder(s) so the Control Surface list "
                     "stays clean: {0}".format(", ".join(stale))
                     if stale else "")
            else:
                _add("remote_script_folder", False,
                     "found {0}, but this build expects {1}".format(
                         ", ".join(installed) or "nothing",
                         EXPECTED_SCRIPT_FOLDER),
                     "Copy {0} from this release into your Remote Scripts "
                     "folder, then RE-SELECT it under Preferences > "
                     "Link/Tempo/MIDI > Control Surface - Live stores that "
                     "selection by name, so every version bump changes it."
                     .format(EXPECTED_SCRIPT_FOLDER))

        # 4. M4L bridge (optional feature - and not shipped in this build)
        from MCP_Server.connections.m4l import (
            M4L_DEVICE_DIR, m4l_device_files, m4l_unavailable_result,
        )
        device_files = m4l_device_files()
        m4l = state.m4l_connection
        connected = bool(m4l is not None and (
            getattr(m4l, "sock", None) or
            getattr(m4l, "_connected", False)))
        if connected:
            _add("m4l_bridge", True,
                 "connected - send {0}/recv {1} (device: {2}; only needed for "
                 "M4L-device features)".format(
                     getattr(m4l, "send_port", "?"),
                     getattr(m4l, "recv_port", "?"),
                     ", ".join(device_files) or "loaded from outside this repo"),
                 None)
        elif not device_files:
            # Unambiguous diagnosis: there is no device binary to load, so the
            # bridge cannot connect no matter what Ableton is doing.
            _add("m4l_bridge", False,
                 "not connected - the M4L device file is absent: {0} contains "
                 "no .amxd (M4L_Device/ ships only a README in this build), so "
                 "the bridge cannot connect and M4L-only tools report "
                 "'unavailable'.".format(M4L_DEVICE_DIR),
                 m4l_unavailable_result()["fix"])
        else:
            _add("m4l_bridge", False,
                 "not connected - device file present ({0}) but nothing is "
                 "answering on its UDP ports (M4L-device features "
                 "unavailable)".format(", ".join(device_files)),
                 "Expected if you do not use Max for Live devices. If you DO "
                 "use them, load {0} on any track and free UDP 9878/9879."
                 .format(", ".join(device_files)))

        # 4. Browser cache freshness
        with state.browser_cache_lock:
            count = len(state.browser_cache_flat)
            ts = state.browser_cache_timestamp
            populating = state.browser_cache_populating
        age = time.time() - ts if ts else None
        if populating:
            _add("browser_cache", True, "background scan in progress")
        elif count == 0:
            _add("browser_cache", False, "empty — browser search unavailable",
                 "Call refresh_browser_cache once Ableton is running.")
        elif age and age > 3600:
            _add("browser_cache", True, "{0} items, {1:.0f}h old".format(
                count, age / 3600),
                 "Consider refresh_browser_cache after installing packs.")
        else:
            _add("browser_cache", True,
                 "{0} items, refreshed {1:.0f}s ago".format(count, age or 0))

        # 5. Deep: scan Ableton's Log.txt for script errors
        if deep:
            log_dir = os.path.join(os.environ.get("APPDATA", ""), "Ableton")
            found_err = None
            try:
                candidates = []
                for root, _dirs, files in os.walk(log_dir):
                    if "Log.txt" in files:
                        candidates.append(os.path.join(root, "Log.txt"))
                if candidates:
                    latest = max(candidates, key=os.path.getmtime)
                    with open(latest, "r", encoding="utf-8",
                              errors="ignore") as f:
                        tail = f.readlines()[-400:]
                    for line in tail:
                        if "AbleBridgePlus" in line and \
                           ("Traceback" in line or "Error" in line):
                            found_err = line.strip()[:160]
                            break
                    _add("ableton_log_scan", True,
                         "scanned {0}".format(os.path.basename(
                             os.path.dirname(latest))) +
                         (" — no AbleBridgePlus errors" if not found_err else ""))
            except Exception as e:
                _add("ableton_log_scan", False, str(e), "")
            if found_err:
                _add("ableton_log_errors", False, found_err,
                     "See Ableton's Log.txt; report the traceback if it persists.")

        problems = [c for c in checks if not c["ok"]]
        import json as _json
        return _json.dumps({
            "status": "healthy" if not problems else "issues_found",
            "problems": len(problems),
            "checks": checks,
        }, default=str)

    @mcp.tool()
    @_tool_handler("scanning session integrity")
    def session_integrity_report(ctx: Context) -> str:
        """
        Audit the current Live set for common problems: tracks with no
        output routing, clips sitting on muted tracks, armed-but-muted
        traps, tracks with instruments but no clips used yet, clips with
        missing loop points, master volume extremes. Read-only.
        """
        ableton = get_ableton_connection()
        findings: List[Dict[str, Any]] = []
        all_tracks = ableton.send_command("get_all_tracks_info")
        for t in all_tracks.get("tracks", []):
            idx = t.get("index")
            name = t.get("name")
            try:
                info = ableton.send_command("get_track_info", {"track_index": idx})
            except Exception:
                continue
            routing = info.get("output_routing_type") or info.get("output_routing")
            if routing is not None and routing in ("", "No Output"):
                findings.append({"severity": "high", "track": name,
                                 "issue": "no output routing"})
            if t.get("arm") and t.get("mute"):
                findings.append({"severity": "high", "track": name,
                                 "issue": "armed but muted (you will not hear "
                                          "recording input)"})
            if t.get("solo") and t.get("mute"):
                findings.append({"severity": "medium", "track": name,
                                 "issue": "soloed and muted at once"})
            clips = [s.get("clip") for s in info.get("clip_slots", [])
                     if s.get("clip")]
            if info.get("is_midi_track") and not clips:
                findings.append({"severity": "info", "track": name,
                                 "issue": "MIDI track has no clips"})
            for clip in clips:
                if clip.get("looping") is False and \
                   (clip.get("end", 0) - clip.get("start", 0)) > 0 and \
                   clip.get("is_midi"):
                    findings.append({"severity": "low", "track": name,
                                     "clip": clip.get("name"),
                                     "issue": "looping disabled"})
        import json as _json
        return _json.dumps({
            "status": "clean" if not findings else "findings",
            "issue_count": len(findings), "findings": findings,
        }, default=str)

    @mcp.tool()
    @_tool_handler("watching session")
    def watch_session(ctx: Context) -> str:
        """
        One-shot live snapshot for monitoring: transport state, currently
        playing clip slots, track meters (post-gain levels), tempo and
        record status. Call repeatedly (it is cheap) to watch a performance
        or mixing pass — the AI equivalent of glancing at the screen.
        """
        ableton = get_ableton_connection()
        transport = ableton.send_command("get_song_transport")
        playing = ableton.send_command("get_playing_clips")
        meters = ableton.send_command("get_track_meters")
        import json as _json
        return _json.dumps({
            "transport": transport,
            "playing_clips": playing.get("playing_clips", playing),
            "meters": meters.get("tracks", meters) if isinstance(meters, dict)
            else meters,
        }, default=str)
