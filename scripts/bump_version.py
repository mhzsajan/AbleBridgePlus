#!/usr/bin/env python3
"""Bump the release version everywhere it is declared, atomically.

The version is not a single number in one file. It appears as a literal in six
places and, because Live's Control Surface entry *is* the remote-script folder
name, as `AbleBridgePlus_X_Y_Z` in every document that tells a user where to
copy the script or what to select in Preferences. `tests/test_version_sync.py`
fails when any of them drift, which is the point: this script exists so a bump
is one command instead of eight hand edits.

Usage:
    python scripts/bump_version.py 0.11.0            # bump and verify
    python scripts/bump_version.py 0.11.0 --dry-run  # show what would change
    python scripts/bump_version.py 0.11.0 --no-test  # skip the test run

After a real bump you must still redeploy the remote script (Ableton reads the
versioned folder name) and reselect the control surface in Live. The script
prints the exact commands; it does not touch your Ableton installation.
"""
from __future__ import annotations

import argparse
import datetime
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# (path, regex with one capture group holding the version)
VERSION_SOURCES = (
    ("pyproject.toml", r'^version\s*=\s*"([^"]+)"'),
    ("MCP_Server/version.py", r'^__version__\s*=\s*"([^"]+)"'),
    ("AbleBridgePlus/version.py", r'^SCRIPT_VERSION\s*=\s*"([^"]+)"'),
    ("MCP_Server/tools/doctor.py", r'^EXPECTED_SCRIPT_VERSION\s*=\s*"([^"]+)"'),
    ("release/install.sh", r"Installer\s+v(\d[\d.]*)"),
    ("release/install.bat", r"Installer\s+v(\d[\d.]*)"),
)

# Files that spell out the versioned folder name a user must pick in Live.
FOLDER_NAME_SOURCES = (
    "README.md",
    "release/README.md",
    "release/install.bat",
    "release/install.sh",
    "docs/INSTALLATION.md",
    "docs/OPENCODE.md",
    "docs/CLAUDE_DESKTOP.md",
    "site/index.html",
)

# Documents that state the current released version outside the six literals.
CURRENT_VERSION_SOURCES = (("docs/ROADMAP.md", r"Current version:\s*\*\*v(\d[\d.]*)\*\*"),)

CHANGELOG = "CHANGELOG.md"


def folder_name(version: str) -> str:
    return "AbleBridgePlus_" + version.replace(".", "_")


def read_version() -> str:
    match = re.search(VERSION_SOURCES[0][1], (ROOT / VERSION_SOURCES[0][0]).read_text(encoding="utf-8"), re.M)
    if not match:
        sys.exit("could not read the current version from pyproject.toml")
    return match.group(1)


def validated(new: str) -> str:
    if not re.fullmatch(r"\d+\.\d+\.\d+", new):
        sys.exit(f"'{new}' is not a valid version (expected MAJOR.MINOR.PATCH)")
    # Live imports the folder as a module: a '.' would split it, so the
    # versioned folder must be strictly AbleBridgePlus_<n>_<n>_<n>.
    if not re.fullmatch(r"AbleBridgePlus_\d+_\d+_\d+", folder_name(new)):
        sys.exit(f"'{new}' would produce an unimportable folder name ({folder_name(new)})")
    return new


def rewrite_literal(path: str, pattern: str, old: str, new: str, dry_run: bool) -> bool:
    """Replace the version captured by `pattern`, leaving the rest untouched."""
    p = ROOT / path
    text = p.read_text(encoding="utf-8")
    match = re.search(pattern, text, re.M)
    if not match:
        sys.exit(f"{path}: version literal not found (pattern {pattern!r})")
    if match.group(1) != old:
        sys.exit(f"{path}: expected {old}, found {match.group(1)} — files are already out of sync")
    replaced = text[: match.start(1)] + new + text[match.end(1):]
    if not dry_run:
        p.write_text(replaced, encoding="utf-8")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="Bump the AbleBridgePlus release version.")
    ap.add_argument("version", help="new version, e.g. 0.11.0")
    ap.add_argument("--dry-run", action="store_true", help="report changes without writing")
    ap.add_argument("--no-test", action="store_true", help="skip the post-bump test run")
    ap.add_argument("--date", default=datetime.date.today().isoformat(), help="changelog date")
    args = ap.parse_args()

    old = read_version()
    new = validated(args.version)
    if old == new:
        sys.exit(f"already at {old}")

    old_folder, new_folder = folder_name(old), folder_name(new)
    changed: list[str] = []

    for path, pattern in VERSION_SOURCES:
        rewrite_literal(path, pattern, old, new, args.dry_run)
        changed.append(path)

    for path, pattern in CURRENT_VERSION_SOURCES:
        if (ROOT / path).exists():
            rewrite_literal(path, pattern, old, new, args.dry_run)
            changed.append(path)

    for path in FOLDER_NAME_SOURCES:
        p = ROOT / path
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8")
        if old_folder not in text:
            # Only files that actually mention the folder are required to.
            continue
        if not args.dry_run:
            p.write_text(text.replace(old_folder, new_folder), encoding="utf-8")
        if path not in changed:
            changed.append(path)

    # Promote an Unreleased changelog section, if there is one.
    cl = ROOT / CHANGELOG
    if cl.exists():
        text = cl.read_text(encoding="utf-8")
        if "## [Unreleased]" in text:
            if not args.dry_run:
                cl.write_text(
                    text.replace("## [Unreleased]", f"## [{new}] - {args.date}", 1),
                    encoding="utf-8",
                )
            changed.append(CHANGELOG)

    verb = "would update" if args.dry_run else "updated"
    print(f"{verb} {len(changed)} file(s): {old} -> {new}")
    for path in changed:
        print(f"  {path}")

    if args.dry_run:
        print("\ndry run: nothing written")
        return 0

    if args.no_test:
        print("\nskipped tests (--no-test)")
    else:
        print("\nrunning the suite (tests/test_version_sync.py is the real check)...")
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "tests", "-q"],
            cwd=ROOT,
        )
        if proc.returncode != 0:
            print("\nTESTS FAILED — review the diff before committing", file=sys.stderr)
            return proc.returncode

    print(
        "\nnext steps (Ableton must be closed):\n"
        f"  rsync -a --delete --exclude __pycache__ --exclude '*.pyc' \\\n"
        f"    {ROOT}/AbleBridgePlus/ \\\n"
        f"    \"$HOME/Music/Ableton/User Library/Remote Scripts/{new_folder}\"/\n"
        f"  then reselect '{new_folder}' under Preferences > Link/Tempo/MIDI > Control Surface\n"
        f"  and run `doctor` — it should report 'script version aligned ({new})'"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
