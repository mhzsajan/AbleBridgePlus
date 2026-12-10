"""Unit tests for the read-only show preflight audit.

No Ableton and no Live set required: the Ableton client is replaced by a fake
that answers only the read commands preflight is allowed to send, and every
check is driven from that fake's payloads.
"""

import asyncio
import json

import pytest

from MCP_Server.tools import preflight
from MCP_Server.tools._base import _is_mutation


CONSISTENT_VERSIONS = {
    "pyproject.toml": "0.9.6",
    "MCP_Server/version.py": "0.9.6",
    "AbleBridgePlus/version.py": "0.9.6",
}

FRESH_CACHE = {"count": 900, "age_seconds": 30.0, "populating": False}


@pytest.fixture(autouse=True)
def no_network_probes(monkeypatch):
    """Every preflight test must be offline: stub the endpoint probe.

    The clean fixture set declares ``[192.168.1.3:2223]``, so without this the
    reachability check would try a real socket. The returned list records the
    probed addresses for tests that care.
    """
    calls = []

    def fake_probe(host, port, timeout=preflight._PROBE_TIMEOUT_S):
        calls.append((host, port))
        return preflight.REACHABLE, "tcp connect accepted (stubbed)"

    monkeypatch.setattr(preflight, "_probe_endpoint", fake_probe)
    return calls



class FakeAbleton:
    """Answers the fixed set of read commands preflight sends."""

    def __init__(self, responses, errors=None):
        self.responses = responses
        self.errors = errors or {}
        self.calls = []

    def send_command(self, command_type, params=None):
        params = params or {}
        self.calls.append((command_type, dict(params)))
        key = (command_type, params.get("track_index"))
        if key in self.errors:
            raise self.errors[key]
        if command_type in self.errors:
            raise self.errors[command_type]
        if key in self.responses:
            return self.responses[key]
        raise AssertionError(
            "preflight sent an unexpected command: {0} {1}".format(command_type, params))


def _clean_responses():
    return {
        ("get_session_info", None): {
            "version": "0.9.6", "tempo": 96.0,
            "track_count": 3, "scene_count": 4,
        },
        ("get_all_tracks_info", None): {
            "tracks": [
                {"index": 0, "name": "DRUMS", "is_midi": True, "is_audio": False,
                 "mute": False, "solo": False, "arm": False,
                 "devices": [{"name": "Drum Rack", "class_name": "DrumGroupDevice"}],
                 "is_group_track": False},
                {"index": 1, "name": "FX DELAY +OSC [192.168.1.3:2223]",
                 "is_midi": False, "is_audio": True, "mute": False, "solo": False,
                 "arm": False, "devices": [], "is_group_track": False},
                {"index": 2, "name": "VSync2 Group", "is_midi": False,
                 "is_audio": False, "mute": False, "solo": False, "arm": False,
                 "devices": [], "is_group_track": True},
            ],
            "count": 3,
        },
        ("get_playing_clips", None): {"playing_clips": [], "count": 0},
        ("get_track_routing", 0): {
            "track_index": 0, "output_routing_type": "Main",
            "output_routing_channel": "1/2",
            "available_output_types": ["Main", "Ext. Out", "Sends Only"],
        },
        ("get_track_routing", 1): {
            "track_index": 1, "output_routing_type": "Main",
            "output_routing_channel": "1/2",
            "available_output_types": ["Main", "Ext. Out", "Sends Only"],
        },
        ("get_track_routing", 2): {
            "track_index": 2, "output_routing_type": "Main",
            "output_routing_channel": "1/2",
            "available_output_types": ["Main", "Ext. Out", "Sends Only"],
        },
        ("get_track_info", 0): {
            "index": 0, "name": "DRUMS",
            "clip_slots": [{"has_clip": True}, {"has_clip": True}, {"has_clip": False}],
        },
        ("get_track_info", 1): {
            "index": 1, "name": "FX DELAY +OSC [192.168.1.3:2223]",
            "clip_slots": [{"has_clip": False}],
        },
        ("get_track_info", 2): {
            "index": 2, "name": "VSync2 Group", "clip_slots": [],
        },
    }


def _build_tool(monkeypatch, fake, versions=None, cache=None):
    """Register preflight against a capturing fake MCP and return the tool."""
    monkeypatch.setattr(preflight, "get_ableton_connection", lambda: fake)
    monkeypatch.setattr(preflight, "_collect_versions",
                        lambda: dict(versions or CONSISTENT_VERSIONS))
    monkeypatch.setattr(preflight, "_browser_cache_snapshot",
                        lambda: dict(cache or FRESH_CACHE))

    registered = {}

    class FakeMCP:
        def tool(self, *args, **kwargs):
            def decorator(func):
                registered[kwargs.get("name") or func.__name__] = func
                return func
            return decorator

    preflight.register_tools(FakeMCP())
    return registered["show_preflight"]


def _report(monkeypatch, responses=None, errors=None, **kwargs):
    fake = FakeAbleton(responses or _clean_responses(), errors)
    tool = _build_tool(monkeypatch, fake, **kwargs)
    raw = asyncio.run(tool(ctx=None))
    return json.loads(raw), fake


def _check(report, name):
    for item in report["checks"]:
        if item["name"] == name:
            return item
    raise AssertionError("missing check {0} in {1}".format(
        name, [c["name"] for c in report["checks"]]))


def test_clean_session_is_pass(monkeypatch):
    report, fake = _report(monkeypatch)

    assert report["status"] == "pass"
    assert report["counts"] == {"pass": 9, "warn": 0, "fail": 0}
    assert report["read_only"] is True
    assert [c["name"] for c in report["checks"]] == [
        "session_data", "group_track_devices", "output_routing",
        "mute_solo_state", "external_integrations", "endpoint_reachability",
        "browser_cache", "version_consistency", "session_content",
    ]
    for item in report["checks"]:
        assert item["status"] == "pass", item
    # The external endpoints of the house rig are surfaced for the operator.
    assert "192.168.1.3:2223" in _check(report, "external_integrations")["detail"]
    assert "VSync2 Group" in _check(report, "external_integrations")["detail"]
    assert fake.calls  # the audit really did read the session


def test_preflight_only_sends_read_commands(monkeypatch):
    _, fake = _report(monkeypatch)

    commands = {command for command, _params in fake.calls}
    assert commands <= preflight._READ_COMMANDS, commands
    # Nothing that could move a fader or launch a clip, and no journalled names.
    assert not any(name.startswith(("set_", "fire_", "launch_", "create_"))
                   for name in commands)
    assert not _is_mutation("show_preflight")
    # Group tracks cannot hold clips, so they are not worth a get_track_info.
    assert ("get_track_info", 2) not in fake.calls


def test_silent_midi_track_is_reported_not_flagged(monkeypatch):
    """The house set has deliberately silent MIDI/control tracks."""
    responses = _clean_responses()
    responses[("get_track_routing", 0)] = {
        "track_index": 0, "output_routing_type": "No Output",
        "available_output_types": ["Main", "No Output"],
    }
    report, _ = _report(monkeypatch, responses)

    routing = _check(report, "output_routing")
    assert routing["status"] == "pass"
    assert "silent MIDI" in routing["detail"]


def test_audio_track_with_no_output_warns(monkeypatch):
    responses = _clean_responses()
    responses[("get_track_routing", 1)] = {
        "track_index": 1, "output_routing_type": "No Output",
        "available_output_types": ["Main", "No Output"],
    }
    report, _ = _report(monkeypatch, responses)

    routing = _check(report, "output_routing")
    assert routing["status"] == "warn"
    assert "no output routing" in routing["detail"]


def test_stale_output_routing_fails_the_report(monkeypatch):
    responses = _clean_responses()
    # Track 1 still points at a group that has since been renamed, so Live no
    # longer lists the target among the track's available outputs.
    responses[("get_track_routing", 1)] = {
        "track_index": 1, "output_routing_type": "OLD FX Group",
        "output_routing_channel": "1/2",
        "available_output_types": ["Main", "Ext. Out"],
    }
    report, _ = _report(monkeypatch, responses)

    routing = _check(report, "output_routing")
    assert routing["status"] == "fail"
    assert "OLD FX Group" in routing["detail"]
    assert report["status"] == "fail"


def test_clip_playing_on_muted_track_warns(monkeypatch):
    responses = _clean_responses()
    tracks = responses[("get_all_tracks_info", None)]["tracks"]
    tracks[0]["mute"] = True
    responses[("get_playing_clips", None)] = {
        "playing_clips": [{"track_index": 0, "track_name": "DRUMS",
                           "clip_index": 0, "clip_name": "VERSE",
                           "status": "playing"}],
        "count": 1,
    }
    report, _ = _report(monkeypatch, responses)

    state = _check(report, "mute_solo_state")
    assert state["status"] == "warn"
    assert "VERSE" in state["detail"]
    assert report["status"] == "warn"


def test_solo_and_mute_on_same_track_warns(monkeypatch):
    responses = _clean_responses()
    tracks = responses[("get_all_tracks_info", None)]["tracks"]
    tracks[1]["solo"] = True
    tracks[1]["mute"] = True
    report, _ = _report(monkeypatch, responses)

    state = _check(report, "mute_solo_state")
    assert state["status"] == "warn"
    assert "soloed and muted" in state["detail"]


def test_devices_on_group_track_warn(monkeypatch):
    responses = _clean_responses()
    tracks = responses[("get_all_tracks_info", None)]["tracks"]
    tracks[2]["devices"] = [{"name": "EQ Eight", "class_name": "Eq8Device"}]
    report, _ = _report(monkeypatch, responses)

    groups = _check(report, "group_track_devices")
    assert groups["status"] == "warn"
    assert "VSync2 Group" in groups["detail"]
    assert "EQ Eight" in groups["detail"]
    assert report["status"] == "warn"


def test_version_mismatch_warns(monkeypatch):
    versions = {
        "pyproject.toml": "0.9.6",
        "MCP_Server/version.py": "0.9.6",
        "AbleBridgePlus/version.py": "0.9.5",
    }
    report, _ = _report(monkeypatch, versions=versions)

    check = _check(report, "version_consistency")
    assert check["status"] == "warn"
    assert "0.9.5" in check["detail"] and "0.9.6" in check["detail"]
    assert "drift" in check["detail"]
    assert report["status"] == "warn"


def test_empty_browser_cache_warns(monkeypatch):
    report, _ = _report(monkeypatch,
                        cache={"count": 0, "age_seconds": None,
                               "populating": False})
    check = _check(report, "browser_cache")
    assert check["status"] == "warn"
    assert "empty" in check["detail"]


def test_empty_set_fails(monkeypatch):
    responses = _clean_responses()
    responses[("get_all_tracks_info", None)] = {"tracks": [], "count": 0}
    report, _ = _report(monkeypatch, responses)

    assert _check(report, "session_content")["status"] == "fail"
    assert report["status"] == "fail"


def test_unreachable_ableton_still_returns_a_report(monkeypatch):
    monkeypatch.setattr(preflight, "get_ableton_connection",
                        lambda: FakeAbleton(
                            _clean_responses(),
                            errors={"get_session_info": ConnectionError("no socket"),
                                    "get_all_tracks_info": ConnectionError("no socket"),
                                    "get_playing_clips": ConnectionError("no socket")}))
    monkeypatch.setattr(preflight, "_collect_versions",
                        lambda: dict(CONSISTENT_VERSIONS))
    monkeypatch.setattr(preflight, "_browser_cache_snapshot", lambda: dict(FRESH_CACHE))

    registered = {}

    class FakeMCP:
        def tool(self, *args, **kwargs):
            def decorator(func):
                registered[func.__name__] = func
                return func
            return decorator

    preflight.register_tools(FakeMCP())
    report = json.loads(asyncio.run(registered["show_preflight"](ctx=None)))

    assert report["status"] == "fail"
    assert _check(report, "session_data")["status"] == "fail"
    assert "no socket" in _check(report, "session_data")["detail"]
    # Local-only checks still produced a verdict.
    assert _check(report, "version_consistency")["status"] == "pass"


def test_a_crashing_check_does_not_abort_the_report(monkeypatch):
    def boom(_session):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(
        preflight, "_CHECKS",
        (("session_data", preflight._check_session_data),
         ("exploding_check", boom),
         ("external_integrations", preflight._check_external_integrations)))

    report, _ = _report(monkeypatch)

    assert report["status"] == "fail"
    crashed = _check(report, "exploding_check")
    assert crashed["status"] == "fail"
    assert "kaboom" in crashed["detail"]
    # Everything after the crash still ran.
    assert _check(report, "external_integrations")["status"] == "pass"
    assert len(report["checks"]) == 3


def test_one_unreadable_track_degrades_it_individually(monkeypatch):
    responses = _clean_responses()
    report, _ = _report(monkeypatch, responses,
                        errors={("get_track_routing", 1): RuntimeError("bad index")})

    routing = _check(report, "output_routing")
    assert routing["status"] == "warn"
    assert "unreadable" in routing["detail"]
    # A per-track failure is not a whole-session data failure.
    assert _check(report, "session_data")["status"] == "pass"
    assert report["unread_tracks"]


# ---------------------------------------------------------------------------
# Active endpoint reachability
# ---------------------------------------------------------------------------

def test_endpoint_reachability_passes_when_no_endpoints_declared(monkeypatch):
    responses = _clean_responses()
    responses[("get_all_tracks_info", None)]["tracks"][1]["name"] = "FX DELAY"

    def boom(*args, **kwargs):
        raise AssertionError("nothing should be probed")

    monkeypatch.setattr(preflight, "_probe_endpoint", boom)
    report, _ = _report(monkeypatch, responses)

    check = _check(report, "endpoint_reachability")
    assert check["status"] == "pass"
    assert "nothing to probe" in check["detail"]
    assert report["status"] == "pass"


def test_endpoint_reachability_reports_a_live_endpoint(monkeypatch):
    report, _ = _report(monkeypatch)

    check = _check(report, "endpoint_reachability")
    assert check["status"] == "pass"
    assert "192.168.1.3:2223" in check["detail"]
    assert "reachable" in check["detail"]
    # external_integrations keeps its listing-only semantics.
    assert "reachable" not in _check(report, "external_integrations")["detail"]


def test_unreachable_endpoint_warns_but_never_fails(monkeypatch):
    monkeypatch.setattr(
        preflight, "_probe_endpoint",
        lambda host, port, timeout=0.25: (
            preflight.UNREACHABLE, "tcp refused; udp icmp port unreachable"))
    report, _ = _report(monkeypatch)

    check = _check(report, "endpoint_reachability")
    assert check["status"] == "warn"
    assert "192.168.1.3:2223" in check["detail"]
    assert "unreachable" in check["detail"]
    assert "udp icmp port unreachable" in check["detail"]
    # A device switched off mid-session must not fail the whole audit.
    assert report["status"] == "warn"
    assert report["counts"]["fail"] == 0


def test_inconclusive_udp_endpoint_is_unknown_not_a_warning(monkeypatch):
    monkeypatch.setattr(
        preflight, "_probe_endpoint",
        lambda host, port, timeout=0.25: (
            preflight.UNKNOWN, "unknown (udp, no reply expected); tcp refused"))
    report, _ = _report(monkeypatch)

    check = _check(report, "endpoint_reachability")
    assert check["status"] == "pass"
    assert "unknown (udp, no reply expected)" in check["detail"]
    assert report["status"] == "pass"


def test_probe_crash_degrades_to_unknown(monkeypatch):
    def boom(host, port, timeout=0.25):
        raise PermissionError("operation not permitted")

    monkeypatch.setattr(preflight, "_probe_endpoint", boom)
    report, _ = _report(monkeypatch)

    check = _check(report, "endpoint_reachability")
    assert check["status"] == "pass"
    assert "unknown" in check["detail"]
    assert "PermissionError" in check["detail"]
    assert report["status"] == "pass"


def test_probe_budget_is_respected(monkeypatch):
    probed = []

    def fake_probe(host, port, timeout=0.25):
        probed.append((host, port))
        return preflight.REACHABLE, "tcp connect accepted"

    monkeypatch.setattr(preflight, "_probe_endpoint", fake_probe)
    monkeypatch.setattr(preflight, "_probe_budget", lambda: 3)

    tracks = [{"index": i, "name": "T{0} 10.0.0.{1}:{2}".format(i, i + 1, 7000 + i)}
              for i in range(10)]
    check = preflight._check_endpoint_reachability({"tracks": tracks})

    assert check["status"] == "pass"
    assert len(probed) == 3
    assert "not probed (probe budget)" in check["detail"]
    assert "10.0.0.4:7003" in check["detail"]


def test_total_probe_time_budget_stops_a_slow_set(monkeypatch):
    monkeypatch.setattr(preflight, "_probe_endpoint",
                        lambda host, port, timeout=0.25: (
                            preflight.UNKNOWN, "udp, no reply expected"))
    tracks = [{"index": i, "name": "T{0} 10.0.1.{1}:{2}".format(i, i + 1, 8000 + i)}
              for i in range(5)]

    # A zero wall-clock budget means nothing is probed at all.
    check = preflight._check_endpoint_reachability(
        {"tracks": tracks, "probe_total_budget": 0.0})
    assert check["status"] == "pass"
    assert check["detail"].count("not probed (probe budget)") == 1


def test_endpoint_check_still_runs_when_another_check_fails(monkeypatch):
    responses = _clean_responses()
    # Force output_routing to fail (stale target) while the endpoint is down.
    responses[("get_track_routing", 1)] = {
        "track_index": 1, "output_routing_type": "OLD FX Group",
        "available_output_types": ["Main", "Ext. Out"],
    }
    monkeypatch.setattr(
        preflight, "_probe_endpoint",
        lambda host, port, timeout=0.25: (preflight.UNREACHABLE, "tcp refused"))
    report, _ = _report(monkeypatch, responses)

    assert _check(report, "output_routing")["status"] == "fail"
    assert _check(report, "endpoint_reachability")["status"] == "warn"
    assert report["status"] == "fail"

