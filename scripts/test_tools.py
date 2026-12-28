"""Systematically test every registered tool against the live Ableton connection.

Usage:
    python scripts/test_tools.py [--quick] [--write] [--only LIST] [--exclude LIST]
                                 [--timeout SECONDS] [--report PATH]
                                 [--report-every N] [--dry-run]

--quick              skip slow tools (browser cache scan, big reads)
--write              allow safe write operations (tempo, volume, mute, ...);
                     also creates the test clip so clip tools exercise content
--only a,b           sweep only tools whose name contains one of the substrings
--exclude a,b        drop tools whose name contains one of the substrings
--timeout SECONDS    per-tool timeout (default 5s; was a hard-coded 25s)
--report PATH        report path (default: <tmp>/tool_test_report.txt)
--report-every N     rewrite the .txt report every N tools (default 1)
--dry-run            print the selection and exit; never touches Ableton
--allow-empty-setup  continue even when the test clip could not be created

Incremental output (this is why a killed run still leaves results):

* ``<report>.jsonl`` is appended and flushed for **every** tool, so a hard kill
  loses at most the tool that was in flight.
* The human report is rewritten atomically every ``--report-every`` tools
  (default: every tool) and once more on exit/interrupt/abort.

Buckets in the report (only the first is "bugs"):

    EXCEPTIONS            -32603 / local crash  -> real bugs
    TIMEOUTS              no response in N s    -> real bugs
    HANDLED ERRORS        tool said status=error-> check whether expected
    BAD TEST ARGS         -32602                -> the sweep's args are wrong,
                                                    not the server
    PRECONDITION-GATED    "No clip in slot" etc -> missing test content, so one
                                                    unmet setup step is not
                                                    reported as 300 bugs
    KNOWN UNSUPPORTED     M4L tools / APIs absent from this Live build

Exit codes:
    0  no failures (only ok / skipped / unsupported / bad-args / precondition)
    1  at least one exception, timeout or handled error
    2  fatal: setup failed or the sweep could not run
    130 interrupted (Ctrl-C); the partial report is still written
"""

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_TIMEOUT = 5.0
DEFAULT_REPORT = os.path.join(tempfile.gettempdir(), 'tool_test_report.txt')

# Tools that require a running Max for Live bridge device; skipped in sweeps
try:
    from scripts._m4l_skip import M4L_ONLY as _M4L_ONLY
except ImportError:  # pragma: no cover - only when run as a bare file
    try:
        from _m4l_skip import M4L_ONLY as _M4L_ONLY
    except ImportError:
        _M4L_ONLY = []
M4L_ONLY = set(_M4L_ONLY)

# Tools whose backing API does not exist in this Live build / device tree.
# Kept out of the failure count so genuine breakage stands out.
KNOWN_UNSUPPORTED: Dict[str, str] = {
    # MixerDevice.track_delay is missing from Live 12.4.2's Python API; the
    # tools themselves report {"status": "unsupported"} when they can.
    'get_track_delay': 'Live 12.4.2 API has no MixerDevice.track_delay',
    'set_track_delay': 'Live 12.4.2 API has no MixerDevice.track_delay',
}

# Tools that are fine but slow enough to distort a quick pass.
SLOW_TOOLS = {
    'refresh_browser_cache', 'get_browser_tree', 'search_browser',
    'get_browser_items_at_path', 'get_all_tracks_info', 'get_session_stats',
    'get_audio_analysis', 'analyze_dynamics_range', 'get_spectrum',
    'analyze_track_spectrum', 'analyze_track_audio', 'analyze_cross_track_audio',
}

# Tools that are risky in a live session (create/delete/duplicate/etc.)
DESTRUCTIVE = {
    'delete_track', 'delete_clip', 'delete_scene', 'delete_device',
    'delete_return_track', 'duplicate_track', 'duplicate_clip',
    'duplicate_scene', 'duplicate_clip_loop', 'duplicate_clip_region',
    'create_midi_track', 'create_audio_track', 'create_clip',
    'create_return_track', 'create_scene', 'group_tracks',
    'freeze_track', 'unfreeze_track', 'audio_to_midi',
    'sliced_simpler_to_drum_rack', 'create_midi_track_with_simpler',
    'delete_time', 'duplicate_time', 'insert_silence',
    'delete_backup', 'restore_session', 'delete_snapshot',
    'delete_all_snapshots', 'delete_macro', 'delete_scene_macro',
    'delete_live_preset', 'delete_mix_preset', 'delete_lighting_scene',
    'clear_clip_notes', 'clear_clip_automation', 'clear_track_automation',
    'remove_notes_range', 'crop_clip', 'reverse_clip', 'capture_midi',
    'stop_playback', 'stop_arrangement_recording', 'emergency_stop',
    'panic_mute', 'panic_unmute', 'activate_backup_scene',
    'fire_scene', 'fire_clip', 'stop_clip', 'fire_scene_as_selected',
    'load_instrument_or_effect', 'load_sample', 'load_drum_kit',
    'set_next_song', 'play_cued_song', 'jump_to_next_song',
    'start_arrangement_recording', 'trigger_session_record',
    'set_song_time', 'set_playback_position', 'move_clip_playing_pos',
    'undo', 'redo', 'save_snapshot', 'snapshot_all_devices',
    'morph_between_snapshots', 'restore_group_snapshot',
    'backup_session', 'save_backup_preset', 'load_backup_preset',
    'save_lighting_scene', 'save_audio_preset', 'save_video_preset',
    'save_effect_chain', 'load_effect_chain', 'save_chain_template',
    'apply_effect_chain', 'generate_midi', 'generate_preset',
    'save_scene_macro', 'create_scene_macro', 'save_macro_controller',
    'assign_cc_channel', 'set_plugin_parameter_cc', 'send_raw_cc',
    'set_dmx_channel', 'configure_spout', 'play_video_clip',
    'delete_video_clip', 'create_video_clip',
    # undo/restore tools must never be swept, even with --write
    'rollback', 'restore_checkpoint', 'safe_experiment',
}

# Hand-crafted safe arguments per tool (must be non-destructive)
SAFE_ARGS: Dict[str, Dict[str, Any]] = {
    'get_track_info': {'track_index': 0},
    'get_device_presets': {'track_index': 0, 'device_index': 0},
    'get_track_by_name': {'name': '1-MIDI'},
    'get_all_tracks_info': {},
    'get_return_tracks_info': {},
    'get_master_track_info': {},
    'get_track_routing': {'track_index': 0},
    'get_track_clips': {'track_index': 0},
    'get_clip_info': {'track_index': 0, 'clip_index': 0},
    'get_tracks_with_clips': {},
    'get_track_volume': {'track_index': 0},
    'get_track_pan': {'track_index': 0},
    'get_track_mute': {'track_index': 0},
    'get_track_solo': {'track_index': 0},
    'get_track_sends': {'track_index': 0},
    'get_track_devices': {'track_index': 0},
    'get_device_parameters': {'track_index': 0, 'device_index': 0},
    'get_device_parameter': {'track_index': 0, 'device_index': 0, 'parameter_index': 0},
    'get_device_info': {'track_index': 0, 'device_index': 0},
    'get_scene_info': {'scene_index': 0},
    'get_scenes': {},
    'get_scene_names': {},
    'get_session_info': {},
    'get_song_info': {},
    'get_tempo': {},
    'get_time_signature': {},
    'get_playback_state': {},
    'get_current_time': {},
    'get_is_playing': {},
    'get_is_recording': {},
    'get_metronome': {},
    'get_loop': {},
    'get_arrangement_clips': {'track_index': 0},
    'get_automation_lanes': {'track_index': 0},
    'get_browser_tree': {'category_type': 'all'},
    'search_browser': {'query': 'kick'},
    'get_browser_items_at_path': {'path': 'instruments'},
    'get_show_time': {},
    'get_show_status': {},
    'get_song_timings': {},
    'get_session_stats': {},
    'get_track_stats': {'track_index': 0},
    'get_cpu_usage': {},
    'get_memory_usage': {},
    'get_peak_levels': {},
    'get_plugin_presets': {'track_index': 0, 'device_index': 0},
    'get_latency': {},
    'get_audio_interfaces': {},
    'get_cue_volume': {},
    'get_crossfader': {},
    'get_emergency_status': {},
    'get_backup_status': {},
    'list_backups': {},
    'list_snapshots': {},
    'get_snapshot_details': {'snapshot_id': 'x'},
    'list_scene_macros': {},
    'list_macros': {},
    'list_live_presets': {},
    'list_mix_presets': {},
    'list_lighting_presets': {},
    'list_video_presets': {},
    'get_lighting_presets': {},
    'get_video_presets_list': {},
    'list_instrument_rack_presets': {},
    'get_cc_map': {'track_index': 0},
    'list_cc_maps': {},
    'get_midi_mappings': {},
    'get_highlighted_clip_slot': {},
    'get_audio_analysis': {'track_index': 0},
    'get_spectrum': {'track_index': 0},
    'get_levels': {'track_index': 0},
    'get_average_levels': {'track_index': 0},
    'analyze_dynamics_range': {'track_index': 0},
    'get_dmx_status': {},
    'get_video_tracks': {},
    'get_show_clock': {},
    'get_show_time_data': {},
    'get_performance_trends': {},
    'get_mix_history': {},
    'get_session_history': {},
    'get_cpu_history': {},
    'get_memory_history': {},
    'get_song_performance': {},
    'get_audio_effect_presets': {},
    'get_midi_effect_presets': {},
    'get_sound_design_help': {'sound_type': 'bass', 'style': 'deep'},
    'get_ai_suggestions': {'context': 'mixing'},
    'get_genre_suggestions': {'genre': 'rock', 'track_type': 'drums'},
    'get_arrangement_suggestions': {'song_structure': {'sections': ['intro', 'verse', 'chorus']}},
    'analyze_mix_quality': {'mix_data': {'tracks': 4, 'peak_db': -3.0, 'rms_db': -12.0}},
    'get_template_list': {},
    'get_chain_templates': {},
    'get_snapshots': {},
    'get_workflows': {},
    'get_available_workflows': {},
    'get_effect_chain': {'track_index': 0, 'device_index': 0},
    'get_m4l_status': {},
    'ping_m4l': {},
    'get_m4l_bridge_version': {},
    'get_project_info': {},
    'get_project_path': {},
    'get_live_version': {},
    'get_ableton_version': {},
    'get_app_version': {},
    'get_song': {},
    'get_setlist': {},
    'get_current_song': {},
    'get_next_song': {},
    'get_queued_songs': {},
    'get_show_data': {},
    'get_clock': {},
    'get_performance_timings': {},
}

# Safe write tools (allowed with --write)
SAFE_WRITES = {
    'set_tempo': {'tempo': 120.0},
    'set_metronome': {'enabled': False},
    'set_cue_volume': {'value': 0.5},
    'set_track_volume': {'track_index': 0, 'volume': 0.8},
    'set_track_pan': {'track_index': 0, 'value': 0.0},
    'set_track_mute': {'track_index': 0, 'mute': False},
    'set_track_solo': {'track_index': 0, 'solo': False},
    'set_master_volume': {'volume': 0.8},
    'set_crossfader': {'value': 0.5},
    'set_show_tempo': {'tempo': 120},
    'start_show_clock': {'tempo': 120},
    'stop_show_clock': {},
    'start_performance_timer': {'song_name': 'test'},
    'stop_performance_timer': {'song_name': 'test'},
    'start_song_timer': {'song_name': 'test'},
    'stop_song_timer': {},
    'set_song_loop': {'enabled': False},
    'continue_playing': {},
    'set_track_name': {'track_index': 0, 'name': '1-MIDI'},
    'set_clip_name': {'track_index': 0, 'clip_index': 0, 'name': 'test-clip'},
    'set_scene_name': {'scene_index': 0, 'name': 'test-scene'},
    'refresh_browser_cache': {},
    'set_device_parameter': {'track_index': 0, 'device_index': 0, 'parameter_index': 0, 'value': 0.5},
    'set_device_enabled': {'track_index': 0, 'device_index': 0, 'enabled': True},
    'set_macro_value': {'macro_id': '0', 'value': 0.5},
    'set_panning_mode': {'track_index': 0, 'mode': 0},
    'set_split_stereo_pan': {'track_index': 0, 'left': 0.0, 'right': 0.0},
    'set_crossfade_assign': {'track_index': 0, 'assign': 0},
    'set_track_delay': {'track_index': 0, 'delay': 0.0},
    'set_track_send': {'track_index': 0, 'send_index': 0, 'value': 0.0},
    'set_track_arm': {'track_index': 0, 'arm': False},
    'set_track_color': {'track_index': 0, 'color_index': 0},
    'set_clip_color': {'track_index': 0, 'clip_index': 0, 'color_index': 0},
    'set_clip_looping': {'track_index': 0, 'clip_index': 0, 'looping': False},
    'set_clip_grid': {'track_index': 0, 'clip_index': 0, 'grid_quantization': 16},
    'set_track_monitoring': {'track_index': 0, 'state': 0},
    'set_track_fold': {'track_index': 0, 'fold_state': False},
    'set_track_routing': {'track_index': 0},
    'set_groove_settings': {'groove_amount': 0.0},
    'set_show_clock': {},
    'set_warp_mode': {'track_index': 0, 'clip_index': 0, 'warp_mode': 'beats'},
    'set_clip_warp': {'track_index': 0, 'clip_index': 0, 'warping_enabled': False},
    'set_clip_legato': {'track_index': 0, 'clip_index': 0, 'legato': False},
    'set_clip_launch_mode': {'track_index': 0, 'clip_index': 0, 'launch_mode': 0},
    'set_clip_start_end': {'track_index': 0, 'clip_index': 0,
                           'start_marker': 0, 'end_marker': 4},
    'set_scene_tempo': {'scene_index': 0, 'tempo': 120.0},
    'set_loop_start': {'position': 0},
    'set_loop_end': {'position': 4},
    'set_loop_length': {'length': 4},
    'set_arrangement_overdub': {'enabled': False},
    'set_playback_position': {'position': 0},
    'set_quantization': {'value': 7},
    'set_session_record': {'enabled': False},
    'set_detail_clip': {'track_index': 0, 'clip_index': 0},
    'select_track': {'track_index': 0},
    'select_scene': {'scene_index': 0},
    'set_next_song': {'song_name': 'test'},
    'set_cc_map': {},
    'save_cc_map': {},
    'set_midi_mapping': {},
    'set_device_chain': {},
    'set_plugin_parameter': {'track_index': 0, 'device_index': 0, 'parameter_name': 'x', 'value': 0.5},
    'set_audio_effect_preset': {},
    'set_midi_effect_preset': {},
    'set_lighting_scene': {},
    'set_video_preset': {},
    'set_transition_preset': {},
    'set_template': {},
    'set_effect_chain': {},
    'set_snapshot': {},
    'set_macro': {},
    'set_macro_controller': {},
    'set_workflow': {},
    'set_available_workflow': {},
    'set_current_song': {},
    'set_queued_songs': {},
    'set_setlist': {},
    'set_show_data': {},
}

# ---------------------------------------------------------------- statuses ---

OK = 'ok'
ERROR = 'error'
EXCEPTION = 'exception'
TIMEOUT = 'timeout'
BAD_ARGS = 'bad-args'
PRECONDITION = 'precondition'
UNSUPPORTED = 'unsupported'

# Only these count as "the server is broken".
FAILURE_STATUSES = (EXCEPTION, TIMEOUT, ERROR)

# "The test environment had no content for this" — one unmet setup step must
# not drown the real bugs, so these are funnelled into their own bucket.
PRECONDITION_PATTERNS: Sequence[Tuple[re.Pattern, str]] = (
    (re.compile(r'no clip in slot', re.I), 'no clip in slot'),
    (re.compile(r'no clip (?:at|in|exists)', re.I), 'no clip'),
    (re.compile(r'\bclip not found\b', re.I), 'clip not found'),
    (re.compile(r'no arrangement clips?', re.I), 'no arrangement clips'),
    (re.compile(r'no notes in (?:the )?clip', re.I), 'no notes in clip'),
    (re.compile(r'no device at', re.I), 'no device at index'),
    (re.compile(r'\bno devices?\b', re.I), 'no devices on track'),
    (re.compile(r'device not found', re.I), 'device not found'),
    (re.compile(r'no audio (?:data|file|sample)', re.I), 'no audio data'),
)


# ------------------------------------------------------------ pure helpers ---

def parse_substr_list(raw: Optional[str]) -> Tuple[str, ...]:
    """``'automation, clip'`` -> ``('automation', 'clip')`` (lower-cased)."""
    if not raw:
        return ()
    parts = (p.strip().lower() for p in str(raw).split(','))
    return tuple(p for p in parts if p)


def matches_any(name: str, substrings: Iterable[str]) -> bool:
    low = name.lower()
    return any(s.lower() in low for s in substrings)


def select_tools(
    names: Sequence[str],
    only: Iterable[str] = (),
    exclude: Iterable[str] = (),
) -> List[str]:
    """Apply --only / --exclude substring filters, preserving registry order."""
    only = tuple(s.lower() for s in only if s)
    exclude = tuple(s.lower() for s in exclude if s)
    out = []
    for name in names:
        if only and not matches_any(name, only):
            continue
        if exclude and matches_any(name, exclude):
            continue
        out.append(name)
    return out


# Backstop for the hand-maintained DESTRUCTIVE / SAFE_WRITES lists: any tool
# whose name reads as a write is skipped unless --write is given. A plain sweep
# once created a track, grouped and renamed tracks, added 21 clips and changed
# the tempo on a live set, so the lists alone are not trusted.
_LOOKS_MUTATING = re.compile(
    r"^(set_|create_|delete_|duplicate_|move_|rename_|group_|ungroup_|record_|"
    r"fire_|stop_|arm_|load_|apply_|save_|generate_|program_|sort_|crop_|"
    r"reverse_|insert_|clear_|remove_|add_|import_|write_|trigger_|start_|"
    r"begin_|capture_|consolidate_|flatten_|quantize_|transpose_|nudge_|"
    r"swap_|assign_|register_|subscribe_|unsubscribe_|panic_|freeze_|bounce_|"
    r"overwrite_|reset_|restore_|undo_|redo_|snapshot_|morph_|execute_|"
    r"send_|warp_|autowarp_|split_|join_|pack_|unpack_|commit_|revert_)"
)


# Positive read-only classification. A plain sweep must never mutate a live
# set, and a denylist of write-shaped names was repeatedly incomplete (tools
# like `humanize_notes`, `rollback`, `setup_send_return`, `batch_set_mixer` and
# `tap_tempo` do not start with a standard mutation verb). Anything whose name
# is not recognisably a read-only query is therefore skipped unless --write.
_READ_ONLY_PREFIXES = (
    'get_', 'list_', 'analyze_', 'compare_', 'search_', 'detect_', 'find_',
    'measure_', 'suggest_', 'probe_', 'scan_', 'ping_',
)
_READ_ONLY_NAMES = frozenset({
    'doctor', 'show_preflight', 'session_integrity_report', 'autopilot_status',
    'checkpoint_diff', 'recall_preferences',
    'clip_beat_to_sample_time', 'clip_sample_to_beat_time',
})
# Read-shaped names that still write to disk (snapshot file in the home dir).
_NEVER_READ_ONLY = frozenset({'get_session_snapshot', 'get_m4l_status'})


def _looks_read_only(name: str) -> bool:
    """True only for names positively classified as read-only queries."""
    if name in _NEVER_READ_ONLY:
        return False
    if name in _READ_ONLY_NAMES:
        return True
    return (name.startswith(_READ_ONLY_PREFIXES)
            and not _LOOKS_MUTATING.search(name))


def classify_skip(
    name: str,
    *,
    allow_write: bool = False,
    quick: bool = False,
) -> Optional[Tuple[str, str]]:
    """Return ``(category, reason)`` when a tool must not be called at all.

    Categories: ``unsupported``, ``destructive``, ``quick``, ``read-only``.
    """
    if name in M4L_ONLY:
        return ('unsupported', 'requires Max for Live bridge (no .amxd in this build)')
    if name in KNOWN_UNSUPPORTED:
        return ('unsupported', KNOWN_UNSUPPORTED[name])
    if name in DESTRUCTIVE:
        return ('destructive', 'creates/deletes/fires — out of scope for a sweep')
    if quick and name in SLOW_TOOLS:
        return ('quick', 'slow tool skipped by --quick')
    if not allow_write and (name in SAFE_WRITES or _LOOKS_MUTATING.search(name)
                            or not _looks_read_only(name)):
        # Positive allowlist only: DESTRUCTIVE/SAFE_WRITES are hand-maintained
        # and were repeatedly incomplete. Anything not clearly a read query
        # needs --write.
        if name in SAFE_WRITES or _LOOKS_MUTATING.search(name):
            return ('read-only', 'name implies a write; needs --write')
        return ('read-only', 'not classified read-only; needs --write')
    return None


def build_selection(
    names: Sequence[str],
    *,
    only: Iterable[str] = (),
    exclude: Iterable[str] = (),
    allow_write: bool = False,
    quick: bool = False,
) -> Tuple[List[str], List[Dict[str, str]], List[str]]:
    """Return ``(candidates, skipped, filtered_out)`` for a tool-name list."""
    selected = select_tools(names, only, exclude)
    selected_set = set(selected)
    filtered_out = [n for n in names if n not in selected_set]
    candidates: List[str] = []
    skipped: List[Dict[str, str]] = []
    for name in selected:
        reason = classify_skip(name, allow_write=allow_write, quick=quick)
        if reason is None:
            candidates.append(name)
        else:
            skipped.append({'tool': name, 'category': reason[0], 'reason': reason[1]})
    return candidates, skipped, filtered_out


def build_args(tool_name: str, tool_def: Dict[str, Any], allow_write: bool) -> Optional[Dict[str, Any]]:
    """Build arguments for a tool call. Returns None if it should be skipped."""
    if tool_name in DESTRUCTIVE or tool_name in M4L_ONLY:
        return None
    if tool_name in SAFE_ARGS:
        return SAFE_ARGS[tool_name]
    if allow_write and tool_name in SAFE_WRITES:
        return SAFE_WRITES[tool_name]
    # Generic fallback from inputSchema
    schema = tool_def.get('inputSchema', {})
    props = schema.get('properties', {})
    args = {}
    for pname, pmeta in props.items():
        ptype = pmeta.get('type', 'string')
        pdesc = (pmeta.get('description') or '').lower() if isinstance(pmeta, dict) else ''
        if ptype == 'integer':
            # Validate-style params: a few known value types get real values;
            # everything else uses a safe positive index
            if 'color' in pname or 'color' in pdesc:
                args[pname] = 0
            elif any(w in pname for w in ('mode', 'quantization', 'grid')):
                args[pname] = 1
            else:
                args[pname] = 0
        elif ptype == 'number':
            # Positive values satisfy "must be > 0" validations
            if any(w in pdesc for w in ('length', 'duration', 'positive')) or pname in ('length', 'loop_end', 'end', 'grid_size', 'new_start_time'):
                args[pname] = 4.0
            else:
                args[pname] = 0.0
        elif ptype == 'boolean':
            args[pname] = False
        elif ptype == 'array':
            args[pname] = []
        elif ptype == 'object':
            args[pname] = {}
        else:
            args[pname] = ''
    return args


def retarget_clip_args(
    tool_name: str,
    args: Optional[Dict[str, Any]],
    clip_track: int,
    clip_slot: int,
) -> Optional[Dict[str, Any]]:
    """Point clip/note tools at the *verified* setup clip.

    The hand-written args all assume track 0, but the setup clip lives on the
    first MIDI track, which is often not track 0. Without this, dozens of clip
    tools report "No clip in slot" for a clip that exists elsewhere.
    """
    if not args or 'track_index' not in args:
        return args
    low = tool_name.lower()
    if ('clip_index' not in args and 'clip' not in low and 'note' not in low):
        return args
    retargeted = dict(args)
    retargeted['track_index'] = clip_track
    if 'clip_index' in retargeted:
        retargeted['clip_index'] = clip_slot
    return retargeted


def response_text(resp: Dict[str, Any]) -> str:
    """Pull the text payload out of an MCP tools/call response."""
    content = resp.get('content') or []
    if content and isinstance(content, list) and isinstance(content[0], dict):
        return content[0].get('text', '') or ''
    return ''


def parse_envelope(text: str) -> Optional[Dict[str, Any]]:
    """Return the JSON object a tool returned, or None for plain-text tools."""
    if not text or not text.lstrip().startswith('{'):
        return None
    try:
        parsed = json.loads(text)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def precondition_label(*texts: Optional[str]) -> Optional[str]:
    """Classify 'the test set lacks content' messages; None means not one."""
    for text in texts:
        if not text:
            continue
        for pattern, label in PRECONDITION_PATTERNS:
            if pattern.search(text):
                return label
        env = parse_envelope(text)
        if env:
            for key in ('error', 'message', 'reason', 'detail'):
                value = env.get(key)
                blob = json.dumps(value) if isinstance(value, (dict, list)) else str(value or '')
                for pattern, label in PRECONDITION_PATTERNS:
                    if blob and pattern.search(blob):
                        return label
    return None


def message_from(text: str, error: Optional[Dict[str, Any]]) -> str:
    """Human-readable reason for a non-ok result."""
    if error:
        return str(error.get('message') or error)
    env = parse_envelope(text)
    if env:
        for key in ('message', 'reason', 'error', 'detail'):
            if env.get(key):
                value = env[key]
                return value if isinstance(value, str) else json.dumps(value)
    return (text or '').strip()


def classify_result(
    text: str,
    error: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str]:
    """Map one tool response to ``(status, message)``.

    Precondition messages win over their transport shape: an '-32603' whose
    message is "No clip in slot (track=0, clip=0)" is missing test content,
    not a bug, and must not be counted as one.
    """
    if error:
        code = error.get('code')
        message = str(error.get('message') or '')
        status = BAD_ARGS if code == -32602 else EXCEPTION
    else:
        env = parse_envelope(text)
        if env and (str(env.get('status', '')).lower() in (UNSUPPORTED, 'unavailable')):
            return UNSUPPORTED, message_from(text, None)
        if env and (str(env.get('status', '')).lower() in ('error', 'failed', 'failure')
                    or env.get('success') is False):
            status, message = ERROR, message_from(text, None)
        elif text and text.lstrip().lower().startswith(('error', 'failed')):
            status, message = ERROR, message_from(text, None)
        else:
            status, message = OK, message_from(text, None)

    label = precondition_label(message, text)
    if label and status != OK:
        return PRECONDITION, message or label
    return status, message


def response_ok(resp: Dict[str, Any]) -> Tuple[bool, str]:
    """Strict-enough check for setup calls: did this call actually work?"""
    error = resp.get('error')
    if error:
        return False, str(error.get('message') or error)
    text = response_text(resp)
    env = parse_envelope(text)
    if env:
        if str(env.get('status', '')).lower() in ('error', 'failed', 'failure'):
            return False, message_from(text, None)
        if env.get('success') is False:
            return False, message_from(text, None)
    if text.lstrip().lower().startswith(('error', 'failed')):
        return False, text.strip()[:300]
    return True, text


def summarize(results: Sequence[Dict[str, Any]]) -> Dict[str, int]:
    counts = Counter(r.get('status', OK) for r in results)
    for key in (OK, ERROR, EXCEPTION, TIMEOUT, BAD_ARGS, PRECONDITION, UNSUPPORTED):
        counts.setdefault(key, 0)
    return dict(counts)


def exit_code(counts: Dict[str, int], *, fatal: bool = False, interrupted: bool = False) -> int:
    """0 = clean, 1 = failures, 2 = could not run, 130 = Ctrl-C."""
    if fatal:
        return 2
    if interrupted:
        return 130
    return 1 if any(counts.get(s, 0) for s in FAILURE_STATUSES) else 0


def group_by_message(results: Sequence[Dict[str, Any]], status: str) -> List[Tuple[str, List[str]]]:
    """``[(message, [tool, ...]), ...]`` biggest first, for collapsed sections."""
    groups: Dict[str, List[str]] = {}
    for r in results:
        if r.get('status') != status:
            continue
        key = (r.get('message') or r.get('precondition') or '(no message)').strip()
        key = re.sub(r'\s+', ' ', key)[:160]
        groups.setdefault(key, []).append(r['tool'])
    return sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))


def _json_or_text(value: Any, limit: int = 300) -> str:
    if isinstance(value, str):
        return value[:limit].replace('\n', ' ')
    return json.dumps(value, default=str)[:limit]


def format_report(results: Sequence[Dict[str, Any]], meta: Dict[str, Any]) -> str:
    """Render the report. Section order/headers stay legible to analyze_sweep.py."""
    counts = summarize(results)
    total = meta.get('total', len(results))
    skipped = meta.get('skipped', [])
    filtered = meta.get('filtered_out', [])
    skipped_cats = Counter(s['category'] for s in skipped)

    lines: List[str] = []
    lines.append(f"=== TOOL TEST REPORT ({total} registered tools) ===")
    lines.append(f"started: {meta.get('started', '?')}")
    if meta.get('finished'):
        state = 'aborted' if (meta.get('interrupted') or meta.get('fatal')) else 'finished'
        lines.append(f"{state}: {meta['finished']}")
    else:
        lines.append("INCOMPLETE — sweep was killed before it finished")
    lines.append(
        f"quick={meta.get('quick')} write={meta.get('write')} "
        f"timeout={meta.get('timeout')}s")
    only = ','.join(meta.get('only', ())) or '(none)'
    excl = ','.join(meta.get('exclude', ())) or '(none)'
    lines.append(f"only={only} exclude={excl}")
    lines.append(
        f"swept: {len(results)} of {total} "
        f"(filtered out: {len(filtered)}, skipped: {len(skipped)})")
    # Legacy label kept: scripts/analyze_sweep.py keys off this exact line.
    # The number is *all* skips; the next line breaks it down.
    lines.append(
        f"OK: {counts[OK]}  ERROR(handled): {counts[ERROR]}  "
        f"EXCEPTION: {counts[EXCEPTION]}  TIMEOUT: {counts[TIMEOUT]}  "
        f"SKIPPED(destructive): {len(skipped)}")
    lines.append(
        f"breakdown: bad-args={counts[BAD_ARGS]} "
        f"precondition={counts[PRECONDITION]} unsupported={counts[UNSUPPORTED]} "
        f"skipped(m4l/unsupported)={skipped_cats.get('unsupported', 0)} "
        f"skipped(destructive)={skipped_cats.get('destructive', 0)} "
        f"skipped(read-only)={skipped_cats.get('read-only', 0)} "
        f"skipped(quick)={skipped_cats.get('quick', 0)}")
    if meta.get('elapsed') is not None:
        per = meta['elapsed'] / len(results) if results else 0.0
        lines.append(f"elapsed: {meta['elapsed']:.1f}s ({per:.2f}s/tool average)")
    failures = sum(counts[s] for s in FAILURE_STATUSES)
    lines.append(f"failures: {failures} (exceptions={counts[EXCEPTION]}, "
                 f"timeouts={counts[TIMEOUT]}, handled errors={counts[ERROR]})")
    if meta.get('fatal'):
        lines.append(f"FATAL: {meta['fatal']}")
    lines.append("")
    lines.append("setup:")
    for note in meta.get('setup') or ['(none)']:
        lines.append(f"  {note}")
    lines.append("")

    def section(title: str) -> None:
        lines.append(f"--- {title} ---")

    section("EXCEPTIONS (likely bugs)")
    for r in results:
        if r.get('status') == EXCEPTION:
            payload = {'error': r.get('message') or r.get('text', '')}
            lines.append(f"[{r.get('elapsed', 0)}s] {r['tool']} "
                         f"{_json_or_text(r.get('args', {}))} -> {_json_or_text(payload)}")
    if not any(r.get('status') == EXCEPTION for r in results):
        lines.append("(none)")
    lines.append("")

    section("TIMEOUTS")
    for r in results:
        if r.get('status') == TIMEOUT:
            lines.append(f"{r['tool']} {_json_or_text(r.get('args', {}))} "
                         f"-> no response in {r.get('timeout', meta.get('timeout'))}s")
    if not any(r.get('status') == TIMEOUT for r in results):
        lines.append("(none)")
    lines.append("")

    section("HANDLED ERRORS (check if expected)")
    for r in results:
        if r.get('status') == ERROR:
            body = r.get('text') or json.dumps({'message': r.get('message', '')})
            lines.append(f"{r['tool']} {_json_or_text(r.get('args', {}))} -> {_json_or_text(body)}")
    if not any(r.get('status') == ERROR for r in results):
        lines.append("(none)")
    lines.append("")

    section("OK (sample of 30)")
    oks = [r for r in results if r.get('status') == OK]
    for r in oks[:30]:
        lines.append(f"{r['tool']} -> {_json_or_text(r.get('text', ''), 150)}")
    if len(oks) > 30:
        lines.append(f"... and {len(oks) - 30} more OK")
    if not oks:
        lines.append("(none)")
    lines.append("")

    # ---- appendix (after OK so analyze_sweep.py's section regexes still work)

    section("PRECONDITION-GATED (missing test content — not server bugs)")
    groups = group_by_message(results, PRECONDITION)
    lines.append(f"{counts[PRECONDITION]} tools, {len(groups)} distinct problem(s):")
    for message, tools in groups:
        lines.append(f"  [{len(tools)}] {message}")
        lines.append(f"        tools: {', '.join(sorted(tools))}")
    lines.append("")

    section("BAD TEST ARGS (sweep harness, not the server)")
    for r in results:
        if r.get('status') == BAD_ARGS:
            lines.append(f"{r['tool']} {_json_or_text(r.get('args', {}))} -> {_json_or_text(r.get('message', ''))}")
    if not counts[BAD_ARGS]:
        lines.append("(none)")
    lines.append("")

    section("KNOWN UNSUPPORTED (not failures in this build)")
    unsupported_skip = [s for s in skipped if s['category'] == 'unsupported']
    dynamic = group_by_message(results, UNSUPPORTED)
    if not unsupported_skip and not dynamic:
        lines.append("(none)")
    by_reason: Dict[str, List[str]] = {}
    for s in unsupported_skip:
        by_reason.setdefault(s['reason'], []).append(s['tool'])
    for reason, tools in sorted(by_reason.items(), key=lambda kv: -len(kv[1])):
        lines.append(f"  [{len(tools)}] skipped: {reason}")
        lines.append(f"        tools: {', '.join(sorted(tools))}")
    for message, tools in dynamic:
        lines.append(f"  [{len(tools)}] reported unsupported: {message}")
        lines.append(f"        tools: {', '.join(sorted(tools))}")
    lines.append("")

    section("SKIPPED")
    for cat in ('destructive', 'quick', 'read-only'):
        names = sorted(s['tool'] for s in skipped if s['category'] == cat)
        if names:
            lines.append(f"  [{len(names)}] {cat}: {', '.join(names)}")
    if not any(s['category'] in ('destructive', 'quick', 'read-only') for s in skipped):
        lines.append("(none)")
    lines.append("")

    section("FILTERED OUT")
    if filtered:
        lines.append(f"  [{len(filtered)}] not selected by --only/--exclude: "
                     f"{', '.join(sorted(filtered))}")
    else:
        lines.append("(none)")
    lines.append("")

    if counts[TIMEOUT]:
        lines.append("NOTE: a timeout can leave the Ableton connection mid-command;")
        lines.append("      re-run a single tool with --only <name> --timeout 30 to confirm.")
        lines.append("")

    return "\n".join(lines)


class ReportWriter:
    """Append-only JSONL + periodically rewritten human report.

    A killed sweep must still leave useful output, so the machine-readable log
    is flushed per tool and the text report is rewritten (atomically) at short
    intervals instead of only at the end.
    """

    def __init__(self, path: str, meta: Dict[str, Any], *,
                 report_every: int = 1, echo=print):
        self.path = path
        self.jsonl_path = str(Path(path).with_suffix(Path(path).suffix + '.jsonl'))
        self.meta = meta
        self.report_every = max(1, int(report_every))
        self.echo = echo
        self.results: List[Dict[str, Any]] = []
        self._since_write = 0
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._jsonl = open(self.jsonl_path, 'w', encoding='utf-8')

    def record(self, result: Dict[str, Any]) -> None:
        self.results.append(result)
        self._jsonl.write(json.dumps(result, default=str) + '\n')
        self._jsonl.flush()
        self._since_write += 1
        if self._since_write >= self.report_every:
            self.write_report()

    def write_report(self) -> None:
        self._since_write = 0
        text = format_report(self.results, self.meta)
        tmp = f"{self.path}.tmp"
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                f.write(text)
                f.flush()
            os.replace(tmp, self.path)
        except OSError as e:  # report must not kill the sweep
            self.echo(f"  report write failed: {e}")

    def close(self) -> None:
        self.write_report()
        try:
            self._jsonl.close()
        except Exception:
            pass


# --------------------------------------------------------------- live sweep ---

def load_tools() -> Tuple[Any, List[Dict[str, Any]]]:
    from MCP_Server.server import MCPServer  # lazy: --help/--dry-run stay cheap
    server = MCPServer()
    return server, server.tool_registry.get_all_tools()


async def call_tool(server: Any, name: str, args: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    req = {'method': 'tools/call', 'params': {'name': name, 'arguments': args}}
    return await asyncio.wait_for(server.handle_request(req), timeout=timeout)


async def setup_test_clip(server: Any, timeout: float) -> Tuple[bool, List[str], int, int]:
    """Create a MIDI clip with notes on the first MIDI track.

    Returns ``(ok, notes, track_index, clip_index)``. ``ok`` is False only when
    the clip itself could not be created and verified — the caller aborts,
    because without it every clip tool reports "No clip in slot".
    """
    notes: List[str] = []
    track_index, clip_index = 0, 0
    try:
        resp = await call_tool(server, 'get_session_info', {}, timeout)
        ok, text = response_ok(resp)
        if not ok:
            notes.append(f"get_session_info failed: {text[:200]}")
            return False, notes, track_index, clip_index
        info = parse_envelope(text) or {}
        track_count = int(info.get('track_count', 0) or 0)

        midi_track: Optional[int] = None
        for ti in range(track_count):
            r = await call_tool(server, 'get_track_info', {'track_index': ti}, timeout)
            ok, t = response_ok(r)
            if not ok:
                continue
            if (parse_envelope(t) or {}).get('is_midi_track'):
                midi_track = ti
                break
        if midi_track is None:
            notes.append("no existing MIDI track found; create_clip needs one")
            return False, notes, track_index, clip_index
        track_index = midi_track

        resp = await call_tool(server, 'create_clip', {
            'track_index': track_index, 'clip_index': clip_index, 'length': 4.0}, timeout)
        ok, text = response_ok(resp)
        notes.append(f"create_clip(track={track_index}, slot={clip_index}) -> {text[:160]}")
        if not ok:
            return False, notes, track_index, clip_index

        # Verify: the clip really is there, not just "no error".
        resp = await call_tool(server, 'get_clip_info', {
            'track_index': track_index, 'clip_index': clip_index}, timeout)
        ok, text = response_ok(resp)
        if not ok:
            notes.append(f"verify get_clip_info -> {text[:200]}")
            return False, notes, track_index, clip_index
        info = parse_envelope(text) or {}
        has_clip = info.get('has_clip', info.get('clip', True))
        if has_clip is False:
            notes.append("verify get_clip_info -> has_clip=false")
            return False, notes, track_index, clip_index
        notes.append("verified: clip exists in slot "
                     f"(track={track_index}, slot={clip_index})")

        resp = await call_tool(server, 'add_notes_to_clip', {
            'track_index': track_index, 'clip_index': clip_index,
            'notes': [
                {'pitch': 60, 'start_time': 0.0, 'duration': 1.0, 'velocity': 100},
                {'pitch': 64, 'start_time': 1.0, 'duration': 1.0, 'velocity': 100},
            ]}, timeout)
        ok, text = response_ok(resp)
        if ok:
            notes.append(f"add_notes_to_clip -> {text[:120]}")
        else:
            notes.append(f"WARNING add_notes_to_clip failed ({text[:150]}); "
                         "note-dependent tools may report missing content")
        return True, notes, track_index, clip_index
    except asyncio.TimeoutError:
        notes.append(f"setup timed out after {timeout}s")
    except Exception as e:
        notes.append(f"setup raised {type(e).__name__}: {e}")
    return False, notes, track_index, clip_index


async def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    only = parse_substr_list(args.only)
    exclude = parse_substr_list(args.exclude)

    try:
        server, tools = load_tools()
    except Exception as e:
        print(f"FATAL: could not load the tool registry: {type(e).__name__}: {e}", file=sys.stderr)
        return 2

    names = [t['name'] for t in tools]
    by_name = {t['name']: t for t in tools}
    candidates, skipped, filtered = build_selection(
        names, only=only, exclude=exclude, allow_write=args.write, quick=args.quick)

    skipped_cats = Counter(s['category'] for s in skipped)
    if args.dry_run:
        print(f"registered: {len(names)}")
        print(f"filtered out by --only/--exclude: {len(filtered)}")
        print(f"skipped: {dict(sorted(skipped_cats.items()))}")
        print(f"would sweep: {len(candidates)} tools")
        for name in candidates:
            print(f"  {name}")
        return 0

    if not candidates:
        print("Nothing to sweep: every tool was filtered out or skipped.", file=sys.stderr)
        return 0

    meta: Dict[str, Any] = {
        'total': len(names),
        'quick': args.quick,
        'write': args.write,
        'timeout': args.timeout,
        'only': list(only),
        'exclude': list(exclude),
        'skipped': skipped,
        'filtered_out': filtered,
        'setup': [],
        'started': datetime.now().isoformat(timespec='seconds'),
        'finished': None,
        'interrupted': False,
        'fatal': None,
        'elapsed': None,
    }
    writer = ReportWriter(args.report, meta, report_every=args.report_every)
    started = time.time()

    print(f"Testing {len(candidates)} of {len(names)} tools against Ableton Live...")
    print(f"quick={args.quick} write={args.write} timeout={args.timeout}s "
          f"report={args.report}")
    if skipped_cats:
        print(f"skipped: {dict(sorted(skipped_cats.items()))}")

    # --- Setup: a verified test clip, or abort before the loop ---------------
    clip_target: Optional[Tuple[int, int]] = None
    if args.write:
        ok, notes, clip_track, clip_slot = await setup_test_clip(server, args.timeout)
        meta['setup'] = notes
        for note in notes:
            print(f"  setup: {note}")
        if not ok:
            msg = ("could not create/verify the test clip — thousands of clip tools "
                   "would report 'No clip in slot'. Fix the Live set, or pass "
                   "--allow-empty-setup to sweep the rest anyway.")
            if not args.allow_empty_setup:
                meta['fatal'] = msg
                meta['finished'] = datetime.now().isoformat(timespec='seconds')
                meta['elapsed'] = time.time() - started
                writer.close()
                print(f"\nSETUP FAILED: {msg}", file=sys.stderr)
                print(f"Report written to {args.report}", file=sys.stderr)
                return 2
            meta['setup'].append(f"WARNING: {msg}")
            print(f"  WARNING: continuing despite setup failure (--allow-empty-setup)")
        else:
            clip_target = (clip_track, clip_slot)
            meta['setup'].append(f"clip tools target track {clip_track}, slot {clip_slot}")
            print(f"  setup: {meta['setup'][-1]}")
    else:
        meta['setup'] = [
            'read-only mode: no clip created; clip/note tools will land in the '
            'precondition bucket (pass --write for a full pass)']
        print(f"  setup: {meta['setup'][0]}")

    # --- Sweep ---------------------------------------------------------------
    repeat_seen: Counter = Counter()
    interrupted = False
    try:
        for i, name in enumerate(candidates, 1):
            tool_args = build_args(name, by_name[name], args.write)
            if tool_args is None:  # defensive: selection said callable
                continue
            if clip_target is not None:
                tool_args = retarget_clip_args(name, tool_args, *clip_target)
                if tool_args is None:  # pragma: no cover - defensive
                    continue
            start = time.perf_counter()
            result: Dict[str, Any] = {'seq': i, 'tool': name, 'args': tool_args}
            try:
                resp = await call_tool(server, name, tool_args, args.timeout)
            except asyncio.TimeoutError:
                status, message = TIMEOUT, f'no response in {args.timeout}s'
                result.update(status=status, message=message, text='', timeout=args.timeout)
            except Exception as e:
                status, message = EXCEPTION, f"{type(e).__name__}: {e}"
                result.update(status=status, message=message, text='')
            else:
                text = response_text(resp)
                status, message = classify_result(text, resp.get('error'))
                result.update(status=status, message=message, text=text[:400])

            result['elapsed'] = round(time.perf_counter() - start, 3)
            writer.record(result)

            if status != OK:
                repeat_seen[(status, message[:80])] += 1
                if repeat_seen[(status, message[:80])] <= 3:
                    print(f"  [{status}] {name} -> {message[:140]}")
                elif repeat_seen[(status, message[:80])] == 4:
                    print(f"  [{status}] ... repeated: {message[:100]} (collapsing)")

            if i % 25 == 0 or i == len(candidates):
                done = time.time() - started
                per = done / i
                eta = per * (len(candidates) - i)
                counts = summarize(writer.results)
                print(f"  ... {i}/{len(candidates)} done "
                      f"(ok={counts[OK]} err={counts[ERROR]} exc={counts[EXCEPTION]} "
                      f"timeout={counts[TIMEOUT]} precond={counts[PRECONDITION]}) "
                      f"{per:.2f}s/tool, eta {eta / 60:.1f}min")
    except KeyboardInterrupt:
        interrupted = True
        meta['interrupted'] = True
        print("\nInterrupted — writing partial report...")

    meta['finished'] = datetime.now().isoformat(timespec='seconds')
    meta['elapsed'] = time.time() - started
    writer.close()

    counts = summarize(writer.results)
    code = exit_code(counts, fatal=bool(meta['fatal']), interrupted=interrupted)
    print()
    print(format_report(writer.results, meta))
    print(f"\nReport written to {args.report}")
    print(f"Machine-readable log: {writer.jsonl_path}")
    failures = sum(counts[s] for s in FAILURE_STATUSES)
    print(f"FAILURES: {failures} (exceptions={counts[EXCEPTION]}, "
          f"timeouts={counts[TIMEOUT]}, handled errors={counts[ERROR]})  "
          f"exit={code}")
    return code


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog='test_tools.py',
        description='Sweep every registered AbleBridgePlus tool against a live Ableton.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Report sections: EXCEPTIONS/TIMEOUTS/HANDLED ERRORS are the bugs; "
            "BAD TEST ARGS, PRECONDITION-GATED\nand KNOWN UNSUPPORTED are kept "
            "separate so they do not bury real breakage.\n\n"
            "Output is incremental: <report>.jsonl gets one flushed line per tool, "
            "and the text report is\nrewritten every --report-every tools, so a "
            "killed run still leaves results.\n\n"
            "Examples:\n"
            "  python scripts/test_tools.py --quick\n"
            "  python scripts/test_tools.py --write --only clip,note --timeout 3\n"
            "  python scripts/test_tools.py --exclude m4l --dry-run"))
    p.add_argument('--quick', action='store_true',
                   help='skip slow tools (browser scans, big reads)')
    p.add_argument('--write', action='store_true',
                   help='allow safe writes and create the test clip')
    p.add_argument('--only', metavar='SUBSTR[,SUBSTR]', default=None,
                   help='sweep only tools whose name contains one of these substrings')
    p.add_argument('--exclude', metavar='SUBSTR[,SUBSTR]', default=None,
                   help='skip tools whose name contains one of these substrings')
    p.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT, metavar='SECONDS',
                   help=f'per-tool timeout (default: {DEFAULT_TIMEOUT:g}s)')
    p.add_argument('--report', default=DEFAULT_REPORT, metavar='PATH',
                   help=f'report path (default: {DEFAULT_REPORT})')
    p.add_argument('--report-every', type=int, default=1, metavar='N',
                   help='rewrite the text report every N tools (default: 1)')
    p.add_argument('--dry-run', action='store_true',
                   help='print the selection and exit without calling Ableton')
    p.add_argument('--allow-empty-setup', action='store_true',
                   help='sweep even if the test clip could not be created')
    return p.parse_args(list(argv) if argv is not None else None)


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
