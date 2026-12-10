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
| `external_integrations` | Lists the external endpoints the track names declare: `[ip:port]`, OSC, VSync/Videosync, AbleSet, TouchDesigner/NDI/Resolume, MIDI CC/queue tracks. Informational only — it never probes. | `pass` (informational) |
| `endpoint_reachability` | **Actively probes** each `host:port` declared in a track name (`[ip:port]` or an unambiguous bare `host:port`), deduplicated. Short per-probe timeout, hard cap on probe count and total time. `unreachable` => `warn`; `unknown` (e.g. a silent UDP service) never affects the verdict. | `warn` (unreachable) |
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

### Active endpoint probing (and what it can honestly prove)

`external_integrations` only *lists* what the track names declare. That is a
wish, not a fact: in one real session `[192.168.1.3:2223]` was patched into a
track name while nothing was listening, and the audit still said `pass`.
`endpoint_reachability` exists to catch exactly that.

- **Parsing.** `[host:port]` anywhere in a track name, plus bare `host:port`
  when the host is an IPv4 literal or a dotted hostname (so `DELAY 1:2` and
  `MIDI CC:3` are not mistaken for endpoints). `localhost` is accepted only in
  the bracketed form. Duplicates across tracks are probed once.
- **Transport.** OSC speaks UDP, and a UDP-only service never accepts a TCP
  connection. The probe therefore tries a TCP connect first — a success proves
  something accepts connections on that port — and, when that fails, sends one
  tiny OSC `/ping` datagram on a *connected* UDP socket. The connected socket
  turns an ICMP unreachable into `ECONNREFUSED`/`EPIPE`, which is real evidence
  that nothing is listening. It sends no other traffic.
- **Honest verdicts.** `reachable` = TCP accepted or a UDP reply arrived.
  Everything else is classified by *what the error means*, not by whether a
  packet came back:

  | Evidence | Verdict |
  |---|---|
  | TCP connect accepted, or UDP reply | `reachable` |
  | `ConnectionRefusedError` / `ECONNREFUSED` (61) | `unreachable` |
  | `EHOSTUNREACH` (65) — no route to that host | `unreachable` |
  | `ENETUNREACH` (51) — no route to that network | `unreachable` |
  | `EPIPE` (32) on a connected UDP socket | `unreachable` |
  | `socket.timeout` / `ETIMEDOUT` / `EAGAIN` / `EINPROGRESS` | `unknown` |
  | `gaierror` / DNS failure | `unknown` |
  | permission error (`EACCES`/`EPERM`) | `unknown` |
  | anything unrecognised | `unknown` |

  `EHOSTUNREACH`/`ENETUNREACH` are positive evidence that the address is not
  on this network *right now* — exactly the warning an operator needs before
  doors, and not the same thing as a device that is merely quiet.
  `EPIPE` on a *connected* UDP socket means the kernel already received an
  ICMP unreachable for an earlier datagram, so the path is known dead. A
  timeout is deliberately **not** evidence: a healthy OSC service is allowed
  to ignore `/ping`, and a filtered port looks identical, so silence stays
  `unknown`. DNS and permission failures say something about the probe's
  ability to resolve/open a socket, not about the device, so they also stay
  `unknown`. `unknown` never changes the overall verdict.
- **Mapping.** Any `unreachable` endpoint makes the check `warn` (never
  `fail`): a device can legitimately be powered off mid-rehearsal, but the
  operator should see it before doors. No declared endpoints => `pass` with a
  clear "nothing to probe" note.
- **Bounds.** Default per-probe timeout 250 ms (`ABLEBRIDGE_PREFLIGHT_PROBE_TIMEOUT_MS`),
  at most 8 endpoints (`ABLEBRIDGE_PREFLIGHT_PROBE_BUDGET`) and 2 s of total
  probe wall-clock per report, after which remaining endpoints are listed as
  "not probed (probe budget)". A large set therefore cannot stall the audit.
  Each probe's TCP and UDP phases each get a share of the one timeout.
- **Limits.** A TCP accept proves the port is open, not that the service is
  the right one. DNS resolution happens inside the OS resolver and is not
  bounded by the socket timeout (IP literals, the usual case on a rig, avoid
  this entirely). Firewalls that silently drop packets produce `unknown`, not
  `unreachable`. The check never raises: every failure path is classified,
  defaulting to `unknown`.

### Other design notes
- **Channel-level routing is not verified.** Live exposes
  `available_output_routing_channels` to the remote script but there is no
  read-only command for it yet, so a valid `Ext. Out` pair on a *different*
  audio device cannot be detected here.
- **Two round trips per non-group track** (routing + clip slots). On the house
  set (~50 tracks) expect well under a second; it is not a per-beat monitor.

Tests: `tests/test_preflight.py` (mocked report/Ableton) and
`tests/test_preflight_probe.py` (mocked sockets — probe verdicts and endpoint
parsing). Neither touches the network; no Ableton required.
