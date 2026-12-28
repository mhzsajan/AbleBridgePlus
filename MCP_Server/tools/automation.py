"""Automation tool handlers for AbletonBridge."""
import json
import math
from typing import List, Dict, Optional
from mcp.server.fastmcp import Context
from MCP_Server.tools._base import _tool_handler
from MCP_Server.connections.ableton import CommandError, get_ableton_connection
from MCP_Server.constants import MAX_AUTOMATION_POINTS
from MCP_Server.validation import (
    _validate_index, _validate_range, _validate_automation_points,
    _reduce_automation_points, validate_time,
)

_CURVE_TYPES = (
    "sine", "cosine", "exponential", "logarithmic", "linear", "triangle",
    "sawtooth", "s_curve", "ease_in", "ease_out", "ease_in_out", "square",
    "pulse", "random",
)


# ---------------------------------------------------------------------------
# Parameter-name guard
# ---------------------------------------------------------------------------
# The remote script resolves parameter names per call (mixer aliases first,
# then every loaded device) and raises "Parameter '' not found" when handed a
# blank name. That user mistake only surfaced after a full round-trip — and,
# for create_track_automation, after an auto-checkpoint — and the connection
# logged it at ERROR. Blank names are now rejected before the socket is opened.

#: Mixer parameters the remote script always exposes on a regular track.
_MIXER_PARAMETER_EXAMPLES = ("Volume", "Pan")

#: Cap on the parameter list returned in an unknown-name error. Enough to be
#: useful, small enough that a rack with thousands of parameters cannot bloat
#: the response (or the round-trips used to build it).
_MAX_LISTED_PARAMETERS = 60
_MAX_LISTED_DEVICES = 8

_PARAMETER_HINT = (
    "Pass a mixer alias ('Volume', 'Pan', 'Send A', 'Send B', ...) or the exact, "
    "case-insensitive name of a loaded device parameter. Call get_track_devices("
    "track_index=...) to see what is loaded before automating it."
)


def _clean_parameter_name(parameter_name) -> Optional[str]:
    """Return the stripped parameter name, or None when it cannot be used.

    Non-strings are rejected rather than coerced: json True/1 would otherwise
    reach Live as a name and fail there instead of here.
    """
    if not isinstance(parameter_name, str):
        return None
    name = parameter_name.strip()
    return name or None


def _blank_parameter_error(track_index: int, parameter_name=None) -> str:
    """Structured error for a missing/blank parameter name. No Live call."""
    return json.dumps({
        "status": "error",
        "error": "invalid_parameter_name",
        "message": "parameter_name must be a non-empty string. "
                   "Nothing was sent to Ableton.",
        "track_index": track_index,
        "parameter_name": parameter_name,
        "hint": _PARAMETER_HINT,
    })


def _available_track_parameters(ableton, track_index: int) -> List[str]:
    """Best-effort list of parameter names accepted on a track.

    Only called on the error path (an unknown name), so the extra read-only
    round-trips are paid once per mistake rather than on every automation
    call. Never raises: an unreadable track just yields the mixer aliases and
    the caller adds guidance.
    """
    names = list(_MIXER_PARAMETER_EXAMPLES)
    try:
        track_info = ableton.send_command("get_track_info",
                                          {"track_index": track_index})
    except Exception:
        return names
    if not isinstance(track_info, dict):
        return names
    raw_devices = track_info.get("devices")
    if not isinstance(raw_devices, list):
        return names
    devices = [d for d in raw_devices[:_MAX_LISTED_DEVICES]
               if isinstance(d, dict)]
    for position, device in enumerate(devices):
        device_index = device.get("index", position)
        try:
            params = ableton.send_command("get_device_parameters", {
                "track_index": track_index,
                "device_index": device_index,
            })
        except Exception:
            continue
        if not isinstance(params, dict):
            continue
        param_list = params.get("parameters")
        if not isinstance(param_list, list):
            continue
        for param in param_list:
            name = param.get("name") if isinstance(param, dict) else None
            if name and name not in names:
                names.append(name)
            if len(names) >= _MAX_LISTED_PARAMETERS:
                return names
    return names


def _unknown_parameter_error(ableton, track_index: int, parameter_name: str) -> str:
    """Structured error for a name Live could not resolve, listing what exists."""
    available = _available_track_parameters(ableton, track_index)
    payload = {
        "status": "error",
        "error": "unknown_parameter",
        "message": "Parameter '{0}' not found on track {1}. Nothing was changed.".format(
            parameter_name, track_index),
        "track_index": track_index,
        "parameter_name": parameter_name,
        "hint": _PARAMETER_HINT,
    }
    if available:
        payload["available_parameters"] = available
    return json.dumps(payload)


def _is_unknown_parameter(error: Exception) -> bool:
    """True when the remote script's error means 'that name does not exist'."""
    return "not found" in str(error).lower()


def register_tools(mcp):
    @mcp.tool()
    @_tool_handler("creating clip automation")
    def create_clip_automation(ctx: Context, track_index: int, clip_index: int,
                                parameter_name: str, automation_points: List[Dict[str, float]]) -> str:
        """Create automation for a parameter within a session clip.

        For automation inside a session clip's envelope. For arrangement-level track
        automation (Volume, Pan, etc. on the timeline), use create_track_automation instead.

        Parameters:
        - track_index: The index of the track
        - clip_index: The index of the clip slot
        - parameter_name: Name of the parameter to automate (e.g., "Osc 1 Pos", "Filter 1 Freq")
        - automation_points: List of {time: float, value: float} dictionaries

        IMPORTANT — use as FEW points as possible.  Ableton linearly interpolates
        between breakpoints, so a smooth ramp from 0→1 over 4 beats needs only
        2 points:  [{"time": 0, "value": 0}, {"time": 4, "value": 1}]
        For a triangle (up then down) use 3 points.  For gentle curves 4-8 max.
        Do NOT send 20+ points for simple shapes — it creates staircase artifacts.

        Values are in the parameter's native range (usually 0.0–1.0).
        Time is in beats from clip start.
        Any existing automation for this parameter is cleared before writing.
        """
        _validate_index(track_index, "track_index")
        _validate_index(clip_index, "clip_index")
        parameter_name = _clean_parameter_name(parameter_name)
        if parameter_name is None:
            return _blank_parameter_error(track_index)
        automation_points = _validate_automation_points(automation_points)
        automation_points = _reduce_automation_points(automation_points)
        ableton = get_ableton_connection()
        try:
            result = ableton.send_command("create_clip_automation", {
                "track_index": track_index,
                "clip_index": clip_index,
                "parameter_name": parameter_name,
                "automation_points": automation_points
            })
        except CommandError as e:
            if _is_unknown_parameter(e):
                return _unknown_parameter_error(ableton, track_index, parameter_name)
            raise
        pts = result.get("points_added", len(automation_points))
        return f"Created automation with {pts} points for parameter '{parameter_name}'"

    @mcp.tool()
    @_tool_handler("getting clip automation")
    def get_clip_automation(ctx: Context, track_index: int, clip_index: int,
                            parameter_name: str) -> str:
        """
        Read existing automation from a clip for a specific parameter.

        Samples the automation envelope at 64 evenly-spaced points across the clip length.

        Parameters:
        - track_index: The index of the track containing the clip
        - clip_index: The index of the clip slot containing the clip
        - parameter_name: Name of the parameter (e.g., "Volume", "Pan", or any device parameter name)
        """
        _validate_index(track_index, "track_index")
        _validate_index(clip_index, "clip_index")
        parameter_name = _clean_parameter_name(parameter_name)
        if parameter_name is None:
            return _blank_parameter_error(track_index)
        ableton = get_ableton_connection()
        result = ableton.send_command("get_clip_automation", {
            "track_index": track_index,
            "clip_index": clip_index,
            "parameter_name": parameter_name,
        })
        if not result.get("has_automation"):
            reason = result.get("reason", "No automation found")
            return f"No automation for '{parameter_name}': {reason}"
        return json.dumps(result)

    @mcp.tool()
    @_tool_handler("clearing clip automation")
    def clear_clip_automation(ctx: Context, track_index: int, clip_index: int,
                              parameter_name: str) -> str:
        """
        Clear automation for a specific parameter in a clip.

        Parameters:
        - track_index: The index of the track containing the clip
        - clip_index: The index of the clip slot containing the clip
        - parameter_name: Name of the parameter to clear automation for
        """
        _validate_index(track_index, "track_index")
        _validate_index(clip_index, "clip_index")
        parameter_name = _clean_parameter_name(parameter_name)
        if parameter_name is None:
            return _blank_parameter_error(track_index)
        ableton = get_ableton_connection()
        result = ableton.send_command("clear_clip_automation", {
            "track_index": track_index,
            "clip_index": clip_index,
            "parameter_name": parameter_name,
        })
        if result.get("cleared"):
            return f"Cleared automation for '{parameter_name}'"
        return f"Could not clear automation for '{parameter_name}': {result.get('reason', 'Unknown')}"

    @mcp.tool()
    @_tool_handler("listing automated parameters")
    def list_clip_automated_parameters(ctx: Context, track_index: int, clip_index: int) -> str:
        """
        List all parameters that have automation in a given clip.

        Parameters:
        - track_index: The index of the track containing the clip
        - clip_index: The index of the clip slot containing the clip
        """
        _validate_index(track_index, "track_index")
        _validate_index(clip_index, "clip_index")
        ableton = get_ableton_connection()
        result = ableton.send_command("list_clip_automated_params", {
            "track_index": track_index,
            "clip_index": clip_index,
        })
        params = result.get("automated_parameters", [])
        if not params:
            return "No automated parameters found in this clip"
        output = f"Found {len(params)} automated parameter(s):\n\n"
        for p in params:
            source = p.get("source", "Unknown")
            output += f"• {p.get('name', '?')} (source: {source})"
            if "device_index" in p:
                output += f" [device {p['device_index']}]"
            output += "\n"
        return output

    @mcp.tool()
    @_tool_handler("creating track automation")
    def create_track_automation(
        ctx: Context,
        track_index: int,
        parameter_name: str,
        automation_points: list,
    ) -> str:
        """Create automation for a track parameter (arrangement-level).

        For arrangement-level automation on the timeline. For automation within a
        session clip's envelope, use create_clip_automation instead.

        Parameters:
        - track_index: The index of the track
        - parameter_name: Name of the parameter to automate (e.g., "Volume", "Pan").
          Must be non-empty; blank names are rejected without contacting Ableton.
        - automation_points: List of {time: float, value: float} dictionaries
        """
        _validate_index(track_index, "track_index")
        parameter_name = _clean_parameter_name(parameter_name)
        if parameter_name is None:
            return _blank_parameter_error(track_index)
        automation_points = _validate_automation_points(automation_points)
        automation_points = _reduce_automation_points(automation_points)
        ableton = get_ableton_connection()
        try:
            result = ableton.send_command("create_track_automation", {
                "track_index": track_index,
                "parameter_name": parameter_name,
                "automation_points": automation_points,
            })
        except CommandError as e:
            # Live resolves the name; "Parameter 'X' not found" is user input,
            # not a broken connection, so answer with the names that do exist.
            if _is_unknown_parameter(e):
                return _unknown_parameter_error(ableton, track_index, parameter_name)
            raise
        return f"Created track automation for '{parameter_name}' with {result.get('points_added', len(automation_points))} points"

    @mcp.tool()
    @_tool_handler("clearing track automation")
    def clear_track_automation(
        ctx: Context,
        track_index: int,
        parameter_name: str,
        start_time: float,
        end_time: float,
    ) -> str:
        """Clear automation for a parameter in a time range (arrangement-level).

        Parameters:
        - track_index: The index of the track
        - parameter_name: Name of the parameter to clear automation for
        - start_time: Start time in beats
        - end_time: End time in beats
        """
        _validate_index(track_index, "track_index")
        start_time = validate_time(start_time, "start_time")
        end_time = validate_time(end_time, "end_time")
        if start_time >= end_time:
            # Was returned as a plain string, which _tool_handler wrapped in a
            # status "ok" envelope: an invalid range looked like success.
            raise ValueError(
                f"start_time ({start_time}) must be less than end_time ({end_time}).")
        parameter_name = _clean_parameter_name(parameter_name)
        if parameter_name is None:
            return _blank_parameter_error(track_index)
        ableton = get_ableton_connection()
        result = ableton.send_command("clear_track_automation", {
            "track_index": track_index,
            "parameter_name": parameter_name,
            "start_time": start_time,
            "end_time": end_time,
        })
        return f"Cleared automation for '{parameter_name}' from {start_time} to {end_time}"

    @mcp.tool()
    @_tool_handler("creating automation curve")
    def create_automation_curve(ctx: Context, track_index: int, clip_index: int,
                                  parameter_name: str, curve_type: str = "sine",
                                  start_value: float = 0.0, end_value: float = 1.0,
                                  cycles: float = 1.0, points: int = 32) -> str:
        """Generate curved automation for a clip parameter.

        Parameters:
        - track_index: The track index
        - clip_index: The clip slot index
        - parameter_name: Name of the parameter to automate
        - curve_type: "sine", "cosine", "exponential", "logarithmic", "linear", "triangle", "sawtooth", "s_curve", "ease_in", "ease_out", "ease_in_out", "square", "pulse", "random" (default: "sine")
        - start_value: Starting value (0.0-1.0, default: 0.0)
        - end_value: Ending value (0.0-1.0, default: 1.0)
        - cycles: Number of cycles for periodic curves (default: 1.0)
        - points: Number of automation points to generate (default: 32)
        """
        _validate_index(track_index, "track_index")
        _validate_index(clip_index, "clip_index")
        parameter_name = _clean_parameter_name(parameter_name)
        if parameter_name is None:
            return _blank_parameter_error(track_index)
        if curve_type not in _CURVE_TYPES:
            raise ValueError(
                f"Unknown curve_type '{curve_type}'. Valid: {', '.join(_CURVE_TYPES)}")
        if isinstance(points, bool) or not isinstance(points, int):
            raise ValueError(f"points must be an integer, got {type(points).__name__}")
        if points < 1 or points > MAX_AUTOMATION_POINTS:
            raise ValueError(
                f"points must be between 1 and {MAX_AUTOMATION_POINTS}, got {points}")
        start_value = _validate_range(start_value, "start_value", 0.0, 1.0)
        end_value = _validate_range(end_value, "end_value", 0.0, 1.0)
        if (isinstance(cycles, bool) or not isinstance(cycles, (int, float))
                or not math.isfinite(float(cycles)) or cycles < 0):
            raise ValueError("cycles must be a finite, non-negative number")

        # Get clip length
        ableton = get_ableton_connection()
        clip_info = ableton.send_command("get_clip_info", {
            "track_index": track_index,
            "clip_index": clip_index,
        })
        try:
            clip_length = float(clip_info.get("length", 4.0))
        except (TypeError, ValueError):
            clip_length = 4.0
        if not math.isfinite(clip_length) or clip_length <= 0:
            clip_length = 4.0

        automation_points = []
        for i in range(points):
            t = i / max(1, points - 1)  # normalized 0..1
            point_time = t * clip_length

            if curve_type == "linear":
                value = start_value + (end_value - start_value) * t
            elif curve_type == "sine":
                value = start_value + (end_value - start_value) * (0.5 + 0.5 * math.sin(2 * math.pi * cycles * t - math.pi / 2))
            elif curve_type == "cosine":
                value = start_value + (end_value - start_value) * (0.5 - 0.5 * math.cos(2 * math.pi * cycles * t))
            elif curve_type == "exponential":
                value = start_value + (end_value - start_value) * (t ** 2)
            elif curve_type == "logarithmic":
                value = start_value + (end_value - start_value) * math.sqrt(t)
            elif curve_type == "triangle":
                phase = (t * cycles) % 1.0
                tri = 2 * phase if phase < 0.5 else 2 * (1 - phase)
                value = start_value + (end_value - start_value) * tri
            elif curve_type == "sawtooth":
                phase = (t * cycles) % 1.0
                value = start_value + (end_value - start_value) * phase
            elif curve_type == "s_curve":
                # Smooth S-curve (sigmoid-like via cubic Hermite)
                s = t * t * (3 - 2 * t)
                value = start_value + (end_value - start_value) * s
            elif curve_type == "ease_in":
                # Slow start, fast end (cubic)
                value = start_value + (end_value - start_value) * (t ** 3)
            elif curve_type == "ease_out":
                # Fast start, slow end (cubic)
                value = start_value + (end_value - start_value) * (1 - (1 - t) ** 3)
            elif curve_type == "ease_in_out":
                # Slow start and end, fast middle (quintic)
                s = t * t * t * (t * (t * 6 - 15) + 10)
                value = start_value + (end_value - start_value) * s
            elif curve_type == "square":
                # Square wave
                phase = (t * cycles) % 1.0
                value = end_value if phase < 0.5 else start_value
            elif curve_type == "pulse":
                # Pulse wave (25% duty cycle)
                phase = (t * cycles) % 1.0
                value = end_value if phase < 0.25 else start_value
            elif curve_type == "random":
                import random
                value = start_value + (end_value - start_value) * random.random()

            value = max(0.0, min(1.0, value))
            automation_points.append({"time": point_time, "value": value})

        try:
            ableton.send_command("create_clip_automation", {
                "track_index": track_index,
                "clip_index": clip_index,
                "parameter_name": parameter_name,
                "automation_points": automation_points,
            })
        except CommandError as e:
            if _is_unknown_parameter(e):
                return _unknown_parameter_error(ableton, track_index, parameter_name)
            raise

        return f"Created {curve_type} automation curve ({points} points) for '{parameter_name}' on track {track_index} clip {clip_index}"

    @mcp.tool()
    @_tool_handler("clearing clip envelope")
    def clear_clip_envelope(ctx: Context, track_index: int, clip_index: int,
                             parameter_name: str) -> str:
        """Clear automation envelope for a specific parameter using clip.clear_envelope().

        Parameters:
        - track_index: The track index
        - clip_index: The clip slot index
        - parameter_name: Name of the parameter whose envelope to clear
        """
        _validate_index(track_index, "track_index")
        _validate_index(clip_index, "clip_index")
        parameter_name = _clean_parameter_name(parameter_name)
        if parameter_name is None:
            return _blank_parameter_error(track_index)
        ableton = get_ableton_connection()
        result = ableton.send_command("clear_clip_envelope", {
            "track_index": track_index, "clip_index": clip_index,
            "parameter_name": parameter_name,
        })
        return json.dumps(result)

    @mcp.tool()
    @_tool_handler("clearing all clip envelopes")
    def clear_all_clip_envelopes(ctx: Context, track_index: int, clip_index: int) -> str:
        """Clear ALL automation envelopes from a clip.

        Parameters:
        - track_index: The track index
        - clip_index: The clip slot index
        """
        _validate_index(track_index, "track_index")
        _validate_index(clip_index, "clip_index")
        ableton = get_ableton_connection()
        result = ableton.send_command("clear_all_clip_envelopes", {
            "track_index": track_index, "clip_index": clip_index,
        })
        return json.dumps(result)

    @mcp.tool()
    @_tool_handler("getting automation value at time")
    def get_clip_automation_value(ctx: Context, track_index: int, clip_index: int,
                                    parameter_name: str, time: float) -> str:
        """Read the automation envelope value at a specific time.

        Parameters:
        - track_index: The track index
        - clip_index: The clip slot index
        - parameter_name: Name of the parameter
        - time: Time position in beats to read the value at
        """
        _validate_index(track_index, "track_index")
        _validate_index(clip_index, "clip_index")
        parameter_name = _clean_parameter_name(parameter_name)
        if parameter_name is None:
            return _blank_parameter_error(track_index)
        time = validate_time(time, "time")
        ableton = get_ableton_connection()
        result = ableton.send_command("get_clip_automation_value", {
            "track_index": track_index, "clip_index": clip_index,
            "parameter_name": parameter_name, "time": time,
        })
        return json.dumps(result)

    @mcp.tool()
    @_tool_handler("getting hi-res automation")
    def get_clip_automation_hires(ctx: Context, track_index: int, clip_index: int,
                                    parameter_name: str, sample_count: int = 128) -> str:
        """Read automation envelope with configurable sample resolution.

        Parameters:
        - track_index: The track index
        - clip_index: The clip slot index
        - parameter_name: Name of the parameter
        - sample_count: Number of sample points (2-512, default: 128)
        """
        _validate_index(track_index, "track_index")
        _validate_index(clip_index, "clip_index")
        parameter_name = _clean_parameter_name(parameter_name)
        if parameter_name is None:
            return _blank_parameter_error(track_index)
        if (isinstance(sample_count, bool) or not isinstance(sample_count, int)
                or sample_count < 2 or sample_count > 512):
            raise ValueError(
                f"sample_count must be an integer between 2 and 512, got {sample_count}")
        ableton = get_ableton_connection()
        result = ableton.send_command("get_clip_automation_hires", {
            "track_index": track_index, "clip_index": clip_index,
            "parameter_name": parameter_name, "sample_count": sample_count,
        })
        return json.dumps(result)

    @mcp.tool()
    @_tool_handler("creating step automation")
    def create_step_automation(ctx: Context, track_index: int, clip_index: int,
                                 parameter_name: str, steps: list) -> str:
        """Create step (held-value) automation — each step holds its value for a duration.

        Parameters:
        - track_index: The track index
        - clip_index: The clip slot index
        - parameter_name: Name of the parameter to automate
        - steps: List of {time, value, duration} dicts. duration > 0 creates a held step.
        """
        _validate_index(track_index, "track_index")
        _validate_index(clip_index, "clip_index")
        parameter_name = _clean_parameter_name(parameter_name)
        if parameter_name is None:
            return _blank_parameter_error(track_index)
        if not isinstance(steps, list) or not steps:
            raise ValueError("steps must be a non-empty list of "
                             "{time, value, duration} objects")
        for i, step in enumerate(steps):
            if not isinstance(step, dict):
                raise ValueError(f"Step {i} must be a dictionary")
            for field in ("time", "value", "duration"):
                if field not in step:
                    continue
                raw = step[field]
                if (isinstance(raw, bool) or not isinstance(raw, (int, float))
                        or not math.isfinite(float(raw))):
                    raise ValueError(
                        f"Step {i} {field} must be a finite number, got {raw!r}")
                if field in ("time", "duration") and raw < 0:
                    raise ValueError(
                        f"Step {i} {field} must be non-negative, got {raw}")
        ableton = get_ableton_connection()
        result = ableton.send_command("create_step_automation", {
            "track_index": track_index, "clip_index": clip_index,
            "parameter_name": parameter_name, "steps": steps,
        })
        return json.dumps(result)
