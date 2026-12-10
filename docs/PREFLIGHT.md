# Show preflight: is this set safe to play tonight?

`doctor` asks whether the **bridge** is healthy. `show_preflight` asks whether
the **Live Set** is healthy. It is the check to run before doors — or mid-show
when something sounds wrong — because it is strictly read-only: it only sends
`get_session_info`, `get_all_tracks_info`, `get_playing_clips`,
`get_track_routing` and `get_track_info`, and never moves a fader, fires a
clip, or writes to the set.

## Usage

```
show_preflight
```

No arguments. JSON back, every check has its own verdict:

```json
{
  "tool": "show_preflight",
  "read_only": true,
  "status": "warn",
  "summary": "8 checks: 6 pass, 2 warn, 0 fail",
  "counts": {"pass": 6, "warn": 2, "fail": 0},
  "checks": [
    {"name": "output_routing", "status": "warn",
     "detail": "Percussions: no output routing"},
    ...
  ]
}
```

Overall `status` is the worst individual verdict: any `fail` makes the report
`fail`, otherwise any `warn` makes it `warn`, otherwise `pass`.

## Checks

| Check | What it looks for | Worst status |
|---|---|---|
| `session_data` | Did the read pass actually reach Ableton? Partial reads degrade here instead of aborting. | `fail` (nothing read) |
| `group_track_devices` | Devices on group/bus tracks — they process the summed child signal, so an eq/limiter there is easy to forget. | `warn` |
| `output_routing` | Tracks with no output, and tracks still routed to a target Live no longer offers (renamed group, unplugged interface). Silent MIDI/control tracks are listed but not flagged. | `fail` (stale target) |
| `mute_solo_state` | Clips playing on muted tracks, and tracks that are soloed *and* muted. | `warn` |
| `external_integrations` | Lists the external endpoints the track names declare: `[ip:port]`, OSC, VSync/Videosync, AbleSet, TouchDesigner/NDI/Resolume, MIDI CC/queue tracks. | `pass` (informational) |
| `browser_cache` | Browser/device cache empty or older than 6 h (read from server state, no Ableton round trip). | `warn` |
| `version_consistency` | `pyproject.toml` vs `MCP_Server/version.py` vs `AbleBridgePlus/version.py`. | `warn` |
| `session_content` | At least one track holding session clips, plus the scene count. | `fail` (no tracks) |

## Design notes

- **Checks are independent.** Each runs inside its own guard; a check that
  raises is reported as `{"status": "fail", "detail": "check crashed: ..."}`
  and the other checks still run. A partial answers beats a stack trace when
  the band is waiting.
- **Read-only by construction.** `_READ_COMMANDS` is an allow-list that
  `_collect_session` enforces, and the unit tests assert the fake Ableton only
  ever sees commands from that set.
- **Channel-level routing is not verified.** Live exposes
  `available_output_routing_channels` to the remote script but there is no
  read-only command for it yet, so a valid `Ext. Out` pair on a *different*
  audio device cannot be detected here.
- **Two round trips per non-group track** (routing + clip slots). On the house
  set (~50 tracks) expect well under a second; it is not a per-beat monitor.

Tests: `tests/test_preflight.py` (mocked — no Ableton required).
