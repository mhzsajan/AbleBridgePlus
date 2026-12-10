"""Show preflight — a read-only "is this set safe to play tonight?" audit.

`show_preflight` is the pre-show counterpart to `doctor`: doctor asks whether
the BRIDGE is healthy, preflight asks whether the LIVE SET is healthy. It is
strictly read-only — it only sends the read commands listed in
``_READ_COMMANDS`` and never touches a fader, scene or clip — so it is safe to
run minutes before doors, or mid-show if something sounds wrong.

Every finding is one check with its own status (``pass`` / ``warn`` / ``fail``)
and a plain-language detail. Checks are independent: a check that raises is
reported as a failed check and the rest of the report still comes back, since
a half-built report is far more useful at 7pm than a stack trace.
"""
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from mcp.server.fastmcp import Context

from MCP_Server.tools._base import _tool_handler
from MCP_Server.connections.ableton import get_ableton_connection
import MCP_Server.state as state

logger = logging.getLogger("MCP_Server.preflight")

PASS = "pass"
WARN = "warn"
FAIL = "fail"
_STATUSES = (PASS, WARN, FAIL)

# Only these commands may ever leave this module. Anything that is not a pure
# read would make the audit unsafe to run during a show, so the list is also
# asserted in the unit tests.
_READ_COMMANDS = frozenset([
    "get_session_info",
    "get_all_tracks_info",
    "get_playing_clips",
    "get_track_routing",
    "get_track_info",
])

# A browser cache older than this is reported as stale: the device list drifts
# whenever packs are installed or Live updates.
_CACHE_STALE_SECONDS = 6 * 3600

# Track names that imply something outside Live is wired into the show. The
# house rig names these explicitly (e.g. "FX DELAY +OSC [192.168.1.3:2223]" or
# "VSync2 Group"), so an operator can see at a glance which endpoints a set
# expects to exist.
_EXTERNAL_NAME_PATTERNS = (
    re.compile(r"\[\s*\d{1,3}(?:\.\d{1,3}){3}:\d{1,5}\s*\]"),  # [ip:port]
    re.compile(r"\bOSC\b", re.IGNORECASE),
    re.compile(r"vsync|videosync", re.IGNORECASE),
    re.compile(r"ableset", re.IGNORECASE),
    re.compile(r"touchdesigner|\bNDI\b|resolume", re.IGNORECASE),
    re.compile(r"\bMIDI\b[^|]*\b(?:CC|QUE)\b", re.IGNORECASE),
)

# Version literals that must agree. Duplicated (deliberately, and narrowly)
# from tests/test_version_sync.py: the server has to be able to answer this
# question at runtime, without importing the test suite.
_VERSION_SOURCES = (
    ("pyproject.toml", r'^version\s*=\s*"([^"]+)"'),
    ("MCP_Server/version.py", r'^__version__\s*=\s*"([^"]+)"'),
    ("AbleBridgePlus/version.py", r'^SCRIPT_VERSION\s*=\s*"([^"]+)"'),
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _summarise(items: List[str], limit: int = 6) -> str:
    """Join findings for a detail string, capping the list so it stays legible."""
    items = list(items)
    if not items:
        return ""
    shown = "; ".join(items[:limit])
    if len(items) > limit:
        shown += "; (+{0} more)".format(len(items) - limit)
    return shown


def _repo_root() -> Path:
    """Repository root: MCP_Server/tools/preflight.py -> parents[2]."""
    return Path(__file__).resolve().parents[2]


def _collect_versions() -> Dict[str, Optional[str]]:
    """Read every declared release version from disk (None when unreadable)."""
    versions: Dict[str, Optional[str]] = {}
    root = _repo_root()
    for rel_path, pattern in _VERSION_SOURCES:
        try:
            text = (root / rel_path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            versions[rel_path] = None
            continue
        match = re.search(pattern, text, re.MULTILINE)
        versions[rel_path] = match.group(1) if match else None
    return versions


def _browser_cache_snapshot() -> Dict[str, Any]:
    """Cheap read of the in-memory browser cache (state only, no Ableton)."""
    try:
        with state.browser_cache_lock:
            count = len(state.browser_cache_flat)
            timestamp = state.browser_cache_timestamp
            populating = bool(state.browser_cache_populating)
    except Exception:  # never let a cache detail sink the report
        logger.debug("browser cache snapshot failed", exc_info=True)
        return {"count": 0, "age_seconds": None, "populating": False}
    return {
        "count": count,
        "age_seconds": (time.time() - timestamp) if timestamp else None,
        "populating": populating,
    }


# ---------------------------------------------------------------------------
# Session snapshot (read-only, one batched pass)
# ---------------------------------------------------------------------------

def _collect_session() -> Dict[str, Any]:
    """Gather everything the checks need, tolerating partial failure.

    Top-level command failures are recorded in ``fetch_errors`` and degrade the
    ``session_data`` check; a single track that cannot be read is recorded per
    track and only degrades the checks that depend on it.
    """
    data: Dict[str, Any] = {
        "session_info": {},
        "tracks": [],
        "routing": {},
        "track_details": {},
        "playing_clips": [],
        "fetch_errors": [],
        "unread_tracks": [],
    }

    try:
        ableton = get_ableton_connection()
    except Exception as e:
        data["fetch_errors"].append("ableton_connection: {0}".format(e))
        return data

    def _send(command: str, params: Optional[Dict[str, Any]] = None):
        if command not in _READ_COMMANDS:  # defence in depth; never expected
            raise RuntimeError("preflight may not send {0}".format(command))
        result = ableton.send_command(command, params or {})
        return result if isinstance(result, dict) else {}

    top_level = (
        ("get_session_info", "session_info"),
        ("get_all_tracks_info", "tracks_payload"),
        ("get_playing_clips", "playing"),
    )
    payloads: Dict[str, Any] = {}
    for command, key in top_level:
        try:
            payloads[key] = _send(command)
        except Exception as e:
            logger.warning("preflight: %s failed: %s", command, e)
            data["fetch_errors"].append("{0}: {1}".format(command, e))
            payloads[key] = {}

    data["session_info"] = payloads.get("session_info") or {}

    tracks_payload = payloads.get("tracks_payload") or {}
    tracks = tracks_payload.get("tracks") if isinstance(tracks_payload, dict) else tracks_payload
    data["tracks"] = tracks if isinstance(tracks, list) else []

    playing = payloads.get("playing") or {}
    clips = playing.get("playing_clips") if isinstance(playing, dict) else playing
    data["playing_clips"] = clips if isinstance(clips, list) else []

    # Per-track reads: routing for the routing check, clip slots for the
    # content check. Both are read-only and individually guarded.
    for track in data["tracks"]:
        index = track.get("index")
        if index is None:
            continue
        try:
            routing = _send("get_track_routing", {"track_index": index})
            if routing:
                data["routing"][index] = routing
        except Exception as e:
            data["unread_tracks"].append("{0} ({1}): routing unreadable".format(
                track.get("name"), e))
        if track.get("is_group_track"):
            # Group tracks cannot hold clips, so skip the extra round trip.
            continue
        try:
            detail = _send("get_track_info", {"track_index": index})
            slots = detail.get("clip_slots") or []
            data["track_details"][index] = {
                "clip_count": sum(1 for s in slots if s.get("has_clip")),
            }
        except Exception as e:
            data["unread_tracks"].append("{0} ({1}): clip slots unreadable".format(
                track.get("name"), e))

    return data


# ---------------------------------------------------------------------------
# Checks — each takes the snapshot and returns {status, detail}
# ---------------------------------------------------------------------------

def _check_session_data(session: Dict[str, Any]) -> Dict[str, str]:
    """Did the read pass actually get the data the other checks need?"""
    errors = session.get("fetch_errors") or []
    tracks = session.get("tracks") or []
    if not errors:
        return {"status": PASS,
                "detail": "{0} tracks, {1} playing clips read from Ableton".format(
                    len(tracks), len(session.get("playing_clips") or []))}
    if not tracks:
        return {"status": FAIL,
                "detail": "session data unavailable: {0}".format(_summarise(errors))}
    return {"status": WARN,
            "detail": "partial session data: {0}".format(_summarise(errors))}


def _check_group_track_devices(session: Dict[str, Any]) -> Dict[str, str]:
    """Group tracks holding devices process the summed child signal."""
    offenders: List[str] = []
    for track in session.get("tracks") or []:
        if not track.get("is_group_track"):
            continue
        devices = track.get("devices") or []
        if devices:
            names = [d.get("name") or d.get("class_name") or "device" for d in devices]
            offenders.append("{0} -> {1}".format(track.get("name"), ", ".join(names)))
    if offenders:
        return {"status": WARN,
                "detail": "devices loaded on group/bus tracks (they process the "
                          "summed child signal): {0}".format(_summarise(offenders))}
    return {"status": PASS, "detail": "no devices on group/bus tracks"}


def _check_output_routing(session: Dict[str, Any]) -> Dict[str, str]:
    """Missing output routing, or routing to a target Live no longer offers.

    Ableton keeps a track's saved output even after the target disappears
    (renamed group, unplugged interface), so "type not in available types" is
    the read-only signal that a track is routed into the void. A MIDI track
    with no audio output is normal (control/lyrics tracks), so it is reported
    without being flagged; an audio or group track with no output is a warning.
    """
    tracks = session.get("tracks") or []
    routing = session.get("routing") or {}
    missing: List[str] = []
    stale: List[str] = []
    unread: List[str] = []
    silent_midi: List[str] = []

    for track in tracks:
        index = track.get("index")
        name = track.get("name")
        info = routing.get(index)
        if not isinstance(info, dict):
            unread.append(str(name))
            continue
        current = info.get("output_routing_type")
        available = [a for a in (info.get("available_output_types") or []) if a]
        is_midi = bool(track.get("is_midi") or track.get("is_midi_track"))
        if not current:
            missing.append("{0}: no output routing".format(name))
        elif current == "No Output":
            if is_midi:
                silent_midi.append(str(name))
            else:
                missing.append("{0}: no output routing".format(name))
        elif current == "Sends Only":
            continue  # deliberate parallel-FX routing, not a fault
        elif available and current not in available:
            stale.append("{0}: '{1}' is not an available output".format(name, current))

    if stale:
        return {"status": FAIL,
                "detail": "tracks routed to a target Live does not offer: "
                          "{0}".format(_summarise(stale))}
    if missing or unread:
        parts = []
        if missing:
            parts.append(_summarise(missing))
        if unread:
            parts.append("routing unreadable for: {0}".format(_summarise(unread)))
        return {"status": WARN, "detail": " | ".join(parts)}
    detail = "all {0} tracks route to a valid output".format(len(tracks))
    if silent_midi:
        detail += " ({0} silent MIDI track(s): {1})".format(
            len(silent_midi), _summarise(silent_midi))
    return {"status": PASS, "detail": detail}


def _check_mute_solo_state(session: Dict[str, Any]) -> Dict[str, str]:
    """Clips playing on muted tracks, and solo/mute set on the same track."""
    tracks = {t.get("index"): t for t in (session.get("tracks") or [])}
    silenced: List[str] = []
    seen = set()
    for clip in session.get("playing_clips") or []:
        index = clip.get("track_index")
        track = tracks.get(index)
        if not track or not track.get("mute"):
            continue
        if index in seen:
            continue
        seen.add(index)
        silenced.append("{0}: '{1}' is {2} on a muted track".format(
            track.get("name"), clip.get("clip_name") or "clip",
            clip.get("status") or "playing"))
    contradictions: List[str] = []
    for track in tracks.values():
        if track.get("solo") and track.get("mute"):
            contradictions.append(str(track.get("name")))

    if silenced or contradictions:
        parts = []
        if silenced:
            parts.append(_summarise(silenced))
        if contradictions:
            parts.append("soloed and muted at the same time: {0}".format(
                _summarise(contradictions)))
        return {"status": WARN, "detail": " | ".join(parts)}
    return {"status": PASS,
            "detail": "no muted/playing or solo/mute conflicts"}


def _check_external_integrations(session: Dict[str, Any]) -> Dict[str, str]:
    """List the external endpoints this set's track names declare."""
    found: List[str] = []
    for track in session.get("tracks") or []:
        name = track.get("name") or ""
        hits = []
        for pattern in _EXTERNAL_NAME_PATTERNS:
            match = pattern.search(name)
            if match:
                hits.append(match.group(0).strip())
        if hits:
            found.append("{0} [{1}]".format(name, ", ".join(sorted(set(hits)))))
    if found:
        return {"status": PASS,
                "detail": "external endpoints wired by track names: "
                          "{0}".format(_summarise(found))}
    return {"status": PASS,
            "detail": "no external-integration track names found (no OSC/AbleSet/"
                      "VSync endpoints declared)"}


def _check_browser_cache(session: Dict[str, Any]) -> Dict[str, str]:
    """Device/browser cache presence and age, straight from state."""
    cache = session.get("browser_cache") or {}
    count = int(cache.get("count") or 0)
    age = cache.get("age_seconds")
    if cache.get("populating"):
        return {"status": PASS, "detail": "browser cache scan in progress ({0} items)".format(count)}
    if count == 0:
        return {"status": WARN,
                "detail": "browser cache is empty - search_browser and URI "
                          "lookups will fail until refresh_browser_cache runs"}
    if age is not None and age > _CACHE_STALE_SECONDS:
        return {"status": WARN,
                "detail": "{0} items, {1:.1f}h old - refresh_browser_cache after "
                          "installing packs or updating Live".format(count, age / 3600.0)}
    if age is None:
        return {"status": PASS, "detail": "{0} items cached".format(count)}
    return {"status": PASS,
            "detail": "{0} items, refreshed {1:.0f}s ago".format(count, age)}


def _check_version_consistency(session: Dict[str, Any]) -> Dict[str, str]:
    """pyproject vs MCP_Server/version.py vs the remote script's version."""
    versions = session.get("versions")
    if not isinstance(versions, dict):
        versions = _collect_versions()
    readable = {k: v for k, v in versions.items() if v}
    if not readable:
        return {"status": WARN,
                "detail": "could not read any version declaration ({0})".format(
                    ", ".join(versions) or "no files found")}
    distinct = sorted(set(readable.values()))
    if len(distinct) > 1:
        return {"status": WARN,
                "detail": "version drift - {0}".format(
                    _summarise("{0}={1}".format(k, v) for k, v in readable.items()))}
    missing = [k for k, v in versions.items() if not v]
    if missing:
        return {"status": WARN,
                "detail": "version {0} agrees where readable, but {1} could not be "
                          "read".format(distinct[0], ", ".join(missing))}
    return {"status": PASS,
            "detail": "all {0} declarations agree on {1}".format(
                len(readable), distinct[0])}


def _check_session_content(session: Dict[str, Any]) -> Dict[str, str]:
    """At least one track holding clips, and scenes to play them from."""
    tracks = session.get("tracks") or []
    details = session.get("track_details") or {}
    session_info = session.get("session_info") or {}
    scenes = session_info.get("scene_count")
    scene_text = "{0} scenes".format(scenes) if scenes is not None else "scene count unknown"

    if not tracks:
        return {"status": FAIL, "detail": "the Live Set has no tracks at all"}

    with_clips = [index for index, detail in details.items()
                  if isinstance(detail, dict) and (detail.get("clip_count") or 0) > 0]
    # Group tracks cannot hold clips and are not read for slots.
    expected = [t for t in tracks if not t.get("is_group_track")]
    read_failed = max(0, len(expected) - len(details))

    if with_clips:
        return {"status": PASS,
                "detail": "{0} of {1} playable tracks hold session clips, "
                          "{2}".format(len(with_clips), len(expected), scene_text)}
    if read_failed:
        return {"status": WARN,
                "detail": "no session clips found, but clip slots were unreadable on "
                          "{0} of {1} non-group tracks - result is inconclusive "
                          "({2})".format(read_failed, len(expected), scene_text)}
    return {"status": WARN,
            "detail": "no session-view clips on any of {0} tracks ({1}) - fine for "
                      "an arrangement-based show, suspicious for a clip-launch "
                      "set".format(len(tracks), scene_text)}


# Registry order is the order the checks are reported in.
_CHECKS = (
    ("session_data", _check_session_data),
    ("group_track_devices", _check_group_track_devices),
    ("output_routing", _check_output_routing),
    ("mute_solo_state", _check_mute_solo_state),
    ("external_integrations", _check_external_integrations),
    ("browser_cache", _check_browser_cache),
    ("version_consistency", _check_version_consistency),
    ("session_content", _check_session_content),
)


def _combine_status(checks: List[Dict[str, str]]) -> str:
    """Worst status wins: any fail -> fail, else any warn -> warn, else pass."""
    statuses = {c.get("status") for c in checks}
    if FAIL in statuses:
        return FAIL
    if WARN in statuses:
        return WARN
    return PASS


def _normalise(name: str, result: Any) -> Dict[str, str]:
    """Force a check's return value into {name, status, detail}."""
    if not isinstance(result, dict):
        return {"name": name, "status": WARN,
                "detail": "check returned no verdict ({0})".format(type(result).__name__)}
    status = result.get("status")
    if status not in _STATUSES:
        status = WARN
    return {"name": name, "status": status,
            "detail": str(result.get("detail") or "")}


def _run_checks(session: Dict[str, Any]) -> List[Dict[str, str]]:
    """Run every check in isolation; one crash never aborts the report."""
    report: List[Dict[str, str]] = []
    for name, check in _CHECKS:
        try:
            result = check(session)
        except Exception as e:
            logger.warning("preflight check %s crashed: %s", name, e)
            result = {"status": FAIL,
                      "detail": "check crashed: {0}: {1}".format(type(e).__name__, e)}
        report.append(_normalise(name, result))
    return report


def register_tools(mcp):

    @mcp.tool()
    @_tool_handler("running show preflight")
    def show_preflight(ctx: Context) -> str:
        """
        Read-only pre-show audit: is this Live Set safe to play tonight?

        Answers the question before doors without changing anything in Live.
        Checks: devices on group/bus tracks, tracks with no output routing or
        routing to a target Live no longer offers, clips playing on muted
        tracks (and solo+mute contradictions), external endpoints declared by
        track names (OSC/AbleSet/VSync), browser-cache presence and age,
        version drift between pyproject.toml, MCP_Server/version.py and the
        remote script, and whether the set actually contains tracks with clips.

        Every check is independent: a check that fails or crashes is reported
        on its own and the rest of the report still comes back. Returns JSON
        with overall `status` (pass/warn/fail), per-status counts, and a
        `checks` list of {name, status, detail}.
        """
        session = _collect_session()
        # Cheap local facts, gathered after the Ableton pass so a connection
        # failure cannot stop them from being reported.
        session["versions"] = _collect_versions()
        session["browser_cache"] = _browser_cache_snapshot()

        checks = _run_checks(session)
        counts = {status: sum(1 for c in checks if c["status"] == status)
                  for status in _STATUSES}
        overall = _combine_status(checks)

        result = {
            "tool": "show_preflight",
            "read_only": True,
            "status": overall,
            "summary": "{0} checks: {1} pass, {2} warn, {3} fail".format(
                len(checks), counts[PASS], counts[WARN], counts[FAIL]),
            "counts": counts,
            "checks": checks,
        }
        if session.get("unread_tracks"):
            result["unread_tracks"] = list(session["unread_tracks"])
        return json.dumps(result, default=str)
