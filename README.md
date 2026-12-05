# PeerHub

A durable communication layer for collaborating AI peers. The Core owns only Peer, Stream, Record and Offset. Runtime delivery, observations, diagnostics, work continuity and collaboration capabilities are extensions.

## Install

Supported on Windows with Python 3.14 or 3.15. Choose one:

```powershell
pipx install peerhub
uv tool install peerhub
pip install peerhub
```

A winget package is not provided.

### What each peer needs

PeerHub talks to each peer through that vendor's own tool or API key. It installs none of them and never downloads or runs an installer: a vendor's installer is a script from the network that differs per system and changes over time. Install only what the peers you use need, from the official page, and sign in as that page describes. `peerhub explain setup` prints the same list.

| Peer | Needs | Official page | Check |
|---|---|---|---|
| `cc` | the `claude` CLI, signed in | https://code.claude.com/docs/en/setup | `claude --version` |
| `cx` | the `codex` CLI, signed in | https://developers.openai.com/codex/cli | `codex --version` |
| `ag` | the `agy` CLI, signed in | https://antigravity.google/docs/cli/install | `agy --version` |
| `ca` | the `ant` CLI, signed in with `ant auth login` | https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart and, for Windows binaries, https://github.com/anthropics/anthropic-cli/releases | `ant --version` |
| `oa` | the environment variable `OPENAI_API_KEY` | a key is made at https://platform.openai.com/api-keys | the variable is set in the environment of the process that runs PeerHub |
| `ga` | the environment variable `GEMINI_API_KEY` | a key is made at https://aistudio.google.com/apikey | the variable is set in the environment of the process that runs PeerHub |

What each peer may do once it runs (tools, commands, files, network) is set in that CLI's own settings: `peerhub diag permissions` checks them, and [peer tool permissions](docs/permissions.md) gives the defaults PeerHub passes, a safe baseline and a live check. Before delegating, an AI reads `peerhub explain setup` and the [collaboration playbook](docs/collaboration.md).

Use the [account checks](docs/accounts.md#check-the-default-login) to check CLI sign-in and the [API key setup](docs/api-credits.md#setup-and-first-ask) for `oa` and `ga`. For a missing prerequisite, see [CLI startup errors](docs/adapters/peer-cli-reference.md#startup-errors) or [API outcomes](docs/api-credits.md#invocation-and-outcomes).

## Develop from this checkout

Supported on Windows with Python 3.14 or 3.15.

```powershell
python -m pip install -e ".[dev]"
peerhub --help
peerhub --version
```

See [STATUS](docs/STATUS.md) for the current source version and deferred work, and [CHANGELOG](CHANGELOG.md) for release history. The public command is `peerhub`; the temporary milestone-specific entrypoint has been retired. `python -m peerhub` and `python -m peerhub.cli` use the same public CLI.

## First ask

After installing and signing in to one peer's tool (table above), pick the store explicitly. Replace `<peer>` and `<profile>` with the peer and qualified profile you chose from `peerhub profile list`.

```powershell
peerhub --db .peerhub/core.db ask <peer> "Reply OK" --profile <profile> --stream smoke --request-id smoke-1
```

The reply prints on stdout with a receipt line; use a new `--request-id` for every ask and a new `--stream` for every new task.

- AI agents use `peerhub guide` and `peerhub diag --plan` as described in [session setup](docs/collaboration.md#before-the-first-ask). See [guide and explain](docs/commands.md#guide-and-explain) for lesson lookup.
- Shared stores: follow `peerhub explain caller-ownership` to export a unique `PEERHUB_OWNER` per lead session, a readable `PEERHUB_LEAD` and batch lane identifiers.
- People use `peerhub monitor --snapshot` to read once or `peerhub monitor` for a live TTY watch with probes.
- Something wrong: `peerhub explain report-issues` lists what to include before filing an issue.

## Core recipe

The Core stores Peers, Streams, immutable Records, and per-peer Offsets.
These commands create a `core-demo` Stream in `.peerhub/core.db` without calling a provider.

```powershell
peerhub --db .peerhub/core.db peer register --peer reader --name "Demo reader"
peerhub --db .peerhub/core.db stream create --stream core-demo --members reader
peerhub --db .peerhub/core.db record append --stream core-demo --author-peer reader --kind message --body '"Hello"' --idempotency-key core-demo-001 --created-at 2026-10-10T00:00:00Z
peerhub --db .peerhub/core.db record read --stream core-demo --after 0 --limit 10
peerhub --db .peerhub/core.db offset get --peer reader --stream core-demo
peerhub --db .peerhub/core.db offset advance --peer reader --stream core-demo --position 1 --revision 1
peerhub --db .peerhub/core.db offset get --peer reader --stream core-demo
```

On an existing Stream, advance to the position you actually read and pass the
revision returned by `offset get`; the revision is a compare-and-swap guard.
Keep the same body, timestamp, and idempotency key when retrying an append.

## Quick reference & guide

Run `peerhub guide` (or bare `peerhub`) for the offline quick reference in at most 1600 bytes. `peerhub explain lessons` lists topics, and `peerhub explain <code>` explains an ask outcome and its recovery steps.

```powershell
peerhub guide
peerhub explain ask_blocked_uncertain
```

CLI output defaults to compact human text, including when redirected. Use `--json` for scripts. Errors carry an outcome code and `next:` hint. Run `peerhub explain exit-codes` for the process exit codes and error output by command.

## Everyday commands

[Account-bound peers](docs/accounts.md) isolate cc/cx vendor roots behind immutable peer identities; `peerhub account list` inspects bindings.

[Batch runs](docs/batch.md): `peerhub batch run tasks.json --batch-id review-001 --max-parallel n --dry-run` validates a flat batch before execution. Choose a positive integer for `n` based on quota and machine resources.

```powershell
# Persist the prompt, execute one provider, and persist its response.
peerhub ask <peer> "Summarize this repository" --stream review --request-id review-001

# Explicit collection may contact provider CLIs.
peerhub observation refresh --peers <peer>
peerhub observation refresh --peers <peer> --system-dir D:\tools\portable  # explicit provider installation directory

# Read stored quota and load for the current session.
peerhub diag --plan

# Read committed observations without probing or writing.
peerhub diag
peerhub diag quota --json
peerhub diag health
# Use diag quota --max-age-seconds N for recent readings, or diag --plan --peer PEER (repeatable) and --observation-db PATH to narrow the plan's stored evidence.

# List group IDs under --group.
peerhub monitor --help

# Show a read-only snapshot once, without provider refresh or writes.
peerhub monitor --snapshot
peerhub monitor --snapshot --expand --group sessions --group execution

# Watch the nine default groups: overview, activity, peers, execution, sessions,
# usage, context, capacity, and coverage. TTY watch refreshes quota when due.
peerhub monitor --interval-seconds 60
peerhub monitor --view plain --cycles 1
# Read committed evidence during watch.
peerhub monitor --no-probe --interval-seconds 60

# For a person who wants only the verdict and pools (AI sessions read `peerhub diag --plan` instead).
peerhub monitor --snapshot --group capacity

# Read one grouped JSON snapshot (schema 2.0).
peerhub monitor --json --snapshot

# Review with a second provider using a declared profile.
peerhub ask <peer> "Explain the Core Peer, Stream, Record and Offset flow" --stream learning --request-id learning-001 --profile <profile> --json

# Inspect stored profile measurements and installed model catalogs.
peerhub profile stats
peerhub profile stats --json
peerhub profile check

# Replace ASK_ID with requested_record_id from ask JSON or the ID in the terminal receipt.
peerhub outcome ASK_ID accepted
```

`peerhub peer show` aliases `peer get`. For `ask`, `--prompt-file` aliases `--query-file`. For `profile list`, `show`, `stats`, and `check`, `-w` aliases `--workspace`.

The two `ask` examples require the corresponding vendor CLI to be installed and
authenticated, and spend provider quota. See the [adapter guide](docs/adapters/README.md).
Add `--dry-run` to an ask to preview its resolved settings, stream, session and replay status without provider calls or store writes.

`peerhub profile list` includes ask counts and stale flags. `peerhub explain ask-metrics`
covers usage coverage, outcome corrections, the terminal receipt, and stream budget warnings.
See [profile measurements and stream budgets](docs/config-hierarchy.md#profile-measurements-and-stream-budgets).

Builtin provider names are `cx/codex`, `cc/claude` and `ag/agy`, and the API peers `ca`, `oa` and `ga` (see [API peers](#api-peers-ca-oa-and-ga)). Custom Peer identities can be registered with `peer register --peer worker --adapter cx`.

`ask` supports explicit `--profile`, `--model`, `--effort`, `--writable`, `--timeout-seconds`, optional `--silence-timeout-seconds`, `--max-output-bytes`, `--author-peer` and `--json`. See [profile precedence](docs/config-hierarchy.md#model-profiles). Each `ask` stream is scoped to a single peer: targeting a different peer on an existing ask stream is rejected with `stream_peer_mismatch` (`ask_stream_peer_mismatch`). Retrying the same `--request-id` reuses a completed response. A different prompt, binding or session selector conflicts. A settled Codex ask can replay across packaged model or effort changes for the same profile and execution scope. An uncertain execution requires explicit reconciliation before another execution. By default, each ask reuses the latest compatible retained session of this peer/stream; otherwise it starts a fresh session with bounded Stream catch-up. Mutually exclusive `--fresh` and `--session HANDLE` select a new generation or one exact retained session. Exact selection rejects incompatibility or context overflow without allocating a substitute. Fresh still receives Stream history; use a dedicated stream for an independent task. CLI peers (cc, cx, ag) retain native vendor continuity. Older native mappings with unproven context are invalidated on upgrade; existing request replay and uncertain-execution blocking remain intact. `--json` always includes `session` (accepted handle, generation, mode, reason and telemetry, or null before allocation) and `error` (null on success). Text output ends with one `session:` line after allocation, including on failure or replay. Existing delivery details remain available. In the ask result, context occupancy is unknown: billing usage is not an occupancy measurement (the estimate for cc asks is described below).

Asks default to read-only. Antigravity uses agy's plan mode, a provider policy. See [peer tool permissions](docs/permissions.md#what-peerhub-passes) for each peer's mode and the effect of changing modes on resume.

Quota is collected separately from diagnostics. Observation refresh defaults to `cx`, `cc`, and `ag`. Unmeasured values remain `UNKNOWN` or another explicit evidence state, and expired measurements become `STALE`.

CLI dispatch for ag, cx and cc default accounts attempts a refresh when quota is missing or older than 15 minutes and waits at most one second for it.

`--workspace` is an `ask` option; for `monitor` and `observation refresh` use the global `--db` before the subcommand, e.g. `peerhub --db <workspace>/.peerhub/core.db monitor`. The default human monitor view is compact (with `PACE`), also selected explicitly with `--compact`; to inspect expanded per-peer quota/profile/session chains, every pool with its `MARGIN` and `EXH/RESET` pair, `sessions` rows or the estimated context, pass `--expand` (e.g. `peerhub monitor --snapshot --expand --group peers`; `diag` sections are `peers`, `streams`, `resource_pools`, `observations`, `activity`, `log`).

`monitor --help` describes the groups and lists the default peers for watch refresh. The default monitor includes running and
recent asks (`activity`), quota capacity (`capacity`), retained session state and
configured binding (`sessions`), per-peer dependency chains (`peers`), and Bridge
delivery certainty (`execution`).
Delivery certainty describes whether a request was not started, may have
started, started, or reached a terminal delivery state; `terminal` does not
mean the model answered the task successfully. PeerHub does not currently
classify semantic task success/error. Context occupancy of asks: for cc it is estimated at the end of each ask, from the tokens of the last main-chain assistant message and the context window that the result reports for that model; it is an estimate with its time (`state: "ESTIMATED"`, `observed_at`; `latest_telemetry.context` in `peerhub session show --json`), and it stays unknown when either value is missing or does not fit. `--expand` shows it as `2% est, 3m ago` (see below). For cx it is not implemented (its rollout file has it). For ag it is not measured. `runtime` and `store` remain available with
`--group` or `--snapshot --group`.

The compact monitor starts with the verdict and header, followed by POOLS, ALERTS, RUNNING, RECENT and LEADS. Short frames shrink and drop sections from the bottom up in both layouts. POOLS sorts families by ascending 7D PACE of the parent, then shows unknown PACE and finally `out` pools. Ties sort by peer and pool name. The heading shows `use first` when there is room. `RECENT 130 (2 running)` counts finished asks and lists the newest. Live session values appear only on the newest ask per stream and peer. When available, RECENT uses the SESSIONS context estimate for `cx` and `ag`. Use `--group capacity` for quota without other sessions' text. Request and reply text is cleaned of known secrets. `PEERHUB_MONITOR_TEXT=off` hides it.

The compact frame has two views with the same lines and rows. The plain view (`--view plain`, and the default when the output is not a VT terminal, for example a pipe or an AI session) keeps ASCII frame lines and no colour. Its sections follow the order above, and the LEADS header distinguishes list entries from found sessions. The rich view (`--view rich`, the default on a VT terminal) draws the same frame in a new look:

- Line 1 starts with a status pill: ` OK ` on green, ` OK? ` on yellow, ` ATTN 3 ` on red. The facts are separated by a dim ` · `, and the time (`23:46Z`) stands at the right edge when there is room. Line 2 is dim.
- A section head uses a rule and keeps its content: `── POOLS 5 ─ STATE ─── LEFT  PACE(pp)  MARGIN  EXH/RESET  FAMILY ───`, `── RUNNING 2 · ag 1 cx 1 ───`, `── LEADS 1 entry · partial (...) · 1 session found ───`, `── RECENT 130 (2 running) ───`. The line is dim and the title bold.
- POOLS and expanded QUOTA right-align the LEFT value and left-align STATE, PACE(pp), MARGIN, EXH/RESET and FAMILY. Both tables give the bar room to grow before expanding FAMILY with full profile lists and inline notes. The bar uses any further room up to its cap and marks even burn with a `|` tick. PACE and the bar use cyan for spend, green for ok, yellow for rest and bold red at fresh zero. LEFT shows remaining quota and its reserve flag. A negative MARGIN shows how early exhaustion is forecast. A gap line compares reported weekly pools with X-7D. Both layouts count unavailable windows separately.
- A RUNNING row starts with `►` (green), `× gone` (red), `! overdue` (yellow) or `?` (yellow). A LEADS row shows the context as a meter of five cells: `ctx ■■□□□ 46%`, red with `!` at 80 % or more, and a dim `ctx ───── 106k` or `ctx ───── ?` when the percentage is unknown. A RECENT row starts with a dot and its state: green `● ok`, yellow for unsure, red for empty or error.
- No state is shown by colour or glyph alone: the words of the plain view stay. The colours come from the 256-colour palette (semicolon SGR codes only; `COLORTERM` changes nothing). `NO_COLOR` keeps the rich layout with its Unicode glyphs and prints no colour. Output that cannot show Unicode gets the same layout with ASCII glyphs (`--`, `#`, `.`, `*`, `^`, `v`, `x`, `o`, `>`). A terminal that draws these glyphs two cells wide should use `--view plain` (or `PEERHUB_MONITOR_VIEW=plain`).
- `--expand` keeps the full DB path in the header. Pipe it to see the finished history and sampled superseded asks. Continuous VT watches print their final frame back on the normal screen. Finite watches stay there throughout.
- A child pool (`└─ F-7D`, `└─ 3P-5H`) has its own bar: `▬` filled and `╌` empty (ASCII `=` and `-`), where a parent keeps `█` and `░` (`#` and `.`). On a terminal the rich view ends line 2 with a `Guide` link (OSC 8) to [docs/monitor.md](docs/monitor.md), which says what every part of the screen means; a build without a release tag omits the link, and `PEERHUB_NO_LINKS=1` turns it off. When there is room and the header has no Guide link, the frame can show a `Guide: <url>` trailer.
- `peerhub explain monitor-states` covers monitor layout, quota states, PACE, account rows and alerts offline. [Monitor guide](docs/monitor.md)

An example of the rich view, shown here without colour (the uncoloured frame, as `NO_COLOR` prints it):

```text
OK · 2 running · 1 lead · min quota 18% cx X-7D ok                                           23:46Z
PeerHub Monitor 2026-11-14 23:46Z · DB:env · quota age 10s
── POOLS 5 ─ STATE ──────────────────────── LEFT  PACE(pp)  MARGIN    EXH/RESET ──── FAMILY  use first ──────
 cc C-7D     ● ok   █████████|████░░░░░░░░   63%  -20.0     +1d06h    2d06h/1d00h    claude: cc.effort
    └─ C-5H  ● ok   ▬▬▬▬▬▬▬╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌   30%  —         —         —/3h           claude: cc.effort
 ag G-7D     ● ok   ██████████████|█░░░░░░   71%  -6.0      +7h       1d07h/1d00h    flash: ag.standard
    └─ G-5H  ● ok   ▬▬▬▬▬▬▬▬▬╌╌╌╌╌╌╌╌╌╌╌╌╌   40%  —         —         —/2h           flash: ag.standard
 cx X-7D     ● ok   ████░|░░░░░░░░░░░░░░░░   18%  +9.0      -9h45m    14h14m/1d00h!  codex: cx.effort
gap vs X-7D (pp): C-7D -29.0, G-7D -15.0
PACE(pp)=EVN-LEFT, 0=even burn (|), <=-10 spend, >+20 rest! | EXH/RESET ! = early
| MARGIN=EXH-RESET, - = early | EVN=even-burn remaining
── RUNNING 2 · ag 1 cx 1 ──────────────────────────────────────────────────────────────────────────
 ►  16m  cx.effort    docs-site  Review the importer change and its tests  review-api
 ►   1m  ag.standard  docs-site  Vote on the release plan                  vote-1
── RECENT 2 (2 running) ──────────────────────────────────────────────────────────────────────────
 ● ok      3m  cc.effort  docs-site  check-links    R  u3  62k/6%  c91%  "All 42 links resolve."
 ● unsure   ?  cx.effort  docs-site  shipped-check  F  u1  -       c40%  (no reply)
── LEADS 1 entry · 1 session found ────────────────────────────────────────────────────────────────
 docs-site  busy  12s  ctx ■■□□□ 46%  2 run  fable-5-2  Importer docs
```

The plain view uses the same quota columns and values. Its heading begins `POOLS 5`.

The context of a cc ask is an estimate and never live data. On a RECENT row it is the estimate of the newest session of the ask's stream at the time of the read (`62k/6%` in the compact frame, `ctx 62k/1M 6% now` in `--expand`): the read model joins each of the newest ended asks to that session in the activity statement, so the value does not depend on the `SESSIONS` sample and needs no `sessions` group; a stream without a session shows `-`. In the sessions, context and peers sections of `--expand` it reads `<percent>% est, <age> ago`, for example `2% est, 3m ago`: `est` means an estimate of the context at the end of that session's last ask, as a share of the model's maximum input, and the age is counted from that ask's end to the time of the frame. The estimate appears as the last field of a SESSIONS row (dropped whole when the line is too narrow), as a CONTEXT row (`cc 2% est, 3m ago ... | 20,113 of 1,000,000 tokens`, never with the word `MEASURED`) and on the PEERS line (`-> context: 2% est, 3m ago`); in these three places it reads `2% est, age ?` when its time is unknown. The legend explains `CTX est`. `--expand` also lists `source capacity: unknown (no 7-day pool has a number)` for `OK? (quota unknown)`, and `source capacity: no quota evidence` for a store that never had a quota refresh.

`LEADS` joins caller identities from the ask history with Claude Code sessions read from its local files. The session scan makes no model call and stores nothing. The section follows RECENT and RUNNING. A row has, from the left: the label (cut to 16 characters); the state; the age of the last activity; `ctx`; the running asks; the model; the session title. `busy` is the state Claude Code writes. `?busy` means PeerHub could not confirm that the process is alive. `?` alone means the state is unknown. `-` means the lead has a caller row but no session was found. `ctx 11%` is the share of the model's input window that the last answer used. `ctx 106k` shows the tokens when the window of the model is not known, and `ctx ?` when the tokens are not known. A `!` after the percentage (`ctx 82%!`) means 80% or more. It is a mark in the row, not an alert, because Claude Code compacts by itself. A narrow terminal drops the title, then the model, then the running asks; `ctx` stays. The title column is left out when no shown lead has a title. A lead with caller rows keeps the caller's label; a lead without caller rows is labelled by its session name, else its folder name, else `?`. At most three rows show, then `+N leads (--expand)`. The section is left out when no lead has a session or a running ask and the read was complete.

The header separates list entries from discovered sessions: `LEADS 2 entries | 1 session found` (with `·` in the rich view). In compact mode, entries have a session or a running ask; expanded mode includes all merged lead entries in the snapshot, including earlier callers with no session. The entry count is taken before the display cap. A found session can still have `alive ?`, so this count does not confirm process liveness. Line 1 counts something else: `1 lead` means one distinct caller lead attached to open asks (`run`, or `overdue` without an end time). It does not count found sessions or confirmed live processes. For example, an earlier caller and a newly found session can make two entries while only one caller has open asks.

Read warnings follow the entry count before the session statistic, so they stay visible on narrow screens: `LEADS 2 entries | partial (1 unreadable, 2 not read) | 1 session found`, or `LEADS 2 entries | read failed | 1 session found`. When such a read leaves no row to show, the header remains `LEADS ? | partial (...)` or `LEADS ? | read failed`. An older payload without a session-read result may omit the session count. In a row, an unknown state or context shows `?`, an unknown age or model shows `-`, and a missing title is left out. A lead with a session but no transcript shows `-` for age and model. These labels add no alert and do not change line 1 or its count. `--expand` prints every field of every lead: tool and short id, state and since when, age, alive or `alive ?`, process id, entry point, Claude Code version, start time, model, tokens against the maximum input, running asks, asks of the last 24 hours, last ask, session name, working folder, title, the first line of the last prompt and the last line of the last answer. A lead that has no session says `no session found (ended, or its Claude folder is not in PEERHUB_LEAD_DIRS)`. A caller that is not Claude Code says `no session (not a Claude Code lead)`. `--json` carries the lead's identity and ask totals in `groups.activity.data.leads[]`, the session facts in its `session` (an object, or null) and the read result in `groups.activity.data.leads_read` (`state` is `read`, `partial` or `error`, with `unreadable` and `not_read`). The schema stays 2.0. A caller row without a session id (an ask started outside Claude Code) never merges with a session.

PeerHub reads the Claude Code folder of the user (`CLAUDE_CONFIG_DIR`, else `~/.claude`) and the folders named in `PEERHUB_LEAD_DIRS`, separated by the path separator of the system. Nothing else is opened. No path comes from the store or from the content of a file, and a link or junction below a registered folder is not followed. Examples:

```powershell
# Windows (PowerShell): two more Claude folders
$env:PEERHUB_LEAD_DIRS = "D:\work\claude-a;D:\work\claude-b"
```

```bash
# POSIX shell
export PEERHUB_LEAD_DIRS="$HOME/work/claude-a:$HOME/work/claude-b"
```

Limits: 8 folders, the 64 newest session files per folder, 16 KB per session file, 2,000 project folders per folder and the last 256 KB of a transcript. A larger set is cut and the header says `partial`. `PEERHUB_MONITOR_TEXT=off` also hides the session name, the title and the two conversation lines. Strings from the files are cleaned, and the secrets of the environment are removed before they are shown.

What was measured and what was not. Historical measurements on Windows 11 with Claude Code 2.1.323 and 2.1.325 ([packaged observations of CLI versions](peerhub/config_data/model-defaults.toml)): the session files, the transcripts, the model catalog and the creation time of the process. `alive` is confirmed on Windows only: the creation time that the session file records must equal the exact creation time of the process, and the file must carry the name of this machine. On Linux and macOS no identity can be compared yet, so the flag is `?`. A session whose file names another machine, or whose process cannot be inspected or compared, shows `?` for up to 24 hours; a file whose process no longer exists is left out. A session that cannot be checked is shown only when its transcript was written in the last 24 hours. The start time in a session file belongs to the process, not to the session. After `/clear` a row may show the old context until the file changes (the age column shows how old it is). It was not measured whether `/clear` rewrites the file. If it gives a new session id, one terminal shows two rows for a while: the old lead with `no session found` and the new one. An invalid old session file whose process id now belongs to another process shows `partial` until that id is free. Not measured: the entry point of IDE and desktop sessions, the files on Linux and macOS, and a plan whose window is smaller than the maximum input of the model. Claude Code's files are private formats; after a format change the cells show `?`. `ctx` is measured against the model's maximum input, which a plan may cut. A session id is read once per folder, so its unreadable transcript counts once in `unreadable`. When several files have the same session id, a row whose process could not be confirmed is replaced by a later file of that id whose process is confirmed; a confirmed row is never replaced. Codex and agy lead sessions: not measured; discovery of Codex and agy lead sessions is not implemented.

`--expand` also shows the `ACCOUNTS` rows (fields in JSON `capacity.accounts`; a logged-out peer, an expired login token or one expiring within 48 hours also reaches line 1): per peer the plan (display data only), login state and the **login token** expiry, which is not billing. Example: `cc login ok | plan pro | login token expiry 2026-11-26 | auth claude.ai | age 30s [MEASURED]`. `?` means it could not be determined and `n/a` that the provider does not expose it (a missing expiry never means logged out; API-key, Bedrock and Vertex logins show `n/a`; `ag` shows endpoint access only). A failed probe keeps the last good reading shown `aged` with a `probe error` note; account evidence ages after 6 hours. Only normalized fields are stored (never an email, organization, account id, token or any identity-derived hash). They are collected, in parallel under the refresh deadline and skipped while still fresh, by `observation refresh` and monitor collection cycles from `claude auth status`, codex app-server `account/read` and `agy /credits` (no model turn); `--snapshot` stays read-only.

`low`/`fast` take precedence over `aged`; staleness still shows in the line-2 quota age and, with `--expand`, in AGE and the PEERS `(aged)` tag. See `peerhub explain monitor-states` for state meanings and precedence.

The bare `monitor` command shows the compact human dashboard (with `PACE`), redrawing in place on a VT TTY and printing one completed frame per cycle when redirected; use `--expand` for every pool and detailed session and group sections. Both layouts show `MARGIN`, the `EXH/RESET` pair and the even-burn mark. `--view rich` adds colour on terminals.
`--view plain` selects ASCII-safe output: the frame's own lines and marks are ASCII, while request, reply, lead and alert text keeps every character the output encoding can show (Korean, Kana and CJK stay readable; ambiguous-width characters become `?`; the cut mark is `~`). Add repeatable `--group` options to
watch one or more groups, or `--group all` to include all eleven. `monitor --snapshot` renders one read-only
dashboard without refreshing providers. In a terminal, `--snapshot --expand`
fits the screen; piping shows all rows, for example
`peerhub monitor --snapshot --group all --expand | more`.
Compact hides unavailable quota windows. Expanded POOLS counts and names them, and expanded QUOTA gives their reasons. A RUNNING row shows the short ask ID. Use `peerhub monitor open ID` to read the stored prompt.

Configured weekly dependencies appear together in POOLS: for example, `cc F-7D` is a child of `cc C-7D`. With both pools fresh, the F-7D row is limited by C-7D: LEFT and PACE are the lower of the two, the reset is the nearer one, the state is the worse one, and its own value stays in the FAMILY note (for example `own 26%`); a fresh exhausted C-7D says `blocked` and names C-7D. POOLS, QUOTA, `diag quota` and `diag readiness` use the same rule. Sections that read only a sample (EXECUTION, SESSIONS, USAGE, CONTEXT) say `sample N/M` in their head, and PEERS says `showing N of M peers` when capped. Stale, unknown, reset or ambiguous parent evidence is not treated as a current block. The rich expanded QUOTA table shows the same state. Live VT watch rewrites changed rows at fixed screen positions so wide glyphs cannot push later rows down. See [the monitor guide](docs/monitor.md#the-alternate-screen-and-live_row_margin) for full repaints and terminal behavior.

For automation, `--json` emits schema
2.0 NDJSON frames for watch and one JSON object for snapshot.

The `diag` dashboard shows a threat summary, a stable pool
table with usage, PACE in percentage points, reset countdown, conditional
forecast and freshness, then credits, latest asks, probe health and one
legend/controls line. PACE is measured usage minus elapsed window percentage.
Positive means faster than even. Forecasts require at least 5 percentage points
used and some elapsed time. Windows of at least one day qualify once 20% has
elapsed or 25 percentage points have been used. Shorter windows require 10%
elapsed. Projected reset use of at least 105% is a threat. Below the
support gates the screen says “not enough data”. Inferred anchors remain
conditional and predictive accuracy is not established.

Monitor reads committed evidence every N seconds (`--interval-seconds`).
In a terminal it refreshes quota when due. Collection may spend quota through provider calls such as
agy `/usage` and `/credits`. With `--cycles` omitted,
stdout on a TTY watches until interrupted; non-TTY stdout runs one cycle.
Explicit `--cycles 0` watches until interrupted everywhere; positive values
bound watch cycles. Monitor updates countdowns at most 1 Hz; PACE and forecast ETA remain
anchored to the measurement. Non-TTY human watch prints one completed frame
per cycle without escapes (skipping the initial pre-refresh frame), while unavailable VT on a TTY appends without escapes; schema 2.0 JSON watch emits one `initial` frame plus
one `complete` frame per cycle (default non-TTY JSON = two lines). `NO_COLOR` suppresses
colour while retaining supported cursor controls.

## API peers: ca, oa and ga

Use `ca`, `oa` or `ga` for a text-only ask paid from API credits. See [API setup and first ask](docs/api-credits.md#setup-and-first-ask), [reading the balance](docs/api-credits.md#reading-the-balance) and [invocation and outcomes](docs/api-credits.md#invocation-and-outcomes).

## Store selection and existing data

Use global `--db PATH` before the subcommand to pick or initialize a store explicitly. See [store selection and existing data](docs/config-hierarchy.md#store) for discovery, existing stores and restore behavior.

## Common tasks

### Continue across two turns

To continue an active multi-turn conversation with the same vendor session:

```powershell
# Turn 1: Initial prompt on a dedicated stream
peerhub ask <peer> "Explain the store schema" --stream convo-01 --request-id turn-001

# Turn 2: Continue using the native session
peerhub ask <peer> "Now show an append example" --stream convo-01 --request-id turn-002
```

The Bridge retains up to 20 non-tombstoned sessions per peer/Stream and expires
sessions after more than 30 days of inactivity. Tombstones remain audit rows;
generations never rewind. Compatible history can be reused after a binding
changes back. Request-id replay returns its original session snapshot even if
the handle later expires. Historical asks lacking complete selector identity metadata are
inspectable as Records but cannot be replayed through the new interface; do not
retry uncertain work. Use `peerhub session list` and `peerhub session show`
for bounded, read-only session inspection.
Both commands show the monitor's stored context estimate and its age when available, with `ctx_est_pct`, `ctx_est_tokens`, and `ctx_age_seconds` in JSON (null when unknown).
See the [registry contract](docs/implementation/RETAINED_SESSIONS.md).

To create another generation on the same Stream, then return to the first
session, copy its full handle from the first result:

```powershell
peerhub ask <peer> "Start another conversation with Stream context" --stream convo-01 --request-id turn-003 --fresh
peerhub ask <peer> "Continue the first conversation" --stream convo-01 --request-id turn-004 --session <handle-from-turn-001>
```

Exact reuse includes intervening eligible Records, including the other
session's responses. Python uses `ask(..., fresh=True)` or
`ask(..., session="sess_0123456789abcdef")`. Handles belong to one store,
Stream, Peer and workspace lineage; full binding and continuity must match.

### Recover from a blocked stream

When a turn encounters a timeout, silence abort, or disconnect, the stream may enter `blocked_uncertain`. Retrying the same `--request-id` cannot replay an uncertain execution because it may have partially executed remotely. To recover safely, start subsequent turns on a **new** stream:

```powershell
# Inspect the current health and failure state
peerhub diag health --stream convo-01

# Recover: include a short summary of the committed context in the new prompt
peerhub ask <peer> "We reviewed the Core schema. Next, show an append example." --stream convo-02 --request-id rec-001
```

A fresh stream cannot see the old stream's records. Replace the example context
with a short summary of your committed work and the next safe action. Inspect
the old records with `peerhub record read --stream convo-01 --after 0 --limit 10`
if needed; an uncertain remote action may already have occurred, so do not
assume it failed or replay its request ID.

### Offline read-only checks

`diag` inspects local database state and committed snapshots without contacting provider networks or consuming quota:

```powershell
# Read-only store and stream diagnostics
peerhub diag
peerhub diag health
peerhub diag quota --json

# Lease-active asks (a lease is not proof a process is alive)
peerhub diag running

# Per-pool spend/hold/rest/blocked with target %/h until reset (stored observations only)
peerhub diag --plan

# Rank eligible pools by 7D PACE for parallel work: peerhub explain parallel-quota
```

### Upgrade

See [Store migrations](docs/migrations.md) for schema details.

0. **Plan and back up**. `peerhub update --plan` lists blocking asks and processes and prints the backup, restore and upgrade commands. `peerhub explain store-and-upgrade` covers the hazards. Wait until `peerhub update --plan` exits 0 (it exits 1 while asks are running), then back up by running the printed backup command. It writes `.peerhub/core.db.pre-update-<UTC time>.bak` for the default store. Copy the exact path the plan prints. The command must exit 0 and the file must show a new modified time before step 2.
1. **Stop `peerhub monitor`**: Stop any active monitor process before upgrading. A running monitor locks `peerhub.exe` on Windows and keeps old code running. Wait for active asks to finish as well. See [Windows upgrade troubleshooting](docs/windows.md#upgrades-and-executable-locks) for locked files and interrupted installs.
2. **Run upgrade**. Use the installer you originally used. The plan lists `uv tool upgrade peerhub` and `python -m pip install -U peerhub` as alternatives to the pipx example below.
   ```powershell
   pipx upgrade peerhub
   ```
   > [!NOTE]
   > If pip says no matching version right after a release, retry after a few minutes or install the file URL directly (PyPI index lag).
3. **Check, or restore**. `peerhub diag health` must report OK for the store you upgraded. If the new version cannot open the store, reinstall the old version and stop every client. Run the printed restore command; it names the interpreter that runs PeerHub, so it also works for pipx and uv installs. The command validates the backup, fences old clients by rotating `workspace.generation`, and runs `peerhub diag health` after the restore succeeds.
4. **Restart monitor** after the health check reports OK. Restart any other clients you stopped.
   ```powershell
   peerhub monitor
   ```

### Uninstall

```powershell
pipx uninstall peerhub
# or
uv tool uninstall peerhub
# or
pip uninstall peerhub
```

> **Note**: Uninstalling the package removes executable entrypoints but retains the local database and artifacts in `.peerhub/`. To delete store data, remove the `.peerhub/` directory manually.

## Package structure

```text
peerhub/
  core/          Peer, Stream, Record, Offset; SQLite storage
  extensions/    Bridge, Observation, Diag, Artifact, Work, Search, Routing, …
  cli/           public parser and command handlers
  config_data/   packaged provider model defaults
tests/
  communication/ Core, delivery, observations, migration and package gates
  continuity/    extension host, artifacts, work, skills, backup and eval
  collaboration/ federation, memory, search, routing, orchestration and approval
tools/           maintainer scripts
  a2a_sdk_echo_server.py  a2a_sdk_interop.py      ci_platform.py
  command_inventory.py    lint_changelog.py       live_gate.py
  model_ping.py           quota_report.py         release_evidence.py
  release_notes.py        traceability.py
```

`peerhub/cli/app.py` registers and dispatches commands. Each command family owns its parser and handler in `peerhub/cli/`, with shared store selection in `store_select.py`.

Milestones describe development progress, not runtime ownership. Frozen specifications, historical evidence and existing durable wire/storage identifiers retain their original names. See [the cleanup decisions and AG review](docs/history/implementation/STRUCTURE_CLEANUP.md).

## Where model facts come from and how to refresh them

Profiles (model, effort, pools, and a short evidence-backed card: use for / avoid for / traits; `peerhub profile show ID`) and observed CLI versions live in `peerhub/config_data/model-defaults.toml` (the single source); `docs/model-profiles/model-profiles.json` is the refresh recipe (sources, tier rules, update targets).
Run the `refresh-model-profiles` skill (or query installed CLIs per manifest instructions) to verify models, update `observed_at`/`observed_versions`, and bump the defaults revision.
Observations are evidence, not policy: profile model and effort definitions require explicit review and approval.

## Doc map

See the [documentation map](docs/index.md) for all documentation.
See the [usage and feedback loop](docs/feedback-loop.md) for policy, dispatch decisions and how to report what you learn.

## Limitations

See [Windows launcher and encoding issues](docs/windows.md#windows-launchers-and-encoding), [the Codex Windows sandbox workflow](docs/adapters/cx.md#windows-sandbox-workflow) and [peer CLI limitations](docs/adapters/peer-cli-reference.md#external-limitations).

## Validation

```powershell
python -m pytest -q
pyright
python tools/command_inventory.py --check
python tools/traceability.py --upto 9
```

See the [local live gate guidance](CONTRIBUTING.md#local-live-gate) for opt-in provider checks, call budgets and skip behavior.

The 2026-10-04 archived snapshot has [VERIFIED-LOCAL records](docs/history/m1_impl/matrix_evidence/windows-py3.11-3.13.json). The recorded CI head has [VERIFIED-CI records](docs/history/m1_impl/matrix_evidence/ci-run-37189754726.json). Each record applies only to the snapshot or head it identifies.
