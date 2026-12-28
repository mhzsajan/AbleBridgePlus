"""Generate docs/FEATURES.md from the live MCP server tool registry.

Run: .venv/Scripts/python scripts/gen_features.py
Reads tools via ToolRegistry (no Ableton needed — registration is static),
groups them by category, and writes the complete reference document.

Categorisation is two-layered:

1. ``GROUPS`` — the curated, ordered section for every tool we ship. This is
   what controls section order and the order of names inside a section.
2. ``MODULE_GROUPS`` — a default section per tool module, used for tools that
   are not listed in ``GROUPS`` yet. A new tool dropped into ``browser.py``
   therefore lands in "Browser, Search & Plugins" without edits here.

If a tool ends up with neither, the script exits non-zero instead of silently
piling it into an "Everything Else" section — that is how the category mapping
rotted last time.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

GROUPS = {
    "Session, Transport & Global": [
        "get_session_info", "get_song_info", "get_song_transport", "get_song_length",
        "get_song_data", "set_song_data", "get_song_settings", "set_song_settings",
        "get_song_scale", "set_song_scale", "get_all_scales", "detect_scale", "detect_chord",
        "set_tempo", "nudge_tempo", "tap_tempo", "start_playback", "stop_playback",
        "continue_playing", "set_song_time", "set_playback_position", "navigate_playback",
        "set_song_loop", "get_loop_info", "set_metronome", "set_session_record",
        "trigger_session_record", "get_recording_status", "set_arrangement_overdub",
        "start_arrangement_recording", "stop_arrangement_recording", "set_punch_recording",
        "undo", "redo", "end_undo_step", "re_enable_automation", "get_ableton_version",
        "get_server_capabilities", "get_full_session_state", "get_song_file_path",
        "get_song_timings", "get_beat_time", "get_property_changes", "get_count_in_duration",
        "set_draw_mode", "set_follow_song", "zoom_scroll_view", "set_view", "get_view_state",
        "get_selection_state", "get_link_status", "set_link_enabled", "get_current_song",
    ],
    "Tracks": [
        "create_midi_track", "create_audio_track", "create_return_track",
        "create_instrument_track", "create_drum_track", "delete_track", "duplicate_track",
        "group_tracks", "get_track_info", "get_all_tracks_info", "find_track", "get_return_tracks",
        "get_return_tracks_info", "get_return_track_info", "get_master_track_info",
        "set_track_name", "set_track_color", "set_track_arm", "arm_track", "disarm_track",
        "set_implicit_arm", "set_track_monitoring", "set_track_routing", "get_track_routing",
        "delete_return_track", "freeze_track", "unfreeze_track", "smart_freeze", "set_track_fold",
        "set_track_collapse", "select_track", "set_track_delay", "get_track_delay",
        "get_track_data", "set_track_data", "set_track_send", "setup_send_return",
        "set_sidechain_routing", "get_routing_presets_list", "load_routing_preset",
        "save_routing_preset", "get_track_meters", "get_track_spectrum", "get_peak_levels",
        "get_audio_levels", "get_take_lanes", "create_take_lane", "get_take_lanes_m4l",
        "get_split_stereo", "set_split_stereo", "set_split_stereo_pan", "set_panning_mode",
        "set_cue_volume", "get_track_devices", "set_track_volume",
    ],
    "Clips — Session & MIDI": [
        "create_clip", "create_clip_with_notes", "add_notes_to_clip", "add_notes_extended",
        "get_clip_notes", "get_clip_notes_with_ids", "get_notes_extended", "modify_clip_notes",
        "remove_clip_notes_by_id", "remove_notes_range", "clear_clip_notes", "select_all_notes",
        "copy_notes_between_clips", "duplicate_clip_loop",
        "deselect_all_notes", "get_selected_notes", "transpose_clip_notes", "humanize_notes",
        "randomize_clip_notes", "transform_notes", "quantize_clip_notes", "quantize_to_scale",
        "harmonize_melody", "suggest_harmonies", "analyze_note_content", "get_clip_info",
        "get_clip_properties", "get_clip_slot_properties", "set_clip_properties",
        "set_clip_slot_properties", "set_clip_name", "set_clip_color",
        "get_highlighted_clip_slot", "set_detail_clip", "duplicate_clip",
        "duplicate_clip_slot", "delete_clip", "crop_clip", "reverse_clip", "set_clip_pitch",
    ],
    "Clips — Warp, Loop & Playback": [
        "set_clip_warp", "set_warp_mode", "add_warp_marker", "move_warp_marker",
        "remove_warp_marker", "get_warp_markers", "set_clip_loop_points", "set_clip_looping",
        "set_clip_start_end", "set_clip_start_time", "set_clip_grid", "clip_to_grid",
        "grid_to_clip", "clip_beat_to_sample_time", "clip_sample_to_beat_time", "clip_scrub",
        "clip_scrub_native", "clip_stop_scrub", "fire_clip", "stop_clip", "stop_track_clips",
        "stop_all_clips", "move_clip_playing_pos", "jump_in_running_session_clip",
        "set_clip_launch_mode", "set_clip_launch_quantization", "set_clip_legato",
        "set_fire_button_state", "get_clip_follow_actions", "set_clip_follow_actions",
        "batch_set_follow_actions", "apply_groove", "set_groove_settings",
        "set_groove_properties", "get_groove_pool",
    ],
    "Arrangement View": [
        "get_arrangement_overview", "get_arrangement_clips", "get_arrangement_clip_info",
        "create_arrangement_midi_clip", "create_arrangement_audio_clip",
        "create_arrangement_midi_clip_m4l", "create_arrangement_audio_clip_m4l",
        "delete_arrangement_clip", "move_arrangement_clip", "duplicate_clip_to_arrangement",
        "duplicate_clip_region", "set_arrangement_clip_properties", "duplicate_time",
        "delete_time", "insert_silence", "analyze_arrangement_sections",
        "analyze_arrangement_density", "compare_arrangement_sections",
        "get_arrangement_suggestions", "get_cue_points", "jump_to_cue", "jump_to_cue_point",
        "set_or_delete_cue", "create_named_locator", "jump_to_locator", "jump_to_next_locator",
        "jump_to_prev_locator", "list_arrangement_locators", "rename_locator",
        "get_current_show_section",
    ],
    "Automation": [
        "create_clip_automation", "get_clip_automation", "get_clip_automation_hires",
        "get_clip_automation_value", "clear_clip_automation", "clear_clip_envelope",
        "clear_all_clip_envelopes", "list_clip_automated_parameters",
        "create_track_automation", "clear_track_automation", "create_automation_curve",
        "create_step_automation", "get_automation_states",
        "set_arrangement_mixer_automation", "get_arrangement_mixer_automation",
        "clear_arrangement_mixer_automation", "clear_arrangement_clip_envelopes",
    ],
    "Devices & Parameters": [
        "get_device_presets", "load_device_preset", "get_device_hidden_parameters",
        "set_device_hidden_parameter", "discover_device_params", "set_parameter_clean",
        "create_parameter_map", "get_parameter_map", "list_parameter_maps",
        "delete_parameter_map", "create_macro_controller", "set_macro_value", "list_macros",
        "delete_macro", "set_drum_chain_note",
    ],
    "Max for Live Bridge (optional)": [
        "m4l_status", "discover_chains_m4l", "chain_insert_device_m4l",
        "rack_insert_chain_m4l", "get_chain_device_params_m4l", "set_chain_device_param_m4l",
        "rack_store_variation", "rack_recall_variation", "batch_set_hidden_parameters",
        "analyze_cross_track_audio",
    ],
    "Mixer": [
        "set_mixer", "batch_set_mixer", "get_chain_mixing", "set_chain_mixing",
        "set_crossfader", "get_crossfader", "set_crossfade_assign",
        "analyze_session", "get_playing_clips",
    ],
    "Output Routing": [
        "get_current_output_routing", "save_output_preset", "apply_output_preset",
        "verify_output_routing_profile", "list_output_presets", "delete_output_preset",
    ],
    "Browser, Search & Plugins": [
        "get_browser_tree", "get_browser_items_at_path", "search_browser", "load_sample",
        "preview_browser_item", "refresh_browser_cache", "get_browser_cache_status",
        "get_user_folders", "get_user_library", "scan_plugins", "search_plugins",
        "get_plugin_list", "get_plugin_presets", "load_plugin_preset", "configure_plugin",
        "set_plugin_parameter_cc", "load_instrument_or_effect",
    ],
    "Creative & Generative": [
        "generate_midi", "generate_bass_line", "generate_chord_progression",
        "generate_drum_pattern", "generate_arpeggio", "generate_euclidean_rhythm",
        "generate_preset", "create_polyrhythm", "euclidean_rhythm",
        "scale_constrained_generate", "duplicate_with_variation", "get_genre_suggestions",
        "get_sound_design_help", "get_context_help", "get_ai_suggestions", "auto_gain_stage",
        "analyze_mix_quality", "analyze_mix_balance", "analyze_dynamics", "stutter_effect",
        "get_mix_history", "record_mix_change", "create_mix_preset", "load_mix_preset",
    ],
    "AI Music Toolkit": [
        "generate_clip_from_prompt", "build_chord_progression",
        "build_bassline_for_progression", "generate_advanced_drum_pattern",
        "build_song_skeleton",
    ],
    "Audio Intelligence": [
        "analyze_audio_key_bpm", "audio_clip_to_midi", "find_mix_clashes", "hum_to_clip",
        "analyze_track_audio", "analyze_track_spectrum",
        "analyze_clip_timbre", "analyze_sample_timbre", "compare_timbre",
        "measure_clip_loudness", "audit_mix_loudness",
    ],
    "Producer Pipeline": [
        "produce_idea_from_prompt", "match_reference_track",
        "analyze_reference_mix", "match_reference_mix",
    ],
    "Project Context & Checkpoints": [
        "get_project_context", "get_clip_context", "create_checkpoint", "checkpoint_diff",
        "list_checkpoints", "restore_checkpoint", "delete_checkpoint",
        "rollback", "safe_experiment",
    ],
    "Studio Memory": [
        "remember_preference", "recall_preferences", "forget_preference",
        "get_change_journal", "clear_change_journal",
    ],
    "Doctor & Performance Monitoring": [
        "doctor", "show_preflight", "session_integrity_report", "watch_session",
        "get_cpu_usage", "get_cpu_history", "get_memory_usage", "get_latency_info",
        "get_session_stats", "optimize_performance", "set_performance_alerts",
        "record_cpu_usage", "get_performance_history", "start_performance_timer",
        "stop_performance_timer", "get_performance_timings",
    ],
    "Snapshots": [
        "snapshot_device_state", "snapshot_all_devices", "restore_device_snapshot",
        "restore_group_snapshot", "list_snapshots", "delete_snapshot",
        "delete_all_snapshots", "compare_snapshots", "morph_between_snapshots",
        "get_snapshot_details", "get_session_snapshot", "device_ab_compare",
    ],
    "Scenes": [
        "create_scene", "delete_scene", "duplicate_scene", "select_scene", "fire_scene",
        "fire_scene_as_selected", "set_scene_name", "set_scene_color", "set_scene_tempo",
        "get_scene_follow_actions", "set_scene_follow_actions", "create_scene_macro",
        "fire_scene_macro", "delete_scene_macro", "list_scene_macros", "create_scene_preset",
        "load_scene_preset", "capture_midi", "capture_and_insert_scene",
    ],
    "Live Show Control & Backups": [
        "emergency_stop", "panic_mute", "panic_unmute", "get_emergency_status",
        "backup_session", "restore_session", "list_backups", "delete_backup",
        "get_backup_status", "save_backup_preset", "load_backup_preset",
        "activate_backup_preset", "activate_backup_scene",
    ],
    "Setlist & Show Clock": [
        "start_show_clock", "stop_show_clock", "get_show_time", "get_show_status",
        "set_show_tempo", "start_song_timer", "stop_song_timer", "get_smpte_time",
        "start_session_tracking", "get_setlist", "add_song_to_setlist",
        "remove_song_from_setlist", "load_setlist", "set_next_song", "set_setlist_mode",
    ],
    "Show Autopilot": [
        "start_show_autopilot", "stop_show_autopilot", "autopilot_status",
    ],
    "Live Show Bridge & OSC": [
        "send_transport_state", "send_osc_macro", "set_external_param",
        "set_wing_delay_time_from_tempo", "show_level_watch",
        "start_ableset_listener", "subscribe_ableset", "unsubscribe_ableset",
        "get_ableset_state", "register_locator_macro", "fire_locator_macro",
        "probe_lom_capability", "probe_midi_cc_envelope_surface",
    ],
    "Video & Lighting": [
        "configure_spout", "get_spout_status", "set_video_routing", "get_video_status",
        "get_video_tracks", "set_video_track_config", "save_video_preset",
        "load_video_preset", "get_video_presets_list", "load_transition_preset",
        "save_transition_preset", "set_dmx_channel", "get_dmx_status",
        "save_lighting_scene", "load_lighting_scene", "get_lighting_presets",
        "set_video_layer", "video_failover", "program_song_video_automation",
    ],
    "Presets & Templates": [
        "save_reverb_preset", "load_reverb_preset", "save_delay_preset",
        "load_delay_preset", "save_compressor_preset", "load_compressor_preset",
        "save_eq_preset", "load_eq_preset", "save_chord_preset", "load_chord_preset",
        "save_arpeggiator_preset", "load_arpeggiator_preset", "list_audio_presets",
        "list_midi_presets", "list_instrument_rack_presets", "apply_effect_chain",
        "load_effect_chain", "save_effect_chain", "list_effect_chain_templates",
        "save_session_template", "load_session_template", "save_track_template",
        "load_track_template", "save_device_template", "list_templates", "delete_template",
        "save_live_preset", "load_live_preset", "list_live_presets", "delete_live_preset",
        "load_drum_kit",
    ],
    "MIDI Controllers & Mapping": [
        "get_midi_controllers", "create_midi_mapping", "delete_midi_mapping",
        "get_midi_mappings", "save_midi_mapping", "load_midi_mapping", "list_cc_maps",
        "get_cc_map", "assign_cc_channel", "send_raw_cc", "observe_property",
        "stop_observing",
    ],
}

DESCRIBE = {
    "Session, Transport & Global": "Everything about the set itself: tempo, transport, loop, scale, metronome, recording, undo, Link.",
    "Tracks": "Create, organize, route, freeze and inspect tracks — including sidechain and sends setup.",
    "Clips — Session & MIDI": "Read and write MIDI notes, quantize/humanize/transpose, manage clip properties.",
    "Clips — Warp, Loop & Playback": "Warp markers, loop braces, scrubbing, launch modes, follow actions, grooves.",
    "Arrangement View": "Edit the timeline: move/crop/duplicate clips, insert/delete time, locators (cue points), arrangement analysis.",
    "Automation": "Clip, track and arrangement automation: read, write, curves, step-style automation, mixer envelopes.",
    "Devices & Parameters": "Device presets, hidden parameters, macros, parameter maps.",
    "Max for Live Bridge (optional)": "Deep LOM access via the bundled M4L device: rack internals, hidden params, chunked discovery.",
    "Mixer": "Volume/pan/sends in one call (batch), crossfader.",
    "Output Routing": "Snapshot, apply and inspect whole-set audio output routing — dry-run by default, so a wrong preset can't leave the desk silent.",
    "Browser, Search & Plugins": "Instant search over Live's browser (cached), load samples/devices/instruments, plugin scanning.",
    "Creative & Generative": "Generative MIDI content, mix analysis, AI suggestions, sound-design help.",
    "AI Music Toolkit": "One-call music generation: prompt-to-clip, progressions, basslines, pro drum patterns, song skeletons.",
    "Audio Intelligence": "The AI listens: key/BPM from audio, audio-to-MIDI, clash finder, hum-to-clip, LUFS loudness and timbre fingerprints.",
    "Producer Pipeline": "One-prompt-to-demo, reference-track and reference-mix matching.",
    "Project Context & Checkpoints": "Whole-session and per-clip context in one call; named checkpoints, diff, rollback and safe experiments.",
    "Studio Memory": "Persistent taste (preferences) and an automatic journal of every change the AI makes.",
    "Doctor & Performance Monitoring": "Self-diagnosis in plain language, pre-show preflight audit plus CPU/memory/latency analytics.",
    "Snapshots": "Device and session snapshots, A/B compare, morphing.",
    "Scenes": "Scene management, firing, follow actions, macros, capture-and-insert.",
    "Live Show Control & Backups": "Emergency stop, panic mute, session backups and backup presets.",
    "Setlist & Show Clock": "Gig utilities: show timer, SMPTE time, setlists, next-song.",
    "Show Autopilot": "Hands-free timed scene sequencing for live performance.",
    "Live Show Bridge & OSC": "Push show state and arbitrary OSC to TouchDesigner, WING and visuals; AbleSet feed, locator macros, LOM probes.",
    "Video & Lighting": "Spout video routing, Videosync2 layers/failover, video presets/transitions, DMX lighting scenes.",
    "Presets & Templates": "Save/load reverb, delay, compressor, EQ, chord, arpeggiator presets; session/track/device templates.",
    "MIDI Controllers & Mapping": "Controller mappings, 100+ plugin CC maps, raw CC, property observation.",
}

# Default section per tool module (``MCP_Server.tools.<name>``). Tools missing
# from GROUPS fall back to this, so adding a tool to an established module does
# not require touching the curated lists above. Modules are deliberately left
# out when they are a grab-bag (clips, workflows, quick_presets, audio_analysis)
# — a new tool there should get an explicit decision rather than a wrong guess.
MODULE_GROUPS = {
    "ableset_subscribe": "Live Show Bridge & OSC",
    "advanced_routing": "Tracks",
    "ai_enhancement": "Creative & Generative",
    "ai_integration": "Creative & Generative",
    "arrangement": "Arrangement View",
    "audio_intelligence": "Audio Intelligence",
    "audio_presets": "Presets & Templates",
    "automation": "Automation",
    "backup_presets": "Live Show Control & Backups",
    "browser": "Browser, Search & Plugins",
    "creative": "Creative & Generative",
    "doctor": "Doctor & Performance Monitoring",
    "emergency_control": "Live Show Control & Backups",
    "grid": "Clips — Session & MIDI",
    "live_show_bridge": "Live Show Bridge & OSC",
    "loudness_analysis": "Audio Intelligence",
    "m4l_tools": "Max for Live Bridge (optional)",
    "midi_cc": "MIDI Controllers & Mapping",
    "midi_mapping": "MIDI Controllers & Mapping",
    "mixer": "Mixer",
    "mix_matching": "Producer Pipeline",
    "music_gen": "AI Music Toolkit",
    "output_routing": "Output Routing",
    "performance": "Doctor & Performance Monitoring",
    "performance_analytics": "Doctor & Performance Monitoring",
    "plugin_management": "Browser, Search & Plugins",
    "preflight": "Doctor & Performance Monitoring",
    "producer": "Producer Pipeline",
    "project_context": "Project Context & Checkpoints",
    "scene_macros": "Scenes",
    "scenes": "Scenes",
    "session": "Session, Transport & Global",
    "session_backup": "Live Show Control & Backups",
    "setlist_management": "Setlist & Show Clock",
    "show_autopilot": "Show Autopilot",
    "show_clock": "Setlist & Show Clock",
    "snapshots": "Snapshots",
    "spectral_analysis": "Audio Intelligence",
    "studio_memory": "Studio Memory",
    "template_system": "Presets & Templates",
    "tracks": "Tracks",
    "undo_safety": "Project Context & Checkpoints",
    "video_lighting": "Video & Lighting",
    "video_routing": "Video & Lighting",
    "vsync_automation": "Video & Lighting",
}


def _build_index(groups):
    """Flatten GROUPS into name -> section, rejecting duplicate assignments."""
    index = {}
    for gname, items in groups.items():
        for item in items:
            if item in index:
                raise ValueError(
                    f"tool {item!r} is listed in both {index[item]!r} and {gname!r}")
            index[item] = gname
    return index


NAME_TO_GROUP = _build_index(GROUPS)


def classify(name, module=None):
    """Return the section for a tool, or None if nothing claims it.

    The curated GROUPS list wins, then the tool's module default. Pure
    function (no server access) so tests can probe it directly.
    """
    group = NAME_TO_GROUP.get(name)
    if group:
        return group
    if module:
        group = MODULE_GROUPS.get(module.rsplit(".", 1)[-1])
        if group:
            return group
    return None


def categorize(tools):
    """Split ``tools`` (``[{"name": ..., "module": ...}]``) into sections.

    Returns ``(sections, uncategorized, stale)`` where ``sections`` maps section
    name -> ordered tool names (only non-empty sections), ``uncategorized`` is
    the sorted list of tools no rule claimed, and ``stale`` is the sorted list
    of GROUPS entries that no longer exist in the registry.
    """
    names = {t["name"] for t in tools}
    sections = {gname: [] for gname in GROUPS}
    uncategorized = []
    for tool in tools:
        name = tool["name"]
        group = classify(name, tool.get("module"))
        if group is None:
            uncategorized.append(name)
        else:
            sections[group].append(name)

    # Curated order inside each section; module-fallback tools sort after them.
    for gname, items in sections.items():
        order = {n: i for i, n in enumerate(GROUPS[gname])}
        items.sort(key=lambda n: (order.get(n, len(order)), n))
    sections = {g: items for g, items in sections.items() if items}
    stale = sorted(set(NAME_TO_GROUP) - names)
    return sections, sorted(uncategorized), stale


def _anchor(gname):
    return gname.lower().replace(",", "").replace("&", "and") \
                .replace("(", "").replace(")", "").replace(" ", "-")


def _current_version():
    """Read the release version from MCP_Server/version.py without importing it."""
    path = os.path.join(ROOT, "MCP_Server", "version.py")
    try:
        with open(path, encoding="utf-8") as f:
            match = re.search(r'^__version__\s*=\s*"([^"]+)"', f.read(), re.M)
        if match:
            return match.group(1)
    except OSError:
        pass
    return "unknown"


def render(sections, total):
    """Build the FEATURES.md body for already-categorised sections."""
    lines = []
    lines.append("# AbleBridgePlus — Complete Feature & Tool Reference\n")
    lines.append(
        f"**{total} tools** available to your AI client, grouped by what they do. "
        "Everything below is callable through chat — e.g. *\"run the doctor\"* or "
        "*\"build a song skeleton in F# minor\"*.\n")
    lines.append(
        f"> Generated from the server's live `tools/list` output "
        f"(v{_current_version()}). Names are the exact tool identifiers your AI "
        f"sees. Regenerate with `python scripts/gen_features.py`.\n")

    lines.append("## Contents\n")
    for gname, items in sections.items():
        lines.append(f"- [{gname}](#{_anchor(gname)}) — {len(items)}")
    lines.append("")
    lines.append("---\n")

    for gname, items in sections.items():
        lines.append(f"## {gname} ({len(items)})\n")
        desc = DESCRIBE.get(gname)
        if desc:
            lines.append(f"*{desc}*\n")
        lines.append(" | ".join(f"`{t}`" for t in items))
        lines.append("")

    lines.append("---\n")
    lines.append("**See also:** [README](../README.md) · [Installation](INSTALLATION.md) · "
                 "[OpenCode setup](OPENCODE.md) · [Claude Desktop setup](CLAUDE_DESKTOP.md) · "
                 "[Architecture](ARCHITECTURE.md)\n")
    return "\n".join(lines)


def main():
    from MCP_Server.server import MCPServer

    srv = MCPServer()
    registry = srv.tool_registry
    tools = []
    for tool in registry.get_all_tools():
        func = registry.get_tool(tool["name"])
        tools.append({
            "name": tool["name"],
            "module": getattr(func, "__module__", "") or "",
        })
    total = len(tools)

    sections, uncategorized, stale = categorize(tools)

    if uncategorized:
        print(f"ERROR: {len(uncategorized)} tool(s) have no category — "
              "docs/FEATURES.md was NOT written:", file=sys.stderr)
        for name in uncategorized:
            print(f"  - {name}", file=sys.stderr)
        print("Add each to GROUPS in scripts/gen_features.py, or map its module "
              "in MODULE_GROUPS.", file=sys.stderr)
        return 1

    covered = sum(len(items) for items in sections.values())
    if covered != total:
        print(f"ERROR: sections cover {covered} tools but the registry has {total} "
              "— a tool is listed twice or dropped.", file=sys.stderr)
        return 1

    out = os.path.join(ROOT, "docs", "FEATURES.md")
    with open(out, "w", encoding="utf-8", newline="") as f:
        f.write(render(sections, total))
    print(f"docs/FEATURES.md written: {total} tools covered, 0 uncategorized, "
          f"{len(sections)} sections")
    if stale:
        print(f"warning: {len(stale)} mapped tool(s) are not in the registry: "
              f"{', '.join(stale)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
