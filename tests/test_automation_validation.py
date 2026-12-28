"""Unit tests for the automation/clips input guards.

These pin the two live-sweep defects (a blank parameter name reaching Live, a
read-only clip-slot colour write) plus the cheap type/range checks added to
clips.py. Every test drives the real tool functions through ``_tool_handler``
with a mocked Ableton client: no socket is opened and no Ableton is required.
"""
import asyncio
import json
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from MCP_Server.connections.ableton import CommandError  # noqa: E402
from MCP_Server.tools import _base, automation, clips, studio_memory  # noqa: E402


# ---------------------------------------------------------------------------
# Harness: capture registered tools, mock the Ableton client
# ---------------------------------------------------------------------------


class _Registrar:
    """Minimal stand-in for the FastMCP adapter (mirrors server._FastMCPAdapter)."""

    def __init__(self):
        self.tools = {}

    def tool(self, *args, **kwargs):
        name = kwargs.get("name")

        def decorator(fn):
            self.tools[name or fn.__name__] = fn
            return fn

        return decorator


class _FakeAbleton:
    """Records commands and replays canned results; never touches a socket."""

    def __init__(self, results=None, errors=None):
        self.commands = []
        self._results = dict(results or {})
        self._errors = dict(errors or {})

    def send_command(self, command_type, params=None):
        self.commands.append((command_type, dict(params or {})))
        if command_type in self._errors:
            raise self._errors[command_type]
        return self._results.get(command_type, {})

    def sent(self, command_type):
        return [p for c, p in self.commands if c == command_type]


def _tool_map(module, monkeypatch, ableton):
    """Register ``module``'s tools against the fake client.

    Auto-checkpointing is disabled by making the "is there a live connection"
    probe return None, and the change journal is stubbed so tests never write
    to the user's studio memory on disk.
    """
    monkeypatch.setattr(studio_memory, "journal_append", lambda *a, **k: None)
    monkeypatch.setattr(_base, "_get_live_connection", lambda: None)
    registrar = _Registrar()
    module.register_tools(registrar)
    monkeypatch.setattr(module, "get_ableton_connection", lambda: ableton)
    return registrar.tools


def _call(tool, **kwargs):
    """Run a decorated tool to completion and decode its JSON envelope."""
    return json.loads(asyncio.run(tool(ctx=None, **kwargs)))


POINTS = [{"time": 0.0, "value": 0.5}, {"time": 4.0, "value": 1.0}]


# ---------------------------------------------------------------------------
# 1. create_track_automation must reject blank names without contacting Live
# ---------------------------------------------------------------------------


def test_create_track_automation_rejects_empty_parameter_name(monkeypatch, caplog):
    caplog.set_level(logging.ERROR, logger="AbletonBridge")
    fake = _FakeAbleton()
    tools = _tool_map(automation, monkeypatch, fake)

    payload = _call(tools["create_track_automation"], track_index=2,
                    parameter_name="", automation_points=POINTS)

    assert payload["status"] == "error"
    assert payload["error"] == "invalid_parameter_name"
    assert payload["track_index"] == 2
    assert fake.commands == [], (
        "a blank parameter name was forwarded to Live: {0}".format(fake.commands))
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == [], (
        "user input produced ERROR-level log noise")


def test_create_track_automation_rejects_whitespace_only_parameter_name(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(automation, monkeypatch, fake)

    payload = _call(tools["create_track_automation"], track_index=0,
                    parameter_name="   \t", automation_points=POINTS)

    assert payload["error"] == "invalid_parameter_name"
    assert fake.commands == []


def test_create_track_automation_rejects_missing_parameter_name(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(automation, monkeypatch, fake)

    payload = _call(tools["create_track_automation"], track_index=0,
                    parameter_name=None, automation_points=POINTS)

    assert payload["error"] == "invalid_parameter_name"
    assert fake.commands == []


def test_create_track_automation_lists_available_parameters_for_unknown_name(monkeypatch):
    fake = _FakeAbleton(
        results={
            "get_track_info": {"devices": [{"index": 0, "name": "Operator"}]},
            "get_device_parameters": {
                "device_name": "Operator",
                "parameters": [{"name": "Osc 1 Pos"}, {"name": "Filter 1 Freq"}],
            },
        },
        errors={"create_track_automation":
                CommandError("Parameter 'Nope' not found")},
    )
    tools = _tool_map(automation, monkeypatch, fake)

    payload = _call(tools["create_track_automation"], track_index=1,
                    parameter_name="Nope", automation_points=POINTS)

    assert payload["status"] == "error"
    assert payload["error"] == "unknown_parameter"
    assert "Nope" in payload["message"]
    assert payload["parameter_name"] == "Nope"
    available = payload["available_parameters"]
    assert "Volume" in available and "Pan" in available
    assert "Osc 1 Pos" in available, available
    # The failed write is the only automation command sent: no retry.
    assert len(fake.sent("create_track_automation")) == 1


def test_create_track_automation_forwards_a_valid_name(monkeypatch):
    fake = _FakeAbleton(results={"create_track_automation": {"points_added": 2}})
    tools = _tool_map(automation, monkeypatch, fake)

    payload = _call(tools["create_track_automation"], track_index=0,
                    parameter_name="  Pan  ", automation_points=POINTS)

    assert payload["status"] == "ok"
    sent = fake.sent("create_track_automation")[0]
    assert sent["parameter_name"] == "Pan", sent
    assert sent["automation_points"] == POINTS


def test_create_clip_automation_also_rejects_blank_name(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(automation, monkeypatch, fake)

    payload = _call(tools["create_clip_automation"], track_index=0, clip_index=0,
                    parameter_name="", automation_points=POINTS)

    assert payload["error"] == "invalid_parameter_name"
    assert fake.commands == []


def test_clear_track_automation_reports_an_invalid_range_as_an_error(monkeypatch):
    """It used to return the string "Error: ..." inside a status "ok" envelope."""
    fake = _FakeAbleton()
    tools = _tool_map(automation, monkeypatch, fake)

    payload = _call(tools["clear_track_automation"], track_index=0,
                    parameter_name="Volume", start_time=4.0, end_time=4.0)

    assert payload["status"] == "error"
    assert "start_time" in payload["message"]
    assert fake.commands == []


# ---------------------------------------------------------------------------
# 2. set_clip_slot_properties must not send the read-only colour write
# ---------------------------------------------------------------------------


def test_set_clip_slot_color_reports_unsupported_without_writing(monkeypatch, caplog):
    caplog.set_level(logging.ERROR, logger="AbletonBridge")
    fake = _FakeAbleton()
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _call(tools["set_clip_slot_properties"], track_index=0,
                    clip_index=3, color_index=17)

    assert payload["status"] == "unsupported"
    assert payload["unsupported"] == ["color_index"]
    assert payload["suggested_tool"] == "set_clip_color"
    assert "set_clip_color" in payload["message"]
    assert fake.commands == [], (
        "the read-only colour write was still forwarded: {0}".format(fake.commands))
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == [], (
        "an expected capability limitation was logged at ERROR")


def test_set_clip_slot_stop_button_still_applies_alongside_unsupported_color(monkeypatch):
    fake = _FakeAbleton(results={
        "set_clip_slot_properties": {"track_index": 0, "clip_index": 1,
                                     "has_stop_button": False},
    })
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _call(tools["set_clip_slot_properties"], track_index=0,
                    clip_index=1, has_stop_button=False, color_index=5)

    assert payload["status"] == "unsupported"
    assert payload["applied"]["has_stop_button"] is False
    sent = fake.sent("set_clip_slot_properties")
    assert len(sent) == 1, fake.commands
    assert "color_index" not in sent[0], "colour write leaked into the payload"
    assert sent[0]["has_stop_button"] is False


def test_set_clip_slot_stop_button_only_keeps_the_original_response(monkeypatch):
    expected = {"track_index": 0, "clip_index": 1, "has_stop_button": True}
    fake = _FakeAbleton(results={"set_clip_slot_properties": expected})
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _call(tools["set_clip_slot_properties"], track_index=0,
                    clip_index=1, has_stop_button=True)

    assert payload == expected
    assert fake.sent("set_clip_slot_properties")[0] == {
        "track_index": 0, "clip_index": 1, "has_stop_button": True}


def test_set_clip_slot_color_out_of_range_is_rejected(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _call(tools["set_clip_slot_properties"], track_index=0,
                    clip_index=0, color_index=99)

    assert payload["status"] == "error"
    assert "Invalid input" in payload["message"]
    assert fake.commands == []


# ---------------------------------------------------------------------------
# 3. cheap type/range guards on the other clips.py arguments
# ---------------------------------------------------------------------------


def test_add_notes_extended_rejects_out_of_range_pitch(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _call(tools["add_notes_extended"], track_index=0, clip_index=0,
                    notes=[{"pitch": 200, "start_time": 0.0, "duration": 1.0,
                            "velocity": 100}])

    assert payload["status"] == "error"
    assert "Invalid input" in payload["message"]
    assert fake.commands == []


def test_add_notes_extended_rejects_out_of_range_velocity(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _call(tools["add_notes_extended"], track_index=0, clip_index=0,
                    notes=[{"pitch": 60, "start_time": 0.0, "duration": 1.0,
                            "velocity": 0}])

    assert payload["status"] == "error"
    assert fake.commands == []


def test_remove_notes_range_rejects_negative_start_time(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _call(tools["remove_notes_range"], track_index=0, clip_index=0,
                    from_time=-1.0)

    assert payload["status"] == "error"
    assert "from_time" in payload["message"]
    assert fake.commands == []


def test_duplicate_clip_region_rejects_zero_length(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _call(tools["duplicate_clip_region"], track_index=0, clip_index=0,
                    region_start=0.0, region_length=0.0, destination_time=4.0)

    assert payload["status"] == "error"
    assert "region_length" in payload["message"]
    assert fake.commands == []


def test_set_clip_launch_mode_rejects_unknown_mode(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _call(tools["set_clip_launch_mode"], track_index=0, clip_index=0,
                    launch_mode=7)

    assert payload["status"] == "error"
    assert fake.commands == []


def test_set_clip_pitch_rejects_out_of_range_semitones(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _call(tools["set_clip_pitch"], track_index=0, clip_index=0,
                    pitch_coarse=99)

    assert payload["status"] == "error"
    assert fake.commands == []


def test_warp_marker_tools_validate_the_indices(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _call(tools["get_warp_markers"], track_index=-1, clip_index=0)

    assert payload["status"] == "error"
    assert "track_index" in payload["message"]
    assert fake.commands == []


# ---------------------------------------------------------------------------
# 4. automation_points are validated AND the normalised points are sent
# ---------------------------------------------------------------------------


def test_create_track_automation_sends_normalised_points(monkeypatch):
    fake = _FakeAbleton(results={"create_track_automation": {"points_added": 2}})
    tools = _tool_map(automation, monkeypatch, fake)

    payload = _call(tools["create_track_automation"], track_index=0,
                    parameter_name="Volume", automation_points=[
                        {"time": 0, "value": 0}, {"time": 4, "value": 1}])

    assert payload["status"] == "ok"
    sent = fake.sent("create_track_automation")[0]
    assert sent["automation_points"] == [
        {"time": 0.0, "value": 0.0}, {"time": 4.0, "value": 1.0}]
    assert all(isinstance(p["time"], float) and isinstance(p["value"], float)
               for p in sent["automation_points"])


def test_create_clip_automation_rejects_non_finite_or_non_numeric_values(monkeypatch):
    for bad_value in (float("nan"), float("inf"), "0.5", None, True):
        fake = _FakeAbleton()
        tools = _tool_map(automation, monkeypatch, fake)
        payload = _call(tools["create_clip_automation"], track_index=0,
                        clip_index=0, parameter_name="Volume",
                        automation_points=[{"time": 0.0, "value": bad_value}])
        assert payload["status"] == "error", bad_value
        assert "Invalid input" in payload["message"], bad_value
        assert fake.commands == [], bad_value


def test_clear_track_automation_rejects_negative_start_time(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(automation, monkeypatch, fake)

    payload = _call(tools["clear_track_automation"], track_index=0,
                    parameter_name="Volume", start_time=-1.0, end_time=2.0)

    assert payload["status"] == "error"
    assert "start_time" in payload["message"]
    assert fake.commands == []


# ---------------------------------------------------------------------------
# 5. create_automation_curve / hires / steps validation
# ---------------------------------------------------------------------------


def test_create_automation_curve_rejects_bad_points_or_curve_before_live(monkeypatch):
    for kwargs in (
        {"curve_type": "bogus"},
        {"points": 0},
        {"points": -4},
        {"points": 501},
    ):
        fake = _FakeAbleton()
        tools = _tool_map(automation, monkeypatch, fake)
        call = dict(track_index=0, clip_index=0, parameter_name="Volume")
        call.update(kwargs)
        payload = _call(tools["create_automation_curve"], **call)
        assert payload["status"] == "error", kwargs
        assert fake.commands == [], kwargs


def test_create_automation_curve_builds_points_from_clip_length(monkeypatch):
    fake = _FakeAbleton(results={"get_clip_info": {"length": 8.0}})
    tools = _tool_map(automation, monkeypatch, fake)

    payload = _call(tools["create_automation_curve"], track_index=0,
                    clip_index=0, parameter_name="Volume",
                    curve_type="linear", start_value=0.0, end_value=1.0,
                    points=3)

    assert payload["status"] == "ok"
    sent = fake.sent("create_clip_automation")[0]
    assert [p["time"] for p in sent["automation_points"]] == [0.0, 4.0, 8.0]
    assert [p["value"] for p in sent["automation_points"]] == [0.0, 0.5, 1.0]


def test_create_automation_curve_reports_unknown_parameter(monkeypatch):
    fake = _FakeAbleton(
        results={"get_clip_info": {"length": 4.0},
                 "get_track_info": {"devices": []}},
        errors={"create_clip_automation":
                CommandError("Parameter 'Nope' not found")},
    )
    tools = _tool_map(automation, monkeypatch, fake)

    payload = _call(tools["create_automation_curve"], track_index=0,
                    clip_index=0, parameter_name="Nope", points=2)

    assert payload["status"] == "error"
    assert payload["error"] == "unknown_parameter"
    assert "Nope" in payload["message"]


def test_get_clip_automation_hires_validates_sample_count(monkeypatch):
    for bad in (1, 513, 0, -5, True):
        fake = _FakeAbleton()
        tools = _tool_map(automation, monkeypatch, fake)
        payload = _call(tools["get_clip_automation_hires"], track_index=0,
                        clip_index=0, parameter_name="Volume",
                        sample_count=bad)
        assert payload["status"] == "error", bad
        assert "sample_count" in payload["message"], bad
        assert fake.commands == [], bad

    fake = _FakeAbleton()
    tools = _tool_map(automation, monkeypatch, fake)
    _call(tools["get_clip_automation_hires"], track_index=0, clip_index=0,
          parameter_name="Volume", sample_count=64)
    assert fake.sent("get_clip_automation_hires")[0]["sample_count"] == 64


def test_get_clip_automation_value_rejects_negative_time(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(automation, monkeypatch, fake)

    payload = _call(tools["get_clip_automation_value"], track_index=0,
                    clip_index=0, parameter_name="Volume", time=-0.5)

    assert payload["status"] == "error"
    assert "time" in payload["message"]
    assert fake.commands == []


def test_create_step_automation_validates_steps_before_live(monkeypatch):
    for bad_steps in (
        [],
        "not-a-list",
        ["not-a-dict"],
        [{"time": 0.0, "value": 0.5, "duration": -1.0}],
        [{"time": -1.0, "value": 0.5, "duration": 1.0}],
        [{"time": 0.0, "value": float("nan"), "duration": 1.0}],
    ):
        fake = _FakeAbleton()
        tools = _tool_map(automation, monkeypatch, fake)
        payload = _call(tools["create_step_automation"], track_index=0,
                        clip_index=0, parameter_name="Volume",
                        steps=bad_steps)
        assert payload["status"] == "error", bad_steps
        assert fake.commands == [], bad_steps

    fake = _FakeAbleton()
    tools = _tool_map(automation, monkeypatch, fake)
    steps = [{"time": 0.0, "value": 0.5, "duration": 1.0}]
    _call(tools["create_step_automation"], track_index=0, clip_index=0,
          parameter_name="Volume", steps=steps)
    assert fake.sent("create_step_automation")[0]["steps"] == steps


# ---------------------------------------------------------------------------
# 6. clips.py nested note validation
# ---------------------------------------------------------------------------


def test_add_notes_to_clip_sends_validated_normalised_notes(monkeypatch):
    fake = _FakeAbleton()
    tools = _tool_map(clips, monkeypatch, fake)

    payload = _call(tools["add_notes_to_clip"], track_index=0, clip_index=0,
                    notes=[{"pitch": 60, "start_time": 0, "duration": 1,
                            "velocity": 100}])

    assert payload["status"] == "ok"
    sent = fake.sent("add_notes_to_clip")[0]["notes"][0]
    assert sent == {"pitch": 60, "start_time": 0.0, "duration": 1.0,
                    "velocity": 100}


def test_add_notes_extended_rejects_bad_nested_fields(monkeypatch):
    base = {"pitch": 60, "start_time": 0.0, "duration": 1.0, "velocity": 100}
    bad_notes = [
        "not-a-list",
        [{**base, "start_time": -1.0}],
        [{**base, "duration": 0}],
        [{**base, "duration": float("inf")}],
        [{**base, "mute": "yes"}],
        [{**base, "probability": 1.5}],
        [{**base, "velocity_deviation": 500.0}],
        [{**base, "release_velocity": 128}],
    ]
    for notes in bad_notes:
        fake = _FakeAbleton()
        tools = _tool_map(clips, monkeypatch, fake)
        payload = _call(tools["add_notes_extended"], track_index=0,
                        clip_index=0, notes=notes)
        assert payload["status"] == "error", notes
        assert "Invalid input" in payload["message"], notes
        assert fake.commands == [], notes


def test_get_notes_extended_rejects_negative_start_or_span(monkeypatch):
    for kwargs in ({"start_time": -1.0}, {"time_span": -0.5}):
        fake = _FakeAbleton()
        tools = _tool_map(clips, monkeypatch, fake)
        payload = _call(tools["get_notes_extended"], track_index=0,
                        clip_index=0, **kwargs)
        assert payload["status"] == "error", kwargs
        assert fake.commands == [], kwargs
