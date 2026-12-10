"""M4L unavailability: one gate, one payload, no Ableton required.

The Max for Live device is NOT shipped with this build (M4L_Device/ contains
only a README), so the bridge can never connect here. These tests pin the
contract that replaced a scattering of raw exceptions and prose:

* ``require_m4l()`` raises ``M4LUnavailable`` (not a socket/connection error);
* every tool in m4l_tools.py returns exactly
  ``{"status": "unavailable", "reason": ..., "fix": ...}``;
* ``_tool_handler`` renders that payload without logging at ERROR level;
* ``doctor`` says plainly that the device file is absent;
* the availability probe is cached instead of re-run per tool.
"""
import asyncio
import inspect
import json
import logging
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from MCP_Server.connections import m4l as m4l_conn  # noqa: E402
from MCP_Server.connections.m4l import (  # noqa: E402
    M4LUnavailable,
    m4l_available,
    m4l_device_files,
    m4l_unavailable_result,
    require_m4l,
    reset_m4l_availability_cache,
)
from MCP_Server.tools import _base  # noqa: E402

PAYLOAD_KEYS = {"status", "reason", "fix"}

# m4l_tools.py also hosts two plain-ableton tools; they are not M4L-gated.
NOT_M4L_TOOLS = {"get_take_lanes", "create_take_lane"}

# Tools with an enum-ish argument need a value that gets past validation.
ARGS = {
    "track_index": 0,
    "device_index": 0,
    "parameter_index": 0,
    "chain_index": 0,
    "chain_device_index": 0,
    "clip_index": 0,
    "value": 0.5,
    "parameters": [{"index": 1, "value": 0.5}],
    "modifications": "[]",
    "note_ids": "[]",
    "properties": "{}",
    "lom_path": "live_set",
    "property_name": "tempo",
    "device_uri": "ableton:/devices/instrument",
    "note": 60,
    "groove_index": 0,
    "left": -1.0,
    "right": 1.0,
    "time": 0.0,
    "length": 4.0,
    "wait_ms": 300,
    "cue_point_index": 0,
    "variation_index": 0,
    "target_index": 0,
    "extra_path": "",
    "beat_time": 0.0,
    "action": "get_state",
}
OVERRIDES = {
    "clip_scrub": {"action": "scrub"},
    "set_groove_properties": {"base": 0.5},
}
SKIP_ARGS = {"ctx"}


@pytest.fixture(autouse=True)
def _fresh_probe(monkeypatch):
    """No bridge is ever present for these tests, and no verdict is stale."""
    reset_m4l_availability_cache()
    monkeypatch.setattr(m4l_conn, "M4L_AVAILABILITY_TTL_SECONDS", 10.0)
    yield
    reset_m4l_availability_cache()


def _collect_tools(register, module):
    tools = {}

    class _MCP:
        def tool(self, *args, **kwargs):
            name = kwargs.get("name")

            def deco(fn):
                tools[name or fn.__name__] = fn
                return fn
            return deco

    register(_MCP())
    return tools


def _call(fn, name):
    overrides = OVERRIDES.get(name, {})
    kwargs = {}
    for param in inspect.signature(fn).parameters.values():
        if param.name in SKIP_ARGS:
            continue
        value = overrides.get(param.name, ARGS.get(param.name))
        if value is None:
            if param.default is not inspect.Parameter.empty:
                continue
            raise AssertionError(
                "{0} needs a test argument for {1}".format(name, param.name))
        kwargs[param.name] = value
    kwargs["ctx"] = None
    result = asyncio.run(fn(**kwargs))
    assert isinstance(result, str), "{0} returned {1!r}".format(name, result)
    return json.loads(result)


# ---------------------------------------------------------------------------
# The repo really does not ship a device file
# ---------------------------------------------------------------------------


def test_m4l_device_file_is_absent_from_this_repo():
    assert os.path.isdir(m4l_conn.M4L_DEVICE_DIR), m4l_conn.M4L_DEVICE_DIR
    assert os.path.basename(m4l_conn.M4L_DEVICE_DIR) == "M4L_Device"
    assert m4l_device_files() == []
    assert os.path.exists(os.path.join(m4l_conn.M4L_DEVICE_DIR, "README.md"))


# ---------------------------------------------------------------------------
# One gate, one exception, one payload
# ---------------------------------------------------------------------------


def test_require_m4l_raises_the_dedicated_exception():
    with pytest.raises(M4LUnavailable) as info:
        require_m4l()
    exc = info.value
    # Not a ConnectionError: the shared handler must not mistake a missing
    # optional bridge for a generic connection failure.
    assert not isinstance(exc, ConnectionError)
    assert ".amxd" in exc.reason
    assert "not shipped in this build" in exc.reason
    assert "M4L_Device/" in exc.reason
    assert "M4L_Device/" in exc.fix
    assert exc.to_dict()["status"] == "unavailable"


def test_canonical_payload_shape_is_exactly_three_fields():
    payload = m4l_unavailable_result()
    assert set(payload) == PAYLOAD_KEYS
    assert payload["status"] == "unavailable"
    assert payload["reason"] and payload["fix"]
    assert json.loads(json.dumps(payload)) == payload


def test_availability_probe_is_cached(monkeypatch):
    calls = []

    def _fake_connection(probe_timeout=None):
        calls.append(probe_timeout)
        raise ConnectionError("no bridge here")

    # Pretend a device file exists so the probe has to take the live path.
    monkeypatch.setattr(m4l_conn, "m4l_device_present", lambda: True)
    monkeypatch.setattr(m4l_conn, "get_m4l_connection", _fake_connection)

    assert m4l_available() is False
    assert m4l_available() is False
    assert calls == [0.75], "probe should run once and be cached"

    assert m4l_available(force_probe=True) is False
    assert calls == [0.75, 0.75]


# ---------------------------------------------------------------------------
# Every M4L tool degrades to the same payload, never an exception
# ---------------------------------------------------------------------------


def test_every_m4l_tool_returns_the_unavailable_payload():
    from MCP_Server.tools import m4l_tools

    tools = _collect_tools(m4l_tools.register_tools, m4l_tools)
    m4l_tools_under_test = {
        name: fn for name, fn in tools.items() if name not in NOT_M4L_TOOLS
    }
    assert len(m4l_tools_under_test) >= 38, sorted(tools)

    for name, fn in sorted(m4l_tools_under_test.items()):
        payload = _call(fn, name)
        assert set(payload) == PAYLOAD_KEYS, (name, payload)
        assert payload["status"] == "unavailable", (name, payload)
        assert ".amxd" in payload["reason"], (name, payload)
        assert "not shipped in this build" in payload["reason"], (name, payload)
        assert "M4L_Device/" in payload["fix"], (name, payload)
        assert "M4L bridge not available" not in json.dumps(payload), name


def test_m4l_tools_never_bypass_the_gate():
    from MCP_Server.tools import m4l_tools

    src = inspect.getsource(m4l_tools)
    assert "= get_m4l_connection(" not in src
    assert src.count("require_m4l()") >= 38


# ---------------------------------------------------------------------------
# The shared handler turns the exception into the payload, quietly
# ---------------------------------------------------------------------------


def test_tool_handler_returns_payload_without_error_log(caplog):
    caplog.set_level(logging.DEBUG, logger="AbletonBridge")

    @_base._tool_handler("doing optional M4L work")
    def _some_m4l_tool(ctx=None):
        raise M4LUnavailable(m4l_conn.M4L_DEVICE_ABSENT_REASON,
                             m4l_conn.M4L_DEVICE_ABSENT_FIX)

    raw = asyncio.run(_some_m4l_tool(None))
    payload = json.loads(raw)
    assert set(payload) == PAYLOAD_KEYS
    assert payload["status"] == "unavailable"
    assert payload["reason"] == m4l_conn.M4L_DEVICE_ABSENT_REASON
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], \
        [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


# ---------------------------------------------------------------------------
# doctor names the missing file
# ---------------------------------------------------------------------------


def test_doctor_reports_the_absent_m4l_device_file(monkeypatch):
    import MCP_Server.state as state
    from MCP_Server.tools import doctor

    # Keep the test independent of a live Ableton on port 9877.
    monkeypatch.setattr(
        doctor.socket, "create_connection",
        lambda *a, **k: (_ for _ in ()).throw(ConnectionRefusedError("no live")))
    monkeypatch.setattr(state, "m4l_connection", None)

    tools = _collect_tools(doctor.register_tools, doctor)
    result = json.loads(asyncio.run(tools["doctor"](ctx=None)))

    assert set(result) >= {"status", "problems", "checks"}
    check = next(c for c in result["checks"] if c["check"] == "m4l_bridge")
    assert set(check) == {"check", "ok", "detail", "fix"}
    assert check["ok"] is False
    assert ".amxd" in check["detail"]
    assert "M4L_Device/" in check["detail"]
    assert os.path.basename(m4l_conn.M4L_DEVICE_DIR) in check["detail"]
    assert "M4L_Device/" in check["fix"]
    assert result["problems"] >= 1
    assert any(not c["ok"] and c["check"] == "m4l_bridge"
               for c in result["checks"])
