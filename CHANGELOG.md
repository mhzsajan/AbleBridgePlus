# Changelog

All notable changes to AbleBridgePlus will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.10.2] - 2026-12-28

### Added
- **`verify_output_routing_profile(name)`** - read-only comparison of the live set's
  current per-track and master output routing against a saved preset (`pc`, `wing`,
  ...). Reports `ok`, `matched`, `mismatches` with expected vs actual values,
  `missing_in_live`, `not_in_preset`, and a `master` comparison; never writes.
- **`find_track(name, exact=False)`** - read-only name search across regular, return
  and master tracks (case-insensitive substring by default, full-name match with
  `exact=True`). Returns matches with current indices plus `is_group` / `is_return`
  / `is_master` flags, useful because indices shift after set edits.

### Fixed
- **`create_named_locator` beat/seconds mix-up**: the remote handler assigned the
  beat number directly to `song.current_song_time` (seconds), so locators landed in
  the wrong place whenever tempo != 60 BPM. It now converts the beat through
  `song.jump_by(beat)` from the song start (tempo-map aware), creates/renames the cue
  at the resulting seconds position, reports `position_seconds`, and restores the
  original playhead on exit (best effort).

## [0.10.1] - 2026-12-28

### Fixed

- **`save_song`**: Live's Python API has no `Song.save()` (Live 12.4.2 raised
  AttributeError); the remote handler now fails honestly and tells the user to use
  File > Save / Ctrl+S / Cmd+S (no UI automation).
- **Playback position units docs**: `set_playback_position` / `set_song_time` docs and
  responses now state **seconds** (`current_song_time`), matching the real handler
  (verified live on Live 12.4.2).
- **state cache**: cached `last_updated` is restored as a datetime (ISO string no
  longer crashes `get_state()` after restart; malformed timestamps ignored).
- **preflight**: TCP ECONNREFUSED no longer marks UDP-only OSC/NDI endpoints
  unreachable by itself (route failures / UDP evidence decide).
- **mixer**: `set_mixer` rejects unsupported master pan/mute/solo instead of silently
  succeeding; all params validated before any write (no partial writes).
- **workflows**: `batch_set_mixer` uses the right keys/commands for return tracks and
  rejects master pan/mute/solo; `setup_send_return` loads/renames on the return track
  and sets the correct send index.
- **validation**: numeric validators reject NaN/inf/bool; automation points validated
  and actually sent normalised; curves validate type/point count before round-trips.
- **clips/automation**: normalized notes are sent; `add_notes_extended` validates
  nested fields (negative times, zero/NaN durations, out-of-range probability etc.).
- **sweep harness**: default-deny non-read-only tools unless `--write`; rollback/restore
  marked destructive; stale SAFE_ARGS fixed.
- **docs/FEATURES.md**: generator stamps the real release version instead of v0.5.0.

## [0.10.0] - 2026-12-28

### Added
- **`show_preflight` — read-only show-readiness audit (496th tool).** One call answers "is this
  Live Set safe to play tonight?" and returns `pass` / `warn` / `fail` with a per-check breakdown:
  devices on group tracks, tracks routed to a target Live no longer offers, clips playing on muted
  tracks, solo+mute collisions, declared external endpoints (OSC `[ip:port]`, VSync/Videosync,
  AbleSet, NDI/Resolume, MIDI CC), browser-cache staleness and version consistency across
  `pyproject.toml` / `MCP_Server/version.py` / `AbleBridgePlus/version.py`. Every check is
  isolated, so one failure cannot abort the report. See `docs/PREFLIGHT.md`.
- `send_command(..., quiet_errors=True)` for capability probes that are *expected* to fail on some
  Live builds, so a missing API no longer looks like a malfunction in the log.
- **Usable tool-sweep harness.** Incremental report, per-tool filters and honest
  pass/fail/skip buckets (5s timeouts with prefilters), and a hard safety rule:
  the sweep **never mutates a live set without `--write`**.
- **Central capabilities registry.** One registry for Live-build support probes,
  replacing ad-hoc per-tool probing.
- **CI + release tooling.** GitHub Actions test workflow, declared dev
  dependencies, and `bump_version.py` for version bumps; `FEATURES.md` tool
  categorisation completed, with the generator failing loudly on drift.

### Fixed
- **CRITICAL: a rollback silently flattened the entire mix.** `checkpoints.restore()` sent
  track levels under the key `"value"`, while the remote dispatcher reads `"volume"` / `"pan"`
  and falls back to its defaults — so every `rollback` / `restore_checkpoint` rewrote every
  fader to **0.85** and every pan to **0.0**, then reported success. Now sent under the keys the
  remote actually reads. This path had no test coverage; it does now.
- **A capture hiccup could delete a track's clips on restore.** When `get_track_info` failed
  during capture, the `"clips"` key was omitted; `restore()` read that as "this track had no
  clips" and deleted everything on it. Failed reads are now marked `clips_unknown`, surfaced in
  the snapshot's `errors`, and skipped by clip reconciliation with an explicit note.
- **`rollback` / `restore_checkpoint` claimed success unconditionally.** `store.restore()` is
  deliberately best-effort and never raises, so its report is the only evidence. Errors now yield
  `status: "partial"` with `verified: false` and the error list, instead of a flat
  `"rolled_back"` / `"restored"`.
- **Connection failures were blamed on the M4L bridge.** The shared tool handler caught
  `ConnectionError` (raised by the Ableton TCP layer) and reported
  `"M4L bridge not available: …"`, sending operators to inspect a Max device while Live was
  down. M4L has its own `M4LUnavailable` type, so the message now says
  `"Ableton connection: …"`.
- **`get_track_delay` / `set_track_delay` on Live 12.4.2.** `MixerDevice.track_delay` is absent
  from that version's Python API, so both tools raised and logged an ERROR on every call. The
  capability is now probed once, cached, and reported as `status: "unsupported"` with the
  UI workaround — no exception, no log noise. Unchanged behaviour where the API exists.
- **`set_track_send` out-of-range indexes and `set_track_arm` on unarmable tracks** are now
  validated before the round-trip, returning the valid range / track names instead of relaying
  Ableton's `Send index out of range` and `Track cannot be armed (group track or no input)`.
- **`create_track_automation` / `create_clip_automation` with an empty parameter name** no longer
  send `Parameter '' not found` to Live. Blank names are rejected client-side; unknown names come
  back with `available_parameters` sampled from the target device.
- **`set_clip_slot_properties` no longer writes the read-only clip-slot colour.** It returns
  `status: "unsupported"` pointing at `set_clip_color` while still applying `has_stop_button`
  in the same call.
- **M4L tools now degrade identically.** `M4L_Device/` ships no `.amxd`, so the bridge can never
  connect; all 38 M4L tools return one canonical `status: "unavailable"` payload with the fix,
  instead of scattered raw errors, and `doctor` states plainly that the device file is missing.
- `clear_track_automation` returned `"Error: …"` as a *successful* result for `start_time >=
  end_time`; it now raises and produces a proper `Invalid input` envelope.
- **Tool sweep could mutate a live set.** The sweep harness now refuses to run
  mutating tools against a live set unless `--write` is passed explicitly.

### Changed
- `ABLEBRIDGE_CACHE_DIR` overrides the state cache location (default unchanged), so tests and
  secondary instances no longer write to the live `~/.ablebridge/cache`.
- `show_preflight` gained an active `endpoint_reachability` check (9 checks total): it probes
  endpoints declared in track names and reports `reachable` / `unreachable` / `unknown`. Route
  errors (`EHOSTUNREACH`, `ENETUNREACH`) and `EPIPE` on a connected UDP socket count as evidence
  of unreachability; timeouts and DNS failures stay `unknown` and never change the verdict.
  Unreachable endpoints warn rather than fail, since gear may legitimately be off.

### Notes
- Test suite grew 180 → 382 tests, all offline (mocked client).
- A blank-name automation call still triggers the structural-mutation auto-checkpoint before the
  guard runs. That ordering is deliberate: the checkpoint must precede every structural mutation,
  and reordering it to save round-trips on invalid input would weaken the safety guarantee.

## [0.9.6] - 2026-11-21

### Fixed
- **Repaired triple-encoded mojibake in all 100 `midi_cc/*.json` note/description fields.**
  UTF-8 punctuation had been read as cp437 and re-saved, so em/en dashes, fractions and umlauts
  appeared as garbled multi-character sequences. Each token was encoded back to cp437 and
  decoded as UTF-8 - 1,280 tokens fixed. No code or CC values changed, only human-readable text.
  Backups of the original files were kept outside the repo.

### Notes
- No protocol or tool changes: the show-time path stays local OSC/MIDI with no AI, MCP or internet.

## [0.9.5] - 2026-11-18

### Fixed
- **Master output switching is now device-adaptive.** A preset captured on one machine could carry
  master display names (`Ext. Out`, `41/42`) that another machine's audio device does not offer
  (`Cue Out`, `Main`, different channel labels), so `pc` ↔ `wing` switched the 49 tracks but silently
  failed on the master. The in-Live profile handler now tries the stored names first and, if they do
  not resolve (or the preset has no `master` key at all), resolves the master output from what the
  device actually exposes: WING profiles prefer a channel containing `41`/`42`, PC profiles prefer
  `1`/`2`, with a safe fallback to the first usable output. Verified on every click by read-back.
- Works with older presets that have no `master` entry — no need to re-capture before upgrading.

## [0.9.4] - 2026-11-18

### Fixed
- **Audio-profile presets now include the Master track's output routing.** Previously only the 49
  regular tracks were captured/applied, so switching `pc` ↔ `wing` left the master output on the
  WING's `Ext. Out 41/42` instead of moving it to the PC device's `1/2` (and back). Added
  `get_master_routing` / `set_master_routing` remote-script commands; both the MCP tool
  (`save_output_preset` / `apply_output_preset`) and the in-Live canvas handler (`profile.py`) now
  capture, apply and read back the master output. Older presets without a `master` key simply skip
  it — no error. Re-save both presets after upgrading.

### Changed
- Version bumped to 0.9.4 everywhere; remote folder is `AbleBridgePlus_0_9_4`.

## [0.9.3] - 2026-11-18

### Fixed
- **Audio presets are now portable.** The MCP writer (`MCP_Server/tools/output_routing.py`)
  and the remote-script reader (`AbleBridgePlus/handlers/profile.py`) both hardcoded
  `~/.ableton-bridge/routing-presets.json`, so copying an AbleSet project to another
  Mac lost the `pc` / `wing` routing snapshots and the canvas buttons had nothing to
  apply. A shared resolver (`MCP_Server/preset_store.py` and its Python-2-compatible
  twin `AbleBridgePlus/preset_store.py`) now picks the first of: env
  `ABLETON_BRIDGE_PRESET_PATH`, env `ABLETON_BRIDGE_PRESET_DIR`,
  `~/.ableton-bridge/config.json` (`routing_presets_path` / `routing_presets_dir`),
  then the legacy home path as fallback. The path is resolved at every call, so a
  freshly copied project works without restarting the server. The file can now live
  in `<Project>/AbleSet/AudioProfiles/routing-presets.json` and travel with the show.
- **Atomic write is safe with project-local paths.** `os.replace` still writes a
  sibling `.tmp` then renames, so the preset file itself must be a real file, not a
  symlink (the folder may be symlinked safely). Documented in the show-profile repo.

### Added
- `tests/test_preset_store.py` — asserts both resolvers agree, the precedence order,
  `~` expansion, malformed-config fallback, and that the MCP writer uses the resolved
  path. Full suite: 180 passing.

## [0.10.2] - 2026-12-28 - 2026-11-17

### Fixed (found by live testing 2026-11-17)
- **`show_level_watch` meter units:** Live's master meters are LINEAR 0..1, not
  dBFS (confirmed by `mix_matching._linear_to_db`). The tool compared raw linear
  values against dB thresholds, so even silence could trigger a false over-level
  warning. It now converts linear→dBFS with the same -70 dB floor before comparing,
  reports `readings_linear` and `readings_dbfs` separately, and computes RMS from
  linear power (was treating linear as dB).
- **`get_server_capabilities` tool_count:** reported `0` because it read
  `mcp._tool_manager._tools` on the FastMCP adapter (no such attribute). Now reads
  the real `tool_registry.tool_count` (495 tools after this batch).

### Added
- `docs/PLUGIN_COMPATIBILITY.md` and `docs/extensions_sdk_bridge.md` — recovered from the frozen
  legacy `mhzsajan/stagecraft` repo (2026-11-17) before it was archived. The SDK/Extensions
  transport client code lives in `MCP_Server/connections/extensions_sdk.py`, but its setup guide
  existed only in the legacy repo. Files are byte-identical to the originals.
- **The installed version is now visible inside Ableton Live.** The remote
  script's status bar reads `AbleBridgePlus v<version> ready - TCP 9877 /
  UDP 9882` when the control surface loads, and `AbleBridgePlus v<version>:
  Client connected` each time an AI client connects; `Log.txt` records
  `AbleBridgePlus v<version> initialized`. Previously the message carried only
  the ports, so the only ways to see a version were `doctor` or reading source
  files — and the old AbletonBridge → AbleBridgePlus version-number reset
  (4.0.0 → 0.8.0) made "which one is installed?" a fair question.
- **The version is also in Ableton's Preferences now.** The control surface
  entry in *Preferences → Link, Tempo & MIDI* is nothing but the script's
  folder name, so the installed copy is now named `AbleBridgePlus_0_9_1`
  (from `MCP_Server.version.remote_script_folder()`). Underscores rather than
  dots because Python splits module names on `.` — a folder called
  `AbleBridgePlus 0.9.1` cannot be imported at all (`ModuleNotFoundError: No
  module named 'AbleBridgePlus 0'`, verified against Live 12's Python 3.11).
- `doctor` checks the installed folder name against the expected
  `AbleBridgePlus_0_9_1` and reports stale copies, since that name changing is
  how a user ends up with a dead port 9877 and no visible entry to pick.

### Changed
- **Upgrading requires one re-selection in Preferences.** Live stores the
  control surface choice *by name*, and the name now contains the version, so
  after every release the saved selection points at a folder that no longer
  exists. The installers therefore delete all previous `AbleBridgePlus*`
  folders, print the new name to select, and `doctor` names the exact folder
  if you come back to a silent bridge. Input/Output stay `None` (the script
  registers no MIDI ports) — the installers and `docs/INSTALLATION.md` used to
  tell you to set them to a port name that does not exist, and
  `INSTALLATION.md` still said "AbletonBridge" in four places.
- The script's version now lives in a single file, `AbleBridgePlus/version.py`
  (the script is *copied* into Live's User Library and cannot import
  `MCP_Server`). `handlers/session.py` — whose `get_session_info` reply is what
  `doctor` checks — and the control surface both import it instead of carrying
  their own literals.
- New `tests/test_version_sync.py` fails if `pyproject.toml`,
  `MCP_Server/version.py`, `AbleBridgePlus/version.py`, doctor's
  `EXPECTED_SCRIPT_VERSION` and the installers' own version banners ever
  disagree, if the status bar stops showing the version, if the script folder
  grows a second hardcoded version literal, or if the installers/docs stop
  naming the same versioned folder. README test counts updated 159 → 164.

### Added in this batch (2026-11-17)
- **Named audio-output routing presets** for the PC ↔ WING switch: five tools
  (`get_current_output_routing`, `save_output_preset`, `list_output_presets`,
  `apply_output_preset`, `delete_output_preset`). A preset snapshots every
  track's output type/channel into `~/.ableton-bridge/routing-presets.json`
  (same directory as named checkpoints). `apply_output_preset` defaults to
  `dry_run=True`, writes via the existing `set_track_routing` command when
  asked, and verifies each write by reading the routing back; the report splits
  applied / already-matching / mismatched / skipped / errored tracks. No set
  restructure, input routing, or mixer state is touched. See
  `docs/SHOW-SETUP-TOOLS.md`.
- **AbleSet subscription tools** `subscribe_ableset` and `unsubscribe_ableset`
  in a new `MCP_Server/tools/ableset_subscribe.py`. `subscribe_ableset` sends
  `/subscribe` to AbleSet and then checks the listener snapshot, reporting an
  honest `no_data` result (with the exact manual OSC Command Tester recipe)
  when AbleSet ignores the message — sending the command is not treated as
  proof it worked.

## [0.9.2] - 2026-11-17

### Added
- **Zero-AI audio-profile switching.** The Ableton remote script now listens on
  **UDP 9883** (`OSC_PROFILE_PORT`) for raw OSC from AbleSet Canvas buttons:
  `/profile/pc`, `/profile/wing`, `/profile/status`, plus `/profile/<name>` for
  any preset saved in the shared file. A small hand-rolled OSC decoder (address
  padded to 4 bytes, optional `,s`/`,i`/`,f` type tags, big-endian args) runs on
  the listener thread; the applier is deferred to Ableton's main thread with
  `schedule_message(0, task)`, exactly like the existing UDP command path.
  Nothing here needs AI, OpenCode, or the MCP server at showtime.
- **Per-track output presets from the shared store.** The new
  `AbleBridgePlus/handlers/profile.py::apply_profile` reads
  `~/.ableton-bridge/routing-presets.json` — the same file the MCP
  `save_output_preset` tool writes — and applies **only** each track's output
  type/channel, verifying every write with `get_track_routing`. Per-track
  exceptions are collected (never reported as success), out-of-range indices
  are skipped with an error, and a track-name match is a best-effort fallback
  when setlist edits shifted the indices. `/profile/status` reports the
  available presets and the last applied result.

### Caveats (honest)
- Ableton's **global audio device** (PC speakers vs WING USB) is outside Live's
  object model and is still switched **by hand** — this feature routes tracks,
  not the OS audio device.
- The **WING must be connected** for its `Ext. Out` output names to resolve;
  when it isn't, affected tracks are recorded as errors, not silently skipped.
- **Regenerate the presets after any setlist edit** (track indices shift).
- Version bumped to 0.9.2 everywhere; versioned install folder
  `AbleBridgePlus_0_9_2`.

## [0.9.1-hotfix] - 2026-11-17 (server-side only, no remote-script change)

- **OSC int→float fix (found by live test against the WING console):** `_send_osc_message`
  emitted python-osc's `,i` type tag for Python ints. The Behringer WING (and
  possibly other show gear) silently **ignores** `,i`-tagged numeric OSC and only
  acts on `,f` — so `set_external_param` / `set_wing_delay_time_from_tempo`
  reported `sent: true` while the console stored nothing. Numeric args are now
  coerced to float before sending (bools left as `,T`/`,F`). **Verified live:**
  `/fx/5/time` written as int was ignored (stayed 499); after the fix the same
  helper wrote 250 and the console stored 250 (read back via MCP). Restored to
  499 after the test. This is a server-side-only change — the Ableton remote
  script is unchanged, so no reinstall or version bump is needed.

## [0.9.1] - 2026-11-17

Show-control follow-up: AbleSet state, tempo-driven WING delay, a generic LOM
capability probe, and locator-macro auto-fire. Tool count 484 → **488**
(verified by instantiating `MCPServer()`).
Version and versioned install folder bumped to `0.9.1` / `AbleBridgePlus_0_9_1`
everywhere.

### Added
- `set_wing_delay_time_from_tempo` — computes the WING delay time in ms from an
  Ableton tempo (e.g. `30000 / BPM` for a 1/8 note) and writes it to the device
  over OSC. Result of the earlier "delay follows tempo" finding: MIDI Clock sync
  to the WING was never achievable through LOM, so the reliable path is a helper
  that reads tempo and writes the device's effect-time parameter.
- `start_ableset_listener` / `get_ableset_state` plus the
  `ableton://ableset/state` resource — a background listener for AbleSet's show
  state (song / section / start / end; the listener binds UDP 39052, not AbleSet's
  own 39051, to avoid a bind conflict — a human must point AbleSet's OSC output
  at it), a tool to read the latest
  snapshot, and an MCP resource exposing it, so clients stop polling a dead
  control surface.
- `probe_lom_capability(root="song", track_index=0, clip_index=0,
  device_index=0, pattern="")` — a read-only `dir()` probe of a **whitelisted**
  Live Object Model surface (`song`, `track`, `clip`, `device`, `scene`,
  `return`). Filters attribute names by a case-insensitive substring; with no
  pattern it reports a curated short list (envelope / automation / clip / cue /
  send / mute / volume) plus the first ~40 names alphabetically, instead of
  dumping the whole `dir()`. It never evaluates a user-supplied path and never
  mutates the set.

### Changed
- **Locator macros now auto-fire.** A macro registered with
  `register_locator_macro` now fires automatically after a successful
  `jump_to_locator`; the v0.9.0 note that auto-fire was "intentionally deferred"
  is now obsolete. `fire_locator_macro` remains available for explicit firing.
- Bumped the single-sourced release version to 0.9.1 in `pyproject.toml`,
  `MCP_Server/version.py`, `AbleBridgePlus/version.py` and doctor's
  `EXPECTED_SCRIPT_VERSION`; versioned install/docs folder is now
  `AbleBridgePlus_0_9_1`.

### Tests / fixture hygiene
- Added `tests/fixtures/replay.json` (referenced by `tests/test_replay.py` but
  missing from the tree). It maps `"command:params"` → recorded handler
  response, so the replay suite runs fully offline with no Ableton.
- Fixed the eight pre-existing Python 3.14 test failures without changing
  production behavior: the seven `test_replay.py` failures came from
  `asyncio.get_event_loop()` no longer creating a loop (the test helper now
  uses `asyncio.run()`), and
  `test_audio_reader.py::test_non_pcm_extensible_is_rejected` now accepts the
  Python 3.13+ `wave` API, which parses WAVE_FORMAT_EXTENSIBLE itself and raises
  on a non-PCM subformat instead of surfacing the older "unknown format" error
  the manual parser hooks.

## [0.9.0] - 2026-11-17

Show-control gap-closing release for the WING vocal-FX / live-show workflow.
Nine new tools total (475 → **484**, verified by instantiating `MCPServer()`):
three MCP wrappers over new remote-script commands, plus six server-side
live-show OSC tools. Version and versioned install folder bumped to
`0.9.0` / `AbleBridgePlus_0_9_0` everywhere.

### Added
- `clear_arrangement_clip_envelopes(track_index, clip_index)` — clears every
  automation envelope on one **Arrangement** clip. `clear_all_clip_envelopes`
  resolved clips through `get_clip()` (Session slots only), so Arrangement
  clips were invisible and had to be deleted and recreated. This resolves the
  clip directly from `track.arrangement_clips` and reports how many envelopes
  existed before the clear.
- `create_named_locator(beat, name)` — moves the playhead to an absolute beat,
  creates a cue point via `song.set_or_delete_cue()`, then best-effort renames
  it. Live sometimes refuses control-surface renames, so the result reports
  `created` / `renamed` / `error` honestly rather than raising.
- `probe_midi_cc_envelope_surface(track_index, clip_index=0)` — read-only
  capability probe of a MIDI clip's envelope / CC / automation-target surface
  using `dir()` introspection only. Changes nothing; tells us whether Live 12
  exposes a CC-envelope LOM surface (existence still unproven).

### Changed
- Bumped the single-sourced release version to 0.9.0 in `pyproject.toml`,
  `MCP_Server/version.py`, `AbleBridgePlus/version.py` and doctor's
  `EXPECTED_SCRIPT_VERSION`; versioned install/docs folder is now
  `AbleBridgePlus_0_9_0`.
- Correction: the v0.8.0 note below referred to `set_arrangement_clip_envelope`;
  the tool that actually shipped is `set_arrangement_mixer_automation`.

- **Live-show OSC tools (new module `MCP_Server/tools/live_show_bridge.py`):**
  `set_external_param` (generic OSC/UDP write to any device, e.g. WING
  `192.168.1.3:2223`), `send_osc_macro` (batch of OSC messages),
  `send_transport_state` (one-shot play/tempo/beat/locator push),
  `show_level_watch` (broadband master-meter threshold → OSC warning; **not**
  true LUFS), `register_locator_macro` + `fire_locator_macro` (OSC macro bound
  to a locator name; fired explicitly — auto-fire on `jump_to_locator` is
  intentionally deferred because that tool lives in `tools/arrangement.py`).
  All are server-side and need no new LOM handler. Honest limitation notes are
  in each tool's docstring.

## [0.8.0] - 2026-09-28

Starts v0.8 "Collaboration" with the show-navigation layer, built and
live-verified against the real Videosync2 show set (Deepak Bajracharya
& The Rhythm Band — 18 tracks, 56 locators, arrangement-driven).

### Added
- **Show navigation** (6 tools, 462 → 468) — the AI can finally see and
  drive the arrangement locators that organize live shows:
  `list_arrangement_locators`, `jump_to_locator` (index or fuzzy song
  name), `jump_to_next_locator` / `jump_to_prev_locator`,
  `get_current_show_section` ("we're in Man Magan, N bars to SONG END"),
  and `rename_locator`. Fuzzy resolution handles your song-name style:
  exact match first, unique substring second, honest ambiguity errors.
- Read-only `probe_song_locator_surface` handler kept for future LOM
  surface checks.

### Fixed
- **Cue points arrive in creation order, not timeline order** — Live's
  `song.cue_points` Vector is unsorted (found live: a SONG END locator
  far ahead of the timeline sat at index 1). All locator handlers now
  sort by time, so indexes mean *show order*.

- **Videosync2 timeline automation** (4 tools, 468 → 474) — the bridge can
  now write mixer automation on arrangement clips, which is the control
  surface Videosync2 actually follows (track volume = layer visibility):
  `create_vsync_show_automation` (per-song host clips + baked fade
  envelopes), `clear_vsync_show_automation` (in-song range),
  `get_vsync_show_automation_state` (read-only audit), and
  `set_arrangement_mixer_automation` (generic primitive for any track).
  Arrangement automation was previously impossible — `create_clip_automation`
  only reached session clips, and every show set is arrangement-driven.
- Internal LOM API `_set_arrangement_mixer_automation` (handlers/
  vsync_automation.py): creates zero-length carrier clips and writes
  volume envelopes at exact beats — verified against Live 12.4.2.

### Verified live on the real show set
- 56/56 locators listed in show order; fuzzy jump to "Man Magan" landed
  the playhead at bar 1690 exactly; next-cue walk reported SONG END;
  rename works on Live 12.4.2 (tested + reverted in memory).

### Fixed — correctness & safety audit pass

A systematic audit of the transport, tool-dispatch, checkpoint and generative
layers turned up 20 shipped defects. All are pinned by
`tests/test_safety_regressions.py` (50 new tests, written to fail against the
old code). See the README's v0.8.0 section for the full narrative; the
highest-severity items:

- **`build_song_skeleton` renamed the user's first three tracks.**
  `get_all_tracks_info` returns `count`, not `track_count`, so
  `existing.get("track_count", 0)` was always `0` and the tool set tracks
  0/1/2 to Chords/Bass/Drums, then wrote chord clips into them. Both this and
  the copy in `producer.py` now use the index `create_midi_track` returns.
- **`checkpoints.restore()` could delete every track in the session.** A
  snapshot whose capture had failed looked identical to a snapshot of an empty
  set, so restore treated the whole set as extra and deleted it. Captures now
  carry a `valid` flag and restore refuses to delete from an unreadable one.
- **`restore()` never deleted clips or scenes** — `report["clips"]["deleted"]`
  was a dead counter — so a rollback of an emptied clip left it empty. Both
  dimensions are now restored.
- **`produce_idea_from_prompt` ran with no checkpoint at all**: its
  `from ...project_context import _checkpoints` referenced a symbol that does
  not exist, and the `ImportError` was swallowed into a non-fatal `errors`
  entry. It now uses the real store and fails loudly if the capture is
  incomplete.
- **`emergency_stop` / `panic_mute` / `panic_unmute` / `activate_backup_scene`
  never touched Ableton.** The module imported no connection; `panic_mute`
  reported "Muted 3 tracks" and muted nothing. They now drive Live, report
  per-item failures as `*_partial`, and `panic_unmute` restores each track's
  prior mute state instead of blanket-unmuting.
- **A JSON-RPC batch frame killed the stdio server process.**
  `json.loads` accepts any value, and `request.get('id')` ran outside the
  try/except, so `[{...}]`, `null` or `123` raised `AttributeError` out of the
  read loop. Now answered with `-32600`.
- **A tool timeout released the connection gate while the abandoned worker
  thread was still writing to Ableton**, so the agent's retry interleaved with
  the original call. `asyncio.shield` plus a done-callback now keeps the gate
  until the worker genuinely stops, and tells the caller not to retry.
- **The Ableton liveness probe set `settimeout(1.0)` and never reverted it**,
  so the next `sendall` inherited a 1-second deadline and could truncate large
  payloads — for commands that are deliberately never retried.
- **The change journal recorded empty arguments for every mutation**: it
  sliced `args[1:]` for positional dispatch while the dispatcher uses keywords.
- **`rollback(steps_back=0)` restored the oldest checkpoint** in the ring
  (`-abs(0) == 0`).
- **Bad tool arguments returned a successful result** containing a Python
  `TypeError`. Missing/unknown/mistyped arguments are now `-32602`.
- **`{"id": null}` got no response**, `ping` returned `-32601`, a `uriTemplate`
  descriptor sat in `resources/list` with no `uri`, and schema reconciliation
  discarded every `enum`/`default`/`minimum`/`maximum` (7 enums lost).
- **`state.py` printed to stdout**, which in stdio mode is the protocol
  channel — a corrupt cache file made clients declare the server broken.
- **`V7` built Gmaj7**, `quantize_to_scale` always snapped downward, drum swing
  missed the offbeats, two `bjorklund` implementations had drifted (E(5,8)
  came out as `10101011` instead of `10110110`), and
  `get_arrangement_overview` used the wrong bar length for non-4/4.

### Changed
- Version is single-sourced from `MCP_Server/version.py`; `initialize`
  negotiates `protocolVersion` instead of hardcoding it. The same process
  previously reported 0.3.0, 0.5.0 and 0.7.0.
- Mutation classification is now explicit: a structural-mutation set that gets
  a pre-mutation checkpoint, and a journal-only set for cheaper tools. 32
  mutating tools that matched no pattern are now covered.
- `create_checkpoint` refuses to replace an existing name unless
  `overwrite=True`, so a restore point cannot silently move.
- `doctor`'s M4L check can now fail, and the tool it recommends
  (`refresh_browser_cache`) is actually registered under that name.

## [0.7.1] - 2026-09-18

Closes v0.7 "Ears v2": downbeat-aware BPM refinement is live, and the
end-to-end test exposed (and fixed) two bugs that had silently crippled
`analyze_audio_key_bpm` since v0.5.

### Added
- **Downbeat-aware BPM refinement** (`MCP_Server/downbeat.py`) — snaps the
  raw autocorrelation tempo (±1.5% error) to exact musical values by scoring
  onset energy on the beat/half/quarter grid across musical tempi. Prefers a
  musical tempo within ~25 cents of the raw estimate, then falls back to
  phase-sharpness tie-breaking; non-musical audio (sustained tones, silence)
  is honestly left unrefined. Verified live: a real Core Library groove's
  89.9 estimate snaps to 90.0 (1.9 cents); synthetic clicks at 121.6 snap to
  120.0. `analyze_audio_key_bpm` now also reports `bpm_dsp_estimate`,
  `bpm_refinement`, and a `bpm_note` when DSP disagrees with warp metadata —
  warp stays authoritative instead of being silently hidden.
- **Warp-metadata BPM for Live 12.4.2** — `bpm_from_warp_metadata` was dead
  on this Live version (no `clip.sample`); it is now derived from the clip's
  beat length over the file's true sample-count duration.
- Regression test for the near-tie snap (89.9 → 90.0) and the suite now
  covers 108 checks.

### Fixed
- **`analyze_audio_key_bpm` rejected every audio clip** — it gated on an
  `is_audio` field that `get_clip_info` never returned (only
  `is_midi_clip`), so the key/BPM tool always errored with "not an audio
  clip". `get_clip_info` now reports `is_audio` explicitly. Found on the
  very first live verification of the refinement engine.

### Changed
- `SCRIPT_VERSION` / `EXPECTED_SCRIPT_VERSION` bumped together to 0.7.1
  (a remote handler changed — doctor catches drift).

## [0.5.3] - 2026-09-17

Patch release hardening the tool layer against Live-API reality: three
handlers assumed properties were writable that Live 12.4.2 exposes as
read-only. Every fix was verified live against a running set.

### Fixed
- **`set_clip_slot_properties` no longer crashes on slot color** —
  `ClipSlot.color_index` has no setter in Live 12.4.2; the tool now returns a
  clear error pointing to `set_clip_color` instead of an internal error.
  `has_stop_button` handling verified working.
- **`move_arrangement_clip` actually works now** — it tried to set
  `Clip.start_time` (read-only). It now snapshots the clip's settable
  properties, duplicates it at the new position, deletes the original, and
  restores the snapshot — name, color, and other properties survive the move
  (verified live: named colored clip moved 32 → 48 beats intact).
- **`set_clip_start_time` gives an honest answer** — session clips are
  definitionally at start_time 0 and arrangement clips cannot be moved via a
  setter, so the tool now explains that and routes to `move_arrangement_clip`.
  The property snapshot also guards `.gain` on MIDI clips (reads raise).

### Changed
- Release workflow can now cut releases from a release branch: the Codeberg
  mirror push pushes the tag first and tolerates a master fast-forward miss
  (patch releases carved from master with unreleased feature work).

## [0.7.0] - 2026-09-17

v0.7 "Ears v2": the AI can now describe HOW things sound, not just what
key they're in — and put loudness numbers on it. 457 → 462 tools (468 by v0.8.0).

### Added
- **Pure-Python FFT spectral engine** (`MCP_Server/spectral.py`) — iterative
  radix-2 Cooley–Tukey FFT (verified against a naive DFT), Hann windowing,
  frame-averaged features, no numpy dependency: spectral centroid (brightness),
  roll-off (85% energy point), flatness (0 = pure tone, 1 = white noise),
  zero-crossing rate, 6-band balance (relative dB), peak frequency and a
  loudness snapshot.
- **`analyze_clip_timbre`** — full timbre fingerprint of an audio clip in the
  set, with warp metadata for context ("dark sub-heavy bass", "bright airy
  hat" — numbers instead of adjectives).
- **`analyze_sample_timbre`** — the same fingerprint for any wav/aiff on disk
  (candidate samples, stems, renders).
- **`compare_timbre`** — sample vs clip: cosine similarity over the band shape
  (scale-invariant), centroid/flatness deltas, largest band gap, and
  plain-language verdict hints for the layering/blending question.
- **LUFS loudness engine** (`MCP_Server/loudness.py`) — mono ITU-R BS.1770-4
  approximation in pure Python: K-weighting biquads designed per sample rate
  (pyloudnorm-style), 400 ms gated blocks with 100 ms hop, absolute + relative
  gates. Reports integrated/momentary LUFS, loudness range, and a
  gain-to-target hint (streaming −14 LUFS).
- **`measure_clip_loudness`** — integrated LUFS for one audio clip in the set,
  with clip context and the gain-to-target hint.
- **`audit_mix_loudness`** — the "who will jump out" report: measures the first
  audio clip of every track and classifies the set against its median —
  jumping out (≥ +3 dB), buried (≤ −6 dB), balanced — with per-track skip
  reporting. Median-based so one screaming clip can't skew the reference.
  Verified live: two clips engineered ~10 dB apart flagged exactly as designed.
- **Stem-export spike verdict** — not feasible via Control Surface on 12.4.2
  (no LOM export trigger; export hotkey doesn't open a tracked dialog; native
  menus block the bridge's own thread). Feasible alternative documented:
  guided stem export; Extensions SDK revisit queued for v0.8.
  New read-only `get_export_capabilities` probe handler.

### Fixed
- **`get_clip_file_path` returned None on Live 12.4.2** — the handler read
  `clip.sample.file_path`, but this Live version has no `Clip.sample`
  attribute; the path lives on `Clip.file_path` directly. The handler now tries
  `clip.file_path` first with the old path as a fallback. This had **silently
  disabled the file-DSP half of `analyze_audio_key_bpm` since v0.5** (warp
  metadata still worked, so the regression went unnoticed). Verified live:
  a browser-loaded sample analyzes at its exact 100 Hz tone (flatness 0.0) and
  self-compares at similarity 1.0 through the full
  browser → clip → path → DSP stack.
- **Sample reader couldn't decode WAVE_FORMAT_EXTENSIBLE wav files** —
  stdlib `wave` refuses format tag 0xFFFE, which modern sample packs use
  widely; found when the spectral engine failed on 86 of 3,015 real Core
  Library samples during a layering study. Added a minimal RIFF chunk parser
  for the extensible container (16/24/32-bit PCM subformat) plus IEEE float32
  decoding with proper stereo-to-mono mixing. All DSP tools (timbre, key/BPM,
  LUFS) benefit automatically.

### Changed
- `SCRIPT_VERSION` / `EXPECTED_SCRIPT_VERSION` bumped together to 0.7.0
  (a remote handler changed — doctor catches drift).

## [0.6.1] - 2026-09-17

Completes the v0.6 "Full Circle" roadmap: the MCP server now serves all
three surfaces (tools, resources, prompts), and mix matching goes whole-mix.
455 → 457 tools.

### Added
- **MCP resources** — clients can read live session state via `resources/read`
  without burning tool calls: `ableton://session/summary` (compact set overview),
  `ableton://track/{index}` (full track detail + meters), `ableton://journal`
  (last 50 mutations), `ableton://checkpoints`, `ableton://memory`. Wired through
  the custom TCP transport (`_handle_list_resources` / `_handle_read_resource`);
  errors return proper JSON-RPC codes (unknown URI → −32602).
- **MCP prompts** — four reusable expert workflows served via `prompts/list` and
  `prompts/get`, each self-hydrating with the current session snapshot when Live
  is connected: `mix-review`, `song-doctor`, `arrange-my-ideas`,
  `match-my-reference`.
- **`analyze_reference_mix`** — server-side DSP fingerprint of a reference audio
  file: 6-band tonal balance (dB relative to the loudest band), loudness profile
  (RMS/peak/crest), key and BPM estimates. Reuses the audio_intelligence DSP core.
- **`match_reference_mix`** — whole-mix comparison: analyzes the reference, then
  samples Live's master output meters during playback and reports loudness/crest
  gaps with concrete rollback-safe fix candidates. Meters are linear in Live's
  API — converted to dBFS with a −70 dB floor; refuses to report on a silent
  master instead of producing garbage numbers.
- **`get_master_meters`** remote-script handler — snapshots the master track's
  output meters (needed by the tools above).

### Fixed
- `analyze_reference_mix` now rejects nonexistent paths with a clear error
  instead of leaking `FileNotFoundError`.

### Changed
- `SCRIPT_VERSION` / `EXPECTED_SCRIPT_VERSION` bumped together to 0.6.1
  (a remote handler was added — doctor catches drift).

## [0.6.0] - 2026-09-17

### Added
- **Undo-safety layer (v0.6 theme 1)** — the AI can now act freely and be fully undone:
  - **Automatic checkpoints** — every mutating tool call snapshots the set *before*
    its side effects (hooked in the same choke point as the change journal).
    Best-effort and deduplicated: never fires without a live connection, never on
    replay/CI runs, never blocks the tool, never leaves a checkpoint behind on failure.
  - **`rollback(steps_back=1)`** — one call restores the last (or Nth-last) automatic
    checkpoint; the report shows tempo/track/clip repairs and the triggering tool.
  - **`safe_experiment(name, steps)`** — run a sequence of tools under protection:
    on failure the set auto-rolls-back and the report shows what was attempted.
  - **`restore_checkpoint(name)`** — revert to a named checkpoint (the previously
    documented-but-missing tool now really exists); restores tempo, scene names,
    track names/types/mixer/color, and which clip slots hold clips.
  - **`list_checkpoints` / `delete_checkpoint`** — inspect and manage both layers
    (20-entry auto ring, up to 50 persistent named checkpoints).
- **Persistent named checkpoints** — stored at `~/.ableton-bridge/checkpoints.json`,
  hydrated at server startup so checkpoints survive MCP server restarts.
- **Deeper snapshots** — capture now includes scene names and per-slot clip presence
  (name/length); `checkpoint_diff` reports added/removed/renamed tracks, mixer and
  clip changes, and scene changes.
- **Unified checkpoint store** — the context engine's `create_checkpoint` /
  `checkpoint_diff` now use the same persistent store as the undo-safety tools
  (previously a separate in-memory dict invisible to `restore_checkpoint`).
- Tool count: 450 → **455**.

### Changed
- `create_checkpoint` snapshots are deeper (scenes + clips) and persist across restarts.
- `checkpoint_diff` reports clip and scene changes in addition to track/mixer changes.

### Tests
- New offline replay suite `tests/test_checkpoints.py` (8 tests): capture/restore
  round-trip, diff semantics, auto-ring pruning, persistence round-trip, named-limit
  pruning, auto-checkpoint hook behavior (fires on mutation, skips reads/failures),
  and safe-experiment rollback.

## [0.5.2] - 2026-09-17

Patch release fixing a startup inefficiency found during post-release verification.

### Fixed
- **Browser cache is now loaded from disk at startup** — `populate_browser_cache` wrote every scan to `~/.ableton-bridge/browser_cache.json.gz` but nothing ever called `load_browser_cache_from_disk`, so each new process (MCP server, OpenCode session, test run) started with an empty cache. Consequences of the old behavior:
  - `search_browser` and `load_instrument_or_effect` name resolution unavailable until a full ~70-second rescan
  - the `doctor` tool flagged `browser_cache: empty` even when a perfectly fresh disk cache existed
  - every MCP client restart paid the rescan cost again

### Added
- **Startup hydration** — server init now loads the disk cache when present and fresh (max age 7 days, unchanged), logging `Browser cache hydrated from disk`. Verified: fresh process reports 4502 items instantly, doctor reports `healthy` with `browser_cache: 4502 items`.

### Also in this cycle
- **Release pipeline hardening** — the release workflow's trailer-append step hit a GitHub API propagation race (404 immediately after release creation); it now retries for up to 60 seconds.

**Upgrade note:** the only behavioral change is MCP-side, but the control-surface script's version marker moves to 0.5.2 as well. Reinstall (`install.bat` / `install.sh`) and restart Ableton once so the `doctor` tool reports clean alignment.

## [0.5.1] - 2026-09-17

Hardening release: a full tool-by-tool bug hunt against live Ableton Live 12.4.2 surfaced and fixed seven real bridge bugs, including a connection-killer.

### Fixed
- **Socket layer hardening** — Live objects (Groove instances, enums) leaking into tool results crashed `json.dumps`, which **disconnected the client mid-session**. Every response is now sanitized through a JSON fallback converter (enum `.value` unwrapping, bytes/set handling, object-name placeholders), so one rogue value can never tear down a session again
- **`get_clip_properties` no longer crashes** — groove is reported by name (`clip.groove` is a live Groove object, not a string), enum properties are unwrapped to plain values
- **`set_clip_properties` groove by name** — resolves a groove name against the song's groove pool with a helpful "available grooves" error instead of raising a raw TypeError; validates signature numerator/denominator
- **`clip_to_grid` / `grid_to_clip` unblocked** — they imported a `MCP_Server.grid_notation` module that never existed. New module renders drum grids (`KK|o---o---|`) and melodic grids (`G4|----o---|`) with velocity characters (X/x/O/o/*) and round-trip parsing (verified)
- **`get_track_delay` / `set_track_delay`** — Live 12.4.2's Python API does not expose `MixerDevice.track_delay` (confirmed via Live's Log.txt); both tools now feature-detect and return a clear limitation message instead of "Internal error"
- **Error messages no longer masked** — 12 capability checks ("Device is not a Drum Rack", "Track is not a group track", "Clip is not a MIDI clip", ...) raised `TypeError`, which the dispatcher hid behind "Invalid parameter type". They now raise `ValueError`, so the real message reaches the agent
- **`set_clip_start_time`** — clear Live 12.2+ requirement message, rejects negative times; **`set_clip_slot_properties`** — validates color_index range
- **`get_session_info` now reports `scene_count`** — song-builder scripts were appending duplicate scenes on every run because they couldn't count scenes (commit a963a82)

### Added
- **`get_track_devices` MCP tool** — agents can finally inspect which instruments/effects are loaded on a track; it was referenced in docs but never registered (commit 7242084)
- **`load_instrument_or_effect` MCP tool** — same story: documented everywhere, registered nowhere. Now registered with browser-cache name resolution (commit a857875). Tool count: 448 → 450
- **Test harness refresh** — 16 stale `SAFE_ARGS` entries updated to current parameter names, eliminating false "unexpected keyword argument" failures

### Verified live (Ableton Live 12.4.2 Suite)
- 450 tools registered; quick sweep passes with only intentional validation errors remaining
- Connection survives property probes that previously reset it
- `get_clip_properties` returns groove names on real clips; grid notation round-trips

**Upgrade note:** the control-surface script changed — reinstall (or run `install.bat`/`install.sh`) and restart Ableton once. The `doctor` tool will confirm script version 0.5.1.

## [0.5.0] - 2026-09-15

### Added — Audio Intelligence ("Ears")
- `analyze_audio_key_bpm` — key + BPM detection of audio samples: Live warp metadata plus server-side DSP (Goertzel chroma with Krumhansl-Schmuckler profiles, onset autocorrelation for tempo). The AI can now *hear* the key it's writing in
- `audio_clip_to_midi` — one-call Live 12 audio->MIDI (melody/harmony/drums) with a report of where the MIDI landed
- `find_mix_clashes` — heuristic frequency/mask clash finder across tracks with suggestions
- `hum_to_clip` — capture what you just played, quantize it, and add chord pads in-key

### Added — Producer Pipeline
- `produce_idea_from_prompt` — one sentence to a playable demo: parses BPM/key/genre, sets tempo, builds skeleton scenes, writes chord/bass/drum/lead clips per scene, checkpoints first, fault-tolerant at every step
- `smart_freeze` — CPU guardian: ranks tracks by device load and playing state, freezes the heaviest (dry-run supported)
- `match_reference_track` — copy a reference track's pan/volume/send levels/device on-off pattern onto a target

### Added — Studio Memory (Taste & Accountability)
- `remember_preference` / `recall_preferences` / `forget_preference` — persistent taste across sessions (~/.ablebridge/memory.json), with session-start suggestions
- Automatic **change journal** — every mutating tool call is recorded to ~/.ablebridge/journal.jsonl; `get_change_journal` answers "what did the AI change?"; `clear_change_journal` resets

### Added — Platform
- **Replay-based CI tests** (tests/test_replay.py): the full tool layer runs against recorded responses — no Ableton needed in CI
- **Web dashboard now starts in TCP mode** with a live `/api/session` endpoint (tempo, transport, per-track levels)
- Claude Desktop setup guide (docs/CLAUDE_DESKTOP.md)
- Remote script: `get_clip_file_path`, `get_track_sends` (read-only) and a SCRIPT_VERSION marker the doctor uses for drift detection

### Fixed
- `produce_idea_from_prompt` called the skeleton tool as a remote handler (wrong layer) — skeleton logic now runs against the live connection
- Note format in the producer lead melody used "start" instead of "start_time"
- Duplicate demo tracks: skeleton now matches the newest MIDI track by name and verifies it accepts MIDI clips
- `get_track_meters` called with an invalid index -1 by smart_freeze

### Verified live
- 448 tools registered; sweep 260 OK, 0 exceptions, 0 timeouts; 37/37 tests
- Key/BPM DSP: A-minor triad -> "A minor" (conf 0.68), 120 BPM clicks -> 121.6
- Full producer pipeline ran against the live set: 7/7 steps, 0 errors, scenes + clips + lead hook created
- Journal, preferences, doctor (version-drift check working), smart_freeze, mix clashes all verified

**Upgrade note:** the remote script changed — reinstall and restart Ableton once; the doctor will confirm version 0.5.0.

## [0.4.0] - 2026-09-15

### Added — AI Music Toolkit
- `generate_clip_from_prompt` — "4-bar acid bassline in F# minor" becomes a real MIDI clip in one call (style presets: acid bass, chords, arp, melody, pluck)
- `build_chord_progression` — genre-aware progressions (pop, jazz, edm, blues, epic) with optional sevenths, auto voice-leading
- `build_bassline_for_progression` — bassline following a chord degree pattern (styles: roots, octave, walking, 808)
- `generate_advanced_drum_pattern` — house/techno/trap/dnb/rock/pop/lofi templates with fills and humanization
- `build_song_skeleton` — "intro 4, verse 8, chorus 8" builds named, colored scenes + clips, ready to produce

### Added — Project Context Engine
- `get_project_context` — the whole session map (tracks, devices, clips, routing, key) in one compact call instead of 20 small ones
- `get_clip_context` — clip name, length, key scale, and note summary in one call
- `create_checkpoint` / `list_checkpoints` / `diff_checkpoint` / `restore_checkpoint` — snapshot the session structure before experimenting, diff after, restore if unwanted

### Added — Doctor & Monitoring
- `doctor` — one-call diagnosis: connection health, control-surface script version drift, port conflicts, browser-cache staleness, with plain-language fixes
- `session_integrity_report` — empty routings, clips on muted tracks, missing devices and other real-world gotchas
- `watch_session` — lightweight monitor of tempo, playing position, CPU, and clip levels the AI can poll

### Added — Show Autopilot
- `start_show_autopilot` / `stop_show_autopilot` / `autopilot_status` — hands-free timed scene sequencing for live sets: fire a scene, auto-advance after N bars (follows live tempo), per-step tempo changes, loop the whole sequence forever or N times

### Fixed
- Autopilot's invalid-JSON error message crashed itself via a str.format brace collision with the JSON example in the message
- `build_song_skeleton` missing json import
- `analyze_arrangement_*` burned ~10s per call probing a silent Max for Live bridge; now probes with a 0.75s timeout (also available to all tools via `m4l.ping(timeout=...)`)
- Test harness: setup phase creates a real MIDI clip on a dynamically discovered track; generators and destructive tools excluded from sweeps; M4L-only tools (need a running Max device) validated separately

### Verified live
- 436 tools registered; sweep 211 -> 224 OK, 0 exceptions, 0 timeouts
- Music generators wrote a real F# minor acid bassline (30 notes) and chord progression into a live Ableton 12 session
- Doctor correctly flagged version drift, port status, and a stale browser cache; autopilot fired scenes and shut down cleanly against the live set

## [0.3.4] - 2026-09-15

### Fixed (critical for MCP clients)
- **JSON-RPC envelope bug**: responses were missing the required `"result"` wrapper, so OpenCode and other strict MCP clients timed out on connect. Both stdio and TCP transports now emit spec-compliant envelopes
- **Instant handshake**: stdio no longer pre-connects to Ableton/M4L before serving — the MCP handshake answers in <1s and Ableton connects lazily on first tool use
- `create_midi_track(-1)` (append at end) crashed on a validation signature mismatch — fixed

### Added
- `mcp_stdio_launcher.py` — absolute-path entry point recommended for MCP client configs (see docs/OPENCODE.md); supports `ABLEBRIDGE_TRACE=1` file tracing for spawn debugging

### Verified end-to-end
- `opencode mcp list` -> `ablebridge connected`
- Chat-driven control of a live Ableton 12 session: session info reads and a MIDI track created from a chat prompt

## [0.3.2] - 2026-09-15

### Renamed
- **Remote script folder is now `AbleBridgePlus`** — this is the name shown in Ableton's Preferences → Link/Tempo/MIDI → Control Surface list (was "AbleBridgePlus")
- Python package renamed to `AbleBridgePlus`; console command `AbleBridgePlus`
- Persistent data directory moved from `~/.AbleBridgePlus` to `~/.ablebridge`
- Installer now removes the legacy `AbleBridgePlus` folder automatically
- Brand string **AbleBridgePlus** is kept in display messages and the dashboard title

### Note
- After upgrading, restart Ableton once and select **AbleBridgePlus** as the control surface (the old entry no longer exists once the old folder is removed)

## [0.3.1] - 2026-09-15

### Added
- **MCP transports** — AI clients can now actually connect:
  - `stdio` (default): newline-delimited JSON-RPC on stdin/stdout for OpenCode, Claude Desktop, and any MCP client
  - `tcp`: per-connection JSON-RPC on `127.0.0.1:9891` for the dashboard and multiple local clients
  - `python -m MCP_Server.server --transport stdio|tcp --tcp-port N`
- `get_browser_cache_status` tool to monitor background browser scans

### Fixed
- **Every tool now advertises its real parameters**: input schemas are derived from function signatures (the source of truth), with hand-written param descriptions merged in — fixes 167 tools that clients could not call correctly
- **Connection stability**: handler-level errors no longer tear down the shared Ableton socket (introduced `CommandError`), eliminating cascading "Could not connect" failures after any error
- **Browser cache refresh no longer blocks**: `refresh_browser_cache` runs the scan in a background thread and returns immediately (was a multi-minute synchronous block)
- **Duplicate tool names**: `start/stop_song_timer` and `get_song_timings` existed twice (show clock vs performance analytics) and silently overwrote each other; analytics variants renamed to `start/stop_performance_timer` and `get_performance_timings`
- `get_arrangement_suggestions` accepts sections as strings or dicts (crashed on strings)
- Added missing `psutil` dependency (`get_memory_usage` crashed without it)
- Remote script: fixed absolute imports that prevented the control surface from loading under its installed folder name (`AbleBridgePlus`)

### Improved
- Systematic test sweep against live Ableton: **154 → 211 tools passing, 0 exceptions, 0 timeouts** (421 tools registered)
- Test harness creates a real MIDI clip (on a dynamically discovered MIDI track) so clip tools exercise real content

## [0.3.0] - 2026-09-14

### Changed
- **Renamed project** from "Enhanced AbletonBridge" to "AbleBridgePlus"
  - Updated all references across codebase
  - Cleaner, more memorable name

### Added
- **Live Show Control** (15 tools)
  - Show clock & timer
  - Emergency stop / panic mute
  - Backup scene activation
  - Scene macros
- **Performance Analytics** (12 tools)
  - Session & track statistics
  - Mix history tracking
  - CPU/memory history
- **Session Management** (10 tools)
  - Auto-backup & restore
  - Session comparison
- **Audio/MIDI Presets** (12 tools)
  - Reverb, delay, compressor, EQ presets
  - Arpeggiator & chord presets
- **Video/Lighting** (10 tools)
  - Video effect presets
  - DMX lighting control
- **AI Enhancement** (8 tools)
  - Genre-based mixing suggestions
  - Auto gain staging
- **Advanced Show Control** (8 tools)
  - Scene macros
  - Backup presets

## [0.3.0] - 2026-09-14

### Added
- **Full core toolset port** from original AbletonBridge (293 new-style tools)
  - Clips (56), Session (51), M4L Bridge (40), Tracks (29), Snapshots (19)
  - Creative (17), Arrangement (17), Mixer (13), Browser (12), Automation (12)
  - Workflows (10), Scenes (10), MIDI CC (5), Grid (2)
- **Live Show Control categories** (from the 75-tool roadmap)
  - Emergency control (5): `emergency_stop`, `panic_mute`, `panic_unmute`, `activate_backup_scene`, `get_emergency_status`
  - Performance analytics (10): session/track stats, trends, peak/average levels, export report
  - Session backup (4): `backup_session`, `restore_session`, `list_backups`, `delete_backup`
  - Audio presets (14): reverb, delay, compressor, EQ save/load
  - Video/Lighting (10): video presets, transitions, DMX channel control, lighting scenes
  - AI enhancement (5): genre suggestions, auto gain staging, mix optimization, sound design help
  - Scene macros (4): create/fire/delete/list scene macros
  - Backup presets (4): save/load/activate backup presets
- **Browser cache** — BFS scan of Ableton's browser tree, disk cache (gzip), instant search, URI resolution for samples/devices
- **Robust connection layer** — sync TCP with newline-delimited JSON, automatic retry/reconnect, command delay tiers, per-command timeouts
- **Shared module-level state** (`MCP_Server.state`) — connections, stores, browser cache, M4L ping cache
- **Tests** — 29 validation tests (all passing)

### Changed
- Tool registration now supports both `register_tools(mcp)` modules and `@tool()` decorators via a FastMCP-compatible adapter
- `requires-python` >= 3.10 (mcp package requirement)
- `mcp<2` pinned (v1 API — FastMCP import)
- Server now registers **417 tools** (verified via `tools/list`)

### Fixed
- Server failed to boot: missing connection accessors, validation aliases, browser cache functions, state attributes, command tables
- `tool()` decorator rejected `inputSchema` keyword
- `get_m4l_status` missing from dashboard
- `_m4l_batch_set_params` missing from devices

---

## [0.2.1] - 2026-09-14

### Fixed
- **Remote Script loading in Ableton Live 12.4.1**
  - Renamed class from `AbletonBridge` to `AbleBridgePlus` to avoid conflict with original
  - Fixed Unicode encoding corruption in `__init__.py` (em-dash mojibake `â??` → ASCII `-`)
  - Added missing `_helpers.py` handler module
  - Installation now works from User Library: `Documents/Ableton/User Library/Remote Scripts/AbleBridgePlus`

### Changed
- Log messages now show "AbleBridgePlus" instead of "AbletonBridge"
- `create_instance()` returns `AbleBridgePlus` instance

## [0.2.0] - 2026-09-13

### Added
- **MIDI CC Plugin Control** (PR #8 from original AbletonBridge)
  - 5 new tools: `set_plugin_parameter_cc`, `get_cc_map`, `list_cc_maps`, `assign_cc_channel`, `send_raw_cc`
  - 100 MIDI CC maps: 45 Arturia V Collection + 55 NI Komplete Collector's Edition
  - Files: `MCP_Server/tools/midi_cc.py`, `midi_cc/*.json`
- **track_type Support** (PR #14 from original AbletonBridge)
  - Load devices onto master and return tracks via `load_instrument_or_effect(track_type="master")`
  - Files: `MCP_Server/tools/devices.py`, `AbletonBridge_Remote_Script/handlers/browser.py`
- **Extensions SDK Bridge** (PR #11 from original AbletonBridge)
  - Third parameter transport tier (M4L → _Framework → SDK)
  - Requires Live 12.4.5+ Suite + Node.js
  - Files: `MCP_Server/connections/extensions_sdk.py`
- **Show Clock Tool**
  - Show timer and clock display
  - Files: `MCP_Server/tools/show_clock.py`
- **Tests**
  - Validation tests
  - Files: `tests/test_validation.py`
- **Examples**
  - Usage examples
  - Files: `examples/README.md`
- **M4L Device README**
  - Files: `M4L_Device/README.md`
- **Release Infrastructure**
  - GitHub Actions release workflow
  - Windows installer (`release/install.bat`)
  - macOS/Linux installer (`release/install.sh`)
  - Python package config (`pyproject.toml`)
  - Files: `.github/workflows/release.yml`, `release/*`

### Changed
- Updated README with 450+ tool count
- Updated comparison table with new features
- Moved Roadmap section up in README
- Moved Quick Install section down in README
- Description now says "MCP bridge connecting AI/LLM tools to Ableton Live"
- Author changed to "Sajan Maharjan"
- Wording changed to "Inspiration from AbletonBridge by hidingwill"

### Fixed
- CS-80 Brilliance CC collision (CC 23 → CC 81) in Arturia V Collection maps
- Device iteration in `_get_plugin_name_from_track()` now iterates all devices

## [0.1.0] - 2026-09-13

### Added
- Core MCP Server architecture (from AbletonBridge)
- TCP connection to Ableton Remote Script
- UDP connection for real-time updates
- M4L Bridge integration
- Basic tool set (tracks, clips, devices, mixer, browser)

### Enhanced
- Routing channels exposure in `get_track_routing`
- Added `available_input_routing_channels` to response
- Added `available_output_routing_channels` to response

### Added (New Tools)
- MIDI mapping tools (get, create, delete, save/load)
- Plugin management tools (scan, list, configure, presets)
- Video routing tools for Videosync2
- Setlist management tools for AbleSet
- Performance monitoring tools (CPU, memory, latency)
- Quick presets tools for live shows
- AI integration tools (snapshots, suggestions)
- Audio analysis tools (spectrum, levels, chords)
- Template system tools
- Advanced routing tools (side-chain, multi-output)
- Automation enhancement tools

## [0.0.1] - 2026-09-13

### Added
- Project planning and documentation
- Feature roadmap
- Memory file for project tracking

---

## Version History

- **0.2.0** — Added MIDI CC maps, track_type support, Extensions SDK, show clock, tests, release infrastructure
- **0.1.0** — First working release with core features and 10 enhanced tool categories
- **0.0.1** — Initial planning and documentation

## Upgrade Guide

### From 0.1.0 to 0.2.0
1. Pull latest changes: `git pull origin master`
2. Run `uv sync` to update dependencies
3. Install MIDI CC dependencies: `pip install mido python-rtmidi`
4. Copy updated Remote Script to Ableton
5. Restart Ableton Live
6. Restart MCP Server

### From 0.0.1 to 0.1.0
1. Pull latest changes
2. Run `uv sync` to update dependencies
3. Copy Remote Script to Ableton
4. Restart Ableton Live
5. Restart MCP Server

## Known Issues

- Grouping tracks requires manual UI interaction (Ableton limitation)
- Some VST/AU plugins may not expose all parameters
- M4L Bridge requires Max for Live to be installed
- Extensions SDK requires Live 12.4.5+ Suite + Node.js
- MIDI CC maps may not cover all plugin parameters

## Future Plans

- LIA plugin integration (when available)
- TouchDesigner integration
- Automated show control
- Multi-DAW support
- Advanced AI features
- 75+ new tools (see docs/NEW-FEATURES-PLAN.md)
