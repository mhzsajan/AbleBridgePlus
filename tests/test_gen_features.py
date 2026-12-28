"""Tests for the docs/FEATURES.md categorisation in scripts/gen_features.py.

The generator used to dump unlisted tools into an "Everything Else" section and
still exit 0, so the section silently grew to 49 tools. These tests make that
drift loud: every registered tool must be claimed by a rule, and unknown tools
must come back uncategorised so the generator can fail.
"""
import collections
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "gen_features.py"


def _load_generator():
    spec = importlib.util.spec_from_file_location("gen_features", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gen():
    return _load_generator()


@pytest.fixture(scope="module")
def tools(gen):
    from MCP_Server.server import MCPServer

    registry = MCPServer().tool_registry
    return [
        {"name": tool["name"],
         "module": getattr(registry.get_tool(tool["name"]), "__module__", "") or ""}
        for tool in registry.get_all_tools()
    ]


def test_every_registered_tool_is_categorized(gen, tools):
    sections, uncategorized, _ = gen.categorize(tools)
    assert uncategorized == [], (
        "no FEATURES.md section for: " + ", ".join(uncategorized)
        + " — add them to GROUPS or map their module in MODULE_GROUPS")


def test_sections_cover_each_tool_exactly_once(gen, tools):
    sections, _, _ = gen.categorize(tools)
    listed = [name for items in sections.values() for name in items]
    assert len(listed) == len(tools)
    assert len(set(listed)) == len(listed), (
        "tools listed more than once: "
        + ", ".join(sorted(n for n, c in collections.Counter(listed).items() if c > 1)))
    assert sum(len(items) for items in sections.values()) == len(tools)


def test_no_duplicate_assignments_in_groups(gen):
    counts = collections.Counter()
    for items in gen.GROUPS.values():
        counts.update(items)
    duplicates = sorted(name for name, count in counts.items() if count > 1)
    assert duplicates == [], f"listed in more than one section: {duplicates}"


def test_no_stale_names_in_groups(gen, tools):
    known = {tool["name"] for tool in tools}
    stale = sorted(set(gen.NAME_TO_GROUP) - known)
    assert stale == [], f"GROUPS references tools that no longer exist: {stale}"


def test_every_section_has_a_description(gen):
    missing = [name for name in gen.GROUPS if name not in gen.DESCRIBE]
    assert missing == []


def test_unknown_tool_is_uncategorized(gen):
    assert gen.classify("definitely_not_a_real_tool", "MCP_Server.tools.mystery") is None
    assert gen.classify("definitely_not_a_real_tool") is None


def test_module_default_claims_new_tools(gen):
    assert gen.classify(
        "brand_new_browser_tool", "MCP_Server.tools.browser") == "Browser, Search & Plugins"
    assert gen.classify(
        "brand_new_video_tool", "MCP_Server.tools.vsync_automation") == "Video & Lighting"


@pytest.mark.parametrize("name,section", [
    # the tools that used to land in "Everything Else"
    ("show_preflight", "Doctor & Performance Monitoring"),
    ("refresh_browser_cache", "Browser, Search & Plugins"),
    ("load_instrument_or_effect", "Browser, Search & Plugins"),
    ("get_track_devices", "Tracks"),
    ("set_track_volume", "Tracks"),
    ("set_external_param", "Live Show Bridge & OSC"),
    ("send_osc_macro", "Live Show Bridge & OSC"),
    ("subscribe_ableset", "Live Show Bridge & OSC"),
    ("list_checkpoints", "Project Context & Checkpoints"),
    ("rollback", "Project Context & Checkpoints"),
    ("safe_experiment", "Project Context & Checkpoints"),
    ("create_named_locator", "Arrangement View"),
    ("jump_to_locator", "Arrangement View"),
    ("apply_output_preset", "Output Routing"),
    ("get_current_output_routing", "Output Routing"),
    ("measure_clip_loudness", "Audio Intelligence"),
    ("analyze_sample_timbre", "Audio Intelligence"),
    ("match_reference_mix", "Producer Pipeline"),
    ("set_video_layer", "Video & Lighting"),
    ("video_failover", "Video & Lighting"),
    ("set_arrangement_mixer_automation", "Automation"),
    # listed twice before the dedupe
    ("get_clip_context", "Project Context & Checkpoints"),
])
def test_known_tools_land_in_the_expected_section(gen, name, section):
    assert gen.classify(name) == section


def test_render_has_no_catch_all_section(gen, tools):
    sections, _, _ = gen.categorize(tools)
    document = gen.render(sections, len(tools))
    assert "Everything Else" not in document
    headers = [line for line in document.splitlines() if line.startswith("## ")]
    assert headers[0] == "## Contents"
    assert len(headers) == len(sections) + 1


def test_render_stamps_the_current_release_version(gen, tools):
    """The header used to be hardcoded to v0.5.0 forever."""
    from MCP_Server.version import __version__

    sections, _, _ = gen.categorize(tools)
    document = gen.render(sections, len(tools))
    assert f"(v{__version__})" in document
    assert "v0.5.0" not in document
