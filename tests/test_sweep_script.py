"""Offline tests for the sweep harness (scripts/test_tools.py).

The sweep itself needs a live Ableton, so these tests only exercise the pure
logic that decides *what* gets called and *how the report reads*: argument
building, --only/--exclude filtering, skip classification, response bucketing
and incremental report writing.

The properties pinned here are the ones the live sweep got wrong: a killed run
must leave a report on disk, one missing precondition must not look like three
hundred bugs, and the default timeout must not be 25 s.
"""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import test_tools as st  # noqa: E402


# --------------------------------------------------------------- arg parsing ---

def test_parse_substr_list_strips_and_lowercases():
    assert st.parse_substr_list(" Automation , clip ,, ") == ("automation", "clip")
    assert st.parse_substr_list("") == ()
    assert st.parse_substr_list(None) == ()


def test_parse_args_defaults_are_fast_and_safe():
    args = st.parse_args([])
    assert args.timeout == st.DEFAULT_TIMEOUT
    assert args.timeout <= 5.0, "25 s per failure is what made sweeps take 90 min"
    assert args.write is False
    assert args.quick is False
    assert args.only is None and args.exclude is None
    assert args.report == st.DEFAULT_REPORT


def test_parse_args_accepts_new_flags():
    args = st.parse_args(["--only", "a,b", "--exclude", "c", "--timeout", "1.5",
                          "--report", "/tmp/r.txt", "--report-every", "4",
                          "--dry-run", "--allow-empty-setup", "--write", "--quick"])
    assert (args.only, args.exclude) == ("a,b", "c")
    assert args.timeout == 1.5
    assert args.report == "/tmp/r.txt"
    assert args.report_every == 4
    assert args.dry_run and args.allow_empty_setup and args.write and args.quick


def test_help_exits_zero_and_mentions_new_flags(capsys):
    with pytest.raises(SystemExit) as exc:
        st.parse_args(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for flag in ("--only", "--exclude", "--timeout", "--dry-run", "--report"):
        assert flag in out


# ---------------------------------------------------------------- filtering ---

NAMES = ["get_clip_info", "create_clip", "get_track_volume", "set_tempo", "analyze_mix_quality"]


def test_select_tools_only_is_an_or_of_substrings():
    assert st.select_tools(NAMES, only=["clip"]) == ["get_clip_info", "create_clip"]
    assert st.select_tools(NAMES, only=["clip", "track"]) == [
        "get_clip_info", "create_clip", "get_track_volume"]


def test_select_tools_exclude_and_order():
    assert st.select_tools(NAMES, exclude=["clip"]) == [
        "get_track_volume", "set_tempo", "analyze_mix_quality"]
    # registry order is preserved, never sorted
    assert st.select_tools(NAMES) == NAMES


def test_select_tools_only_and_exclude_combine():
    assert st.select_tools(NAMES, only=["get_"], exclude=["track"]) == ["get_clip_info"]


def test_select_tools_is_case_insensitive():
    assert st.select_tools(NAMES, only=["CLIP"]) == ["get_clip_info", "create_clip"]


# ---------------------------------------------------------- skip classification ---

def test_m4l_tools_are_skipped_as_unsupported():
    cat, reason = st.classify_skip("get_take_lanes_m4l", allow_write=True)
    assert cat == "unsupported" and "Max for Live" in reason


def test_known_unsupported_api_reports_reason():
    cat, reason = st.classify_skip("get_track_delay", allow_write=True)
    assert cat == "unsupported"
    assert "track_delay" in reason


def test_destructive_and_write_tools_are_never_called_read_only():
    assert st.classify_skip("delete_track", allow_write=True)[0] == "destructive"
    assert st.classify_skip("set_tempo", allow_write=False)[0] == "read-only"
    assert st.classify_skip("set_tempo", allow_write=True) is None


def test_quick_skips_slow_tools_only():
    assert st.classify_skip("refresh_browser_cache", allow_write=True, quick=True)[0] == "quick"
    assert st.classify_skip("refresh_browser_cache", allow_write=True, quick=False) is None


def test_safe_read_tool_is_callable():
    assert st.classify_skip("get_clip_info") is None


def test_build_selection_partitions_names():
    names = ["get_clip_info", "create_clip", "delete_track", "get_take_lanes_m4l",
             "set_tempo", "analyze_mix_quality"]
    candidates, skipped, filtered = st.build_selection(
        names, only=["clip", "track", "tempo", "analyze", "lanes"],
        allow_write=False, quick=False)
    assert candidates == ["get_clip_info", "analyze_mix_quality"]
    assert [s["tool"] for s in skipped] == ["create_clip", "delete_track",
                                            "get_take_lanes_m4l", "set_tempo"]
    assert filtered == []
    assert {s["category"] for s in skipped} == {"destructive", "read-only", "unsupported"}


# ------------------------------------------------------------- argument build ---

def test_build_args_prefers_handcrafted_arguments():
    assert st.build_args("get_clip_info", {}, allow_write=False) == {
        "track_index": 0, "clip_index": 0}


def test_build_args_only_allows_writes_with_write_flag():
    assert st.build_args("set_tempo", {}, allow_write=True) == {"tempo": 120.0}


def test_build_args_refuses_destructive_and_m4l():
    assert st.build_args("delete_track", {}, allow_write=True) is None
    assert st.build_args("get_take_lanes_m4l", {}, allow_write=True) is None


def test_build_args_falls_back_to_tool_schema():
    tool_def = {"inputSchema": {"properties": {
        "track_index": {"type": "integer"},
        "length": {"type": "number"},
        "enabled": {"type": "boolean"},
        "notes": {"type": "array"},
        "options": {"type": "object"},
        "name": {"type": "string"},
    }}}
    args = st.build_args("mystery_tool", tool_def, allow_write=False)
    assert args == {"track_index": 0, "length": 4.0, "enabled": False,
                    "notes": [], "options": {}, "name": ""}


# ------------------------------------------------------- response bucketing ---

def test_ok_response():
    status, _ = st.classify_result('{"tempo": 120}')
    assert status == st.OK


def test_plain_text_tool_is_ok():
    assert st.classify_result("Set track 0 volume to 0.8")[0] == st.OK


def test_json_error_envelope_is_a_handled_error():
    status, message = st.classify_result('{"status": "error", "message": "boom"}')
    assert status == st.ERROR
    assert message == "boom"


def test_success_false_is_a_handled_error():
    assert st.classify_result('{"success": false, "message": "nope"}')[0] == st.ERROR


def test_missing_clip_is_a_precondition_not_a_bug():
    # This is the cascade that buried the real bugs: -32603 + "No clip in slot".
    status, _ = st.classify_result(
        "", {"code": -32603, "message": "No clip in slot (track=0, clip=0)"})
    assert status == st.PRECONDITION


def test_precondition_wins_over_handled_error_too():
    status, _ = st.classify_result(
        '{"status": "error", "message": "No devices on track 0"}')
    assert status == st.PRECONDITION


def test_bad_arguments_are_not_server_bugs():
    status, message = st.classify_result(
        "", {"code": -32602, "message": "Unknown argument(s) for set_tempo: bpm"})
    assert status == st.BAD_ARGS
    assert "Unknown argument" in message


def test_real_exception_stays_an_exception():
    status, message = st.classify_result("", {"code": -32603, "message": "KeyError: 'clip'"})
    assert status == st.EXCEPTION
    assert message == "KeyError: 'clip'"


def test_self_reported_unsupported_is_its_own_bucket():
    status, message = st.classify_result(json.dumps({
        "status": "unsupported",
        "reason": "Live 12.4.2 API has no MixerDevice.track_delay"}))
    assert status == st.UNSUPPORTED
    assert "track_delay" in message


def test_response_ok_flags_setup_failures():
    assert st.response_ok({"content": [{"text": '{"status": "ok"}'}]})[0] is True
    ok, message = st.response_ok({"error": {"code": -32603, "message": "no MIDI track"}})
    assert ok is False and "no MIDI track" in message
    assert st.response_ok({"content": [{"text": '{"status": "error", "message": "x"}'}]})[0] is False
    assert st.response_ok({"content": [{"text": "Error: clip slot is empty"}]})[0] is False


# ------------------------------------------------------------- exit codes ---

def test_exit_code_semantics():
    clean = st.summarize([{"status": st.OK}, {"status": st.PRECONDITION},
                          {"status": st.UNSUPPORTED}, {"status": st.BAD_ARGS}])
    assert st.exit_code(clean) == 0
    for bad in (st.ERROR, st.EXCEPTION, st.TIMEOUT):
        assert st.exit_code(st.summarize([{"status": bad}])) == 1
    assert st.exit_code(clean, interrupted=True) == 130
    assert st.exit_code(clean, fatal=True) == 2


# ---------------------------------------------------------------- reporting ---

def _meta(**over):
    meta = {
        "total": 10, "quick": False, "write": True, "timeout": 5.0,
        "only": [], "exclude": [], "skipped": [], "filtered_out": [],
        "setup": ["verified: clip exists in slot (track=1, slot=0)"],
        "started": "2026-01-01T00:00:00", "finished": "2026-01-01T00:01:00",
        "interrupted": False, "fatal": None, "elapsed": 60.0,
    }
    meta.update(over)
    return meta


def _result(tool, status, **over):
    r = {"tool": tool, "status": status, "args": {"track_index": 0},
         "message": "", "text": "", "elapsed": 0.1}
    r.update(over)
    return r


def test_report_has_analyzer_compatible_sections():
    results = [
        _result("boom_tool", st.EXCEPTION, message="KeyError: 'x'"),
        _result("slow_tool", st.TIMEOUT, timeout=5.0),
        _result("err_tool", st.ERROR, message="nope", text='{"status": "error"}'),
        _result("ok_tool", st.OK, text="fine"),
    ]
    text = st.format_report(results, _meta())

    m = re.search(r"OK: (\d+)  ERROR\(handled\): (\d+)  EXCEPTION: (\d+)  "
                  r"TIMEOUT: (\d+)  SKIPPED\(destructive\): (\d+)", text)
    assert m, "stats line must stay parseable by scripts/analyze_sweep.py"
    assert m.groups() == ("1", "1", "1", "1", "0")
    assert re.search(r"--- EXCEPTIONS \(likely bugs\) ---\n.+\n\n--- TIMEOUTS", text)
    assert re.search(r"--- TIMEOUTS ---\n.+\n\n--- HANDLED ERRORS", text)
    assert re.search(r"--- HANDLED ERRORS \(check if expected\) ---\n.+\n\n--- OK", text)
    assert "boom_tool" in text and "slow_tool" in text


def test_report_collapses_precondition_cascade():
    results = [_result(f"clip_tool_{i}", st.PRECONDITION, message="No clip in slot")
               for i in range(8)]
    results.append(_result("real_bug", st.EXCEPTION, message="IndexError: list index"))
    text = st.format_report(results, _meta())

    # The single root cause is grouped, not repeated eight times in the OK/error flow.
    section = text.split("--- PRECONDITION-GATED", 1)[1].split("--- BAD TEST ARGS", 1)[0]
    assert "[8] No clip in slot" in section
    assert "clip_tool_0" in section and "clip_tool_7" in section
    # and the genuine bug is still front and centre
    assert "real_bug" in text.split("--- TIMEOUTS")[0]


def test_report_lists_known_unsupported_with_reasons():
    skipped = [
        {"tool": "m4l_status", "category": "unsupported",
         "reason": "requires Max for Live bridge (no .amxd in this build)"},
        {"tool": "get_track_delay", "category": "unsupported",
         "reason": "Live 12.4.2 API has no MixerDevice.track_delay"},
        {"tool": "delete_track", "category": "destructive", "reason": "nope"},
    ]
    text = st.format_report([], _meta(skipped=skipped, total=3))
    unsupported = text.split("--- KNOWN UNSUPPORTED", 1)[1].split("--- SKIPPED", 1)[0]
    assert "m4l_status" in unsupported and "track_delay" in unsupported
    assert "delete_track" not in unsupported


def test_report_marks_incomplete_run():
    text = st.format_report([_result("a", st.OK)], _meta(finished=None))
    assert "INCOMPLETE" in text


def test_report_survives_empty_results():
    text = st.format_report([], _meta(total=0))
    assert "=== TOOL TEST REPORT (0 registered tools) ===" in text
    assert "(none)" in text


# ------------------------------------------------------- incremental writing ---

def test_report_writer_writes_jsonl_per_tool_and_txt_on_interval(tmp_path):
    path = str(tmp_path / "report.txt")
    meta = _meta()
    writer = st.ReportWriter(path, meta, report_every=5, echo=lambda *_: None)
    writer.record(_result("t1", st.OK))
    writer.record(_result("t2", st.EXCEPTION, message="boom"))

    # per-tool log is already durable ...
    lines = Path(writer.jsonl_path).read_text().splitlines()
    assert [json.loads(line)["tool"] for line in lines] == ["t1", "t2"]
    # ... while the text report waits for the interval
    assert not Path(path).exists()

    writer.close()
    text = Path(path).read_text()
    assert "t1" in text and "t2" in text
    assert json.loads(lines[1])["status"] == st.EXCEPTION


def test_killed_sweep_still_leaves_a_report(tmp_path):
    """Simulates SIGKILL after 3 tools: no close(), report must already be there."""
    path = str(tmp_path / "report.txt")
    writer = st.ReportWriter(path, _meta(finished=None), report_every=1, echo=lambda *_: None)
    for i in range(3):
        writer.record(_result(f"tool_{i}", st.OK))

    text = Path(path).read_text()  # written before any close()
    assert "tool_0" in text and "tool_2" in text
    assert "INCOMPLETE" in text
    assert len(Path(writer.jsonl_path).read_text().splitlines()) == 3


def test_mcp_import_is_lazy_so_help_is_offline():
    """--help and --dry-run must not import/connect to the MCP server at import time."""
    lines = Path(st.__file__).read_text().splitlines()
    imports = [line for line in lines
               if line.split('#')[0].strip() == "from MCP_Server.server import MCPServer"]
    assert imports, "the server import moved; update this test"
    assert all(line != line.lstrip() for line in imports), "must stay inside load_tools()"


# ---------------------------------------------- main() end-to-end (no Ableton) ---
#
# These drive the real main() with a fake MCP server, so the loop, the setup
# gate, the report writer and the exit codes are exercised without a socket.

import asyncio  # noqa: E402


def _resp(text):
    return {"content": [{"type": "text", "text": text}]}


def _err(code, message):
    return {"error": {"code": code, "message": message}}


class FakeServer:
    def __init__(self, tools, handler):
        self.calls = []
        self.handler = handler
        outer = self

        class Registry:
            def get_all_tools(self):
                return tools

        self.tool_registry = Registry()

    async def handle_request(self, request):
        name = request["params"]["name"]
        self.calls.append(name)
        out = self.handler(name, request["params"].get("arguments") or {})
        if asyncio.iscoroutine(out):
            out = await out
        return out


def _tool(name):
    return {"name": name, "inputSchema": {"properties": {}}}


def _run_main(monkeypatch, tmp_path, tools, handler, argv):
    server = FakeServer([_tool(n) for n in tools], handler)
    monkeypatch.setattr(st, "load_tools", lambda: (server, server.tool_registry.get_all_tools()))
    args = list(argv) + ["--report", str(tmp_path / "report.txt")]
    code = asyncio.run(st.main(args))
    return code, server, (tmp_path / "report.txt")


def test_main_aborts_before_the_loop_when_setup_clip_fails(monkeypatch, tmp_path):
    def handler(name, args):
        if name == "get_session_info":
            return _resp(json.dumps({"track_count": 2}))
        if name == "get_track_info":
            return _resp(json.dumps({"is_midi_track": True}))
        if name == "create_clip":
            return _err(-32603, "clip slot is not a MIDI slot")
        return _resp("{}")

    code, server, report = _run_main(
        monkeypatch, tmp_path, ["get_tempo"], handler, ["--write"])

    assert code == 2
    assert "get_tempo" not in server.calls, "must fail fast, not cascade 400 errors"
    text = report.read_text()
    assert "FATAL:" in text and "No clip in slot" in text
    assert "swept: 0 of" in text


def test_main_allow_empty_setup_continues(monkeypatch, tmp_path):
    def handler(name, args):
        if name == "get_session_info":
            return _resp(json.dumps({"track_count": 0}))
        return _resp("ok")

    code, server, report = _run_main(
        monkeypatch, tmp_path, ["get_tempo"], handler,
        ["--write", "--allow-empty-setup"])
    assert code == 0
    assert "get_tempo" in server.calls
    assert "WARNING: could not create/verify the test clip" in report.read_text()


def test_main_exits_1_on_a_real_bug(monkeypatch, tmp_path):
    def handler(name, args):
        if name == "get_explode_tool":
            return _err(-32603, "KeyError: 'clip'")
        return _resp("fine")

    code, server, report = _run_main(
        monkeypatch, tmp_path, ["get_tempo", "get_explode_tool"], handler, [])
    assert code == 1
    text = report.read_text()
    assert "--- EXCEPTIONS (likely bugs) ---" in text and "explode_tool" in text
    assert "failures: 1 (exceptions=1, timeouts=0, handled errors=0)" in text
    # incremental log has one line per tool
    assert len((tmp_path / "report.txt.jsonl").read_text().splitlines()) == 2


def test_main_precondition_cascade_is_not_a_failure(monkeypatch, tmp_path):
    def handler(name, args):
        return _err(-32603, "No clip in slot (track=0, clip=0)")

    code, _, report = _run_main(
        monkeypatch, tmp_path, ["get_clip_a", "get_clip_b"], handler, [])
    assert code == 0
    text = report.read_text()
    assert "[2] No clip in slot (track=0, clip=0)" in text.split("--- PRECONDITION-GATED")[1]


def test_main_records_timeouts(monkeypatch, tmp_path):
    async def slow(name, args):
        await asyncio.sleep(1)
        return _resp("late")

    code, _, report = _run_main(
        monkeypatch, tmp_path, ["get_slow_tool"], slow, ["--timeout", "0.05"])
    assert code == 1
    text = report.read_text()
    assert "slow_tool" in text and "no response in 0.05s" in text


def test_main_dry_run_never_calls_tools(monkeypatch, tmp_path):
    def handler(name, args):
        raise AssertionError("dry run must not call Ableton")

    code, server, report = _run_main(
        monkeypatch, tmp_path, ["get_tempo", "GIF_maker"], handler, ["--dry-run", "--only", "tempo"])
    assert code == 0
    assert server.calls == []
    assert not report.exists()


def test_main_reports_known_unsupported_without_calling(monkeypatch, tmp_path):
    code, server, report = _run_main(
        monkeypatch, tmp_path, ["m4l_status", "get_tempo"],
        lambda name, args: _resp("fine"), [])
    assert code == 0
    assert "m4l_status" not in server.calls
    assert "requires Max for Live bridge" in report.read_text()


def test_successful_response_keeps_its_ok_status():
    status, _ = st.classify_result('{"status": "ok", "message": "No clip in slot"}')
    assert status == st.OK, "a precondition phrase in a success payload is not a failure"


# --------------------------------------------------- clip retargeting ---

def test_retarget_clip_args_points_clip_tools_at_the_setup_clip():
    args = {"track_index": 0, "clip_index": 0}
    assert st.retarget_clip_args("get_clip_info", args, 3, 1) == {"track_index": 3, "clip_index": 1}
    assert st.retarget_clip_args("transpose_clip_notes", args, 3, 0) == {"track_index": 3, "clip_index": 0}


def test_retarget_clip_args_leaves_other_tools_alone():
    args = {"track_index": 0}
    assert st.retarget_clip_args("get_track_volume", args, 3, 1) == {"track_index": 0}


def test_retarget_clip_args_does_not_mutate_shared_safe_args():
    args = {"track_index": 0, "clip_index": 0}
    st.retarget_clip_args("get_clip_info", args, 2, 0)
    assert args == {"track_index": 0, "clip_index": 0}


def test_main_retargets_clip_tools_to_the_verified_clip(monkeypatch, tmp_path):
    seen = []

    def handler(name, args):
        if name == "get_session_info":
            return _resp(json.dumps({"track_count": 2}))
        if name == "get_track_info":
            return _resp(json.dumps({"is_midi_track": args["track_index"] == 1}))
        if name == "create_clip":
            return _resp("created")
        if name == "get_clip_info":
            seen.append(dict(args))
            return _resp(json.dumps({"has_clip": True, "length": 4.0}))
        if name == "add_notes_to_clip":
            return _resp("added")
        return _resp("fine")

    code, _, report = _run_main(
        monkeypatch, tmp_path, ["get_clip_info"], handler, ["--write"])
    assert code == 0
    assert seen and all(a["track_index"] == 1 for a in seen), \
        "setup clip was on track 1; the sweep must not query track 0"
    assert "clip tools target track 1, slot 0" in report.read_text()


# ---------------------------------------------------------------------------
# Safety: a plain sweep must never mutate a live set.
#
# Regression: the hand-maintained DESTRUCTIVE / SAFE_WRITES lists were
# incomplete, so a run with --write OFF created a MIDI track, grouped and
# renamed tracks, added 21 clips and changed the tempo on a real show set.
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", [
    "set_tempo", "set_track_name", "create_clip", "create_instrument_track",
    "group_tracks", "duplicate_clip_to_arrangement", "add_notes_to_clip",
    "rename_locator", "quantize_clip_notes", "send_osc_macro",
    "subscribe_ableset", "start_ableset_listener", "restore_checkpoint",
])
def test_write_shaped_names_are_skipped_without_write(name):
    from scripts.test_tools import classify_skip

    skip = classify_skip(name, allow_write=False)
    assert skip is not None, f"{name} would mutate a live set without --write"
    assert skip[0] in ("read-only", "destructive")


@pytest.mark.parametrize("name", [
    "get_session_info", "get_track_info", "get_all_tracks_info",
    "get_clip_info", "get_track_routing", "get_scene_names",
])
def test_read_tools_still_run_without_write(name):
    from scripts.test_tools import classify_skip

    assert classify_skip(name, allow_write=False) is None


def test_write_flag_still_allows_declared_writes():
    from scripts.test_tools import classify_skip

    # SAFE_WRITES members are the ones --write deliberately re-enables.
    assert classify_skip("set_tempo", allow_write=True) is None


@pytest.mark.parametrize("name", [
    # mutation verbs that were missing from the old _LOOKS_MUTATING regex
    "rollback", "safe_experiment", "restore_checkpoint", "setup_send_return",
    "batch_set_mixer", "batch_set_hidden_parameters", "batch_set_follow_actions",
    "humanize_notes", "transform_notes", "randomize_clip_notes",
    "copy_notes_between_clips", "modify_clip_notes", "harmonize_melody",
    "quantize_to_scale", "transpose_clip_notes", "euclidean_rhythm",
    "scale_constrained_generate", "stutter_effect", "clip_to_grid",
    "grid_to_clip", "build_chord_progression", "build_bassline_for_progression",
    "build_song_skeleton", "audio_clip_to_midi", "hum_to_clip",
    "produce_idea_from_prompt", "smart_freeze", "match_reference_track",
    "match_reference_mix", "tap_tempo", "re_enable_automation",
    "zoom_scroll_view", "end_undo_step", "jump_in_running_session_clip",
    "jump_to_locator", "jump_to_next_locator", "jump_to_prev_locator",
    "jump_to_cue", "navigate_playback", "disarm_track", "select_all_notes",
    "deselect_all_notes", "clip_scrub", "clip_scrub_native", "clip_stop_scrub",
    "device_ab_compare", "video_failover", "activate_backup_preset",
    "optimize_performance", "configure_plugin", "preview_browser_item",
    "remember_preference", "forget_preference", "get_session_snapshot",
])
def test_unclassified_or_mutating_names_never_run_without_write(name):
    skip = st.classify_skip(name, allow_write=False)
    assert skip is not None, f"{name} would run in a read-only sweep"
    assert skip[0] in ("read-only", "destructive")


@pytest.mark.parametrize("name", ["rollback", "safe_experiment", "restore_checkpoint"])
def test_restore_tools_are_destructive_even_with_write(name):
    assert st.classify_skip(name, allow_write=True)[0] == "destructive"


def test_safe_arg_tables_match_registered_schemas(monkeypatch, tmp_path):
    """Hand-written sweep args must not be stale (unknown args -> -32602)."""
    monkeypatch.setenv("ABLEBRIDGE_CACHE_DIR", str(tmp_path))
    from MCP_Server.server import MCPServer

    registry = MCPServer().tool_registry
    tools = {t["name"]: t for t in registry.get_all_tools()}
    problems = []
    for table_name, table in (("SAFE_ARGS", st.SAFE_ARGS),
                              ("SAFE_WRITES", st.SAFE_WRITES)):
        for name, args in table.items():
            if name not in tools:
                continue  # stale entry for a tool that no longer exists
            schema = tools[name].get("inputSchema", {}) or {}
            props = schema.get("properties", {}) or {}
            extra = sorted(k for k in args if k not in props)
            missing = sorted(k for k in (schema.get("required") or [])
                             if k not in args)
            if extra or missing:
                problems.append((table_name, name, extra, missing))
    assert problems == []


def test_unavailable_status_is_bucketed_as_unsupported():
    status, message = st.classify_result(json.dumps({
        "status": "unavailable", "reason": "M4L device absent", "fix": "add it"}))
    assert status == st.UNSUPPORTED
    assert "M4L device absent" in message


def test_retarget_clip_args_uses_clip_index_not_only_the_name():
    args = {"track_index": 0, "clip_index": 0}
    assert st.retarget_clip_args("get_warp_markers", args, 3, 2) == {
        "track_index": 3, "clip_index": 2}
