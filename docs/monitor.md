# Reading the PeerHub monitor

`peerhub monitor` is the human screen. AI agents use `peerhub diag --plan` for pool groups, profile cards and load as part of [session setup](collaboration.md#before-the-first-ask).

For script output and effective quota gates, see the [diagnostics reference](commands.md#diagnostics-and-observation).
The [monitor field catalog](monitor-fields.md) lists each item with its terminal label and JSON path.

This page is the target of the `Guide` link at the top right of `peerhub monitor` on supported terminals and of the
`Guide:` line in snapshots and terminal frames without a Guide link, including redirected rich output. For quick offline help, use `peerhub explain monitor-states`. The alert codes `a1` through `a6` also open that lesson.

## Watch and refresh

Continuous terminal watch checks each selected peer every second and refreshes it in the background when its oldest
required quota reading reaches 210 seconds (90 seconds before expiry) or is missing. Claude refresh starts at 170 seconds
(130 seconds before expiry) to give `/usage` time to scan transcripts. Failed peers retry after 60 seconds.
A partial refresh, one without every required window, also retries after 60 seconds. Each further partial refresh in a row doubles that wait up to 210 seconds (170 seconds for Claude), which leaves time to refresh the reported windows before they expire. Any other refresh outcome resets it.
A watch also does not start a probe while the store shows the peer's newest probes only failed (a timeout or a load delay): it waits 60 seconds after one failed probe, then 120 and 210, counted in consecutive failed probes of any process, so several watches and asks do not stack probes on a loaded host (#1245). The readings keep their age; the wait never makes them fresh.
A newer complete capture from the same account clears a watch's pending retry, including a capture stored under a provider alias.
Watch latches the first confirmed model-token use as soon as it parses an agy slash-command result, before waiting for
another probe, writing evidence, or processing cancellation. Unless `--allow-agy-token-use` was passed, the watch launches
no further probes, warns once about token use, and exits with code 1, including if the shutdown join times out or is
interrupted. Completed readings can be saved independently during cancellation, without making frames wait for probes.
Quota and account probes interrupted by the watch produce no reading or retry delay. A failed evidence write is reported
and leaves the stop in force.
The agy `/usage` probe gets two seconds after its CLI timeout to deliver its final envelope, including when watch or
ask dispatch owns probe cancellation. Token warnings identify the slash command that produced them.
Use `--no-probe` or set `PEERHUB_MONITOR_PROBE=off` to disable automatic refresh.
Single-cycle watches (including `--cycles 1` on a terminal), redirected watches and snapshots read committed quota
evidence. Run `peerhub observation refresh` to collect fresh readings explicitly.
When the oldest quota reading is more than 60 minutes old, the monitor shows a refresh notice below the header.
Multi-cycle terminal watches also refresh in the background. With automatic refresh enabled, `--peers` selects
providers, `--timeout-seconds` sets their probe deadline, and `--allow-agy-token-use` controls whether collection
continues after agy reports token use. `--system-dir` supplies the portable provider installation directory for
version checks and automatic refresh. A frame shows `REFRESHING` while the worker is active, and a later frame shows
the outcome when available.

On Windows, background quota refresh puts each probe in a Job Object before it can start children.
Synchronous `peerhub observation refresh` also uses Job Objects for Claude and Codex account and quota probes (#453).
Cancellation, timeouts and normal completion clean up each job even if its wrapper has already exited.
If Windows refuses containment, Claude quota refresh fails before the probe can run. Other probes may still run
and cleanup uses the wrapper's process handle to stop them.
Background refresh includes a warning with the API and WinError in its result.

Continuous watch, automatic collection in scripted watch and ask dispatch share the PID lock
`quota-refresh.lock` in the store's scratch directory. After three seconds of contention they continue with committed
evidence. Automatic collection rechecks quota under the lock before probing.

The decision board can show a cache cue for a live idle Claude lead with at least 100k measured context and configured
model rates. When multiple leads qualify, the cue uses the largest context. A newer compaction suppresses the cue until a new sample arrives.
For a long Claude session, use the plan or monitor cache cue when it appears; compact at a task boundary before a long pause,
then hand off and start fresh after expiry. Keep model and effort stable, batch tool calls, and resume follow-up on the same files;
start fresh for new tasks or independent reviews.

Codex and Claude quota readings follow the authenticated account across config roots when both roots expose the same account ID. PeerHub stores a fingerprint and falls back to hashing the config root when account identity is unavailable. After switching to an account fingerprint, refresh quota to populate the current scope. The older root-scoped readings remain in diagnostic history.

Press `q` or Ctrl-C to leave the continuous terminal watch. `PEERHUB_MONITOR_KEY_TRACE=1` enables diagnostics
for callers that attach a key trace to the input reader; the interactive watch does not attach this trace yet.

## Commands and output

- `monitor --help` describes the groups and lists the default peers for watch refresh. The default groups are overview, activity, peers, execution, sessions, usage, context, capacity, coverage and system. Repeat `--group GROUP`, including runtime or store, or use `--group all`.
- `monitor --snapshot` renders one read-only frame. Use `monitor --snapshot --expand --group sessions --group execution` for the retained-session and execution tables. `monitor --no-probe --interval-seconds 60` watches committed evidence. Pass the global `--db PATH` before `monitor` to choose another store.
- Without `--cycles`, a terminal watches until interrupted and redirected output runs one cycle. Explicit `--cycles 0` watches everywhere until interrupted. Positive values bound the watch.
- `--json` emits schema 2.0: one object for a snapshot, or one `initial` frame plus a `complete` frame per watch cycle (NDJSON).
  Context includes public `actors` alongside the legacy session rows. If `groups.context.data.session_page.next_before`
  has a value, pass it to `monitor --snapshot --json --session-before CURSOR` on the same store to continue the retained-session sample.
  The sample is the 100 most recently created stored sessions, newest first, whatever groups are selected. With
  activity selected (the default) the running ones are added. An old session that was used again lately, but is not running, can
  be on a later page. Each continuation returns the next older sessions (running ones repeat); a session added meanwhile
  appears only in a fresh snapshot. The cursor is scoped to the store; one from an older version is refused.
  With activity and context selected, it is shared with `session_evidence.next`, and `--session-after` takes it too.
  The system group includes GPU availability and device readings in MiB, with JSON null for unknown fields.
- `diag --plan --json --monitor` adds the same monitor projection. With `--observation-db`, quota comes from the observation
  store, and work and sessions come from the selected work store.
- `--view plain` uses an ASCII frame. Free-text fields retain characters the output encoding can display. Request and reply text is cleaned of known secrets. Use `PEERHUB_MONITOR_TEXT=off` to hide it. `--view rich` uses terminal glyphs and colour when available. See [CLI help](commands.md#guide-and-explain) and the [probe contract](implementation/OBSERVATION_PROBES.md).

## The top lines

```text
PeerHub 0.38.0 · 13:05Z · 4 running · leads ?/? · 0 alerts
DB env ok · history sampled · refresh failed 23s ago
```

Line 1 shows the version, UTC clock, running asks, verified lead tally when
available, and the alert count. `ATTN n` signals alerts. A trailing question
mark on the alert count flags incomplete alert sources. Focus the line and
press Enter to read the alerts and source coverage.

Line 2 shows the DB origin and read state. `env` means `PEERHUB_DB`,
`explicit` means `--db`, and `discovered` means workspace discovery.
A history sample cap alone appears as `ok · history sampled`. A read
failure can name the affected section. Quota refresh progress appears
beside the DB summary when it fits, with overflow under POOLS.

Focus the DB row and press Enter for the path, schema, size, read time and
any store override note. Use `peerhub monitor --snapshot --group store --expand`
for the same evidence in a static frame. Human sizes use decimal units such
as `459.6 MB`. JSON retains the exact byte count or null.

After a timeout, the monitor can keep a measured value less than 15 minutes old
and show a note such as `cc probe timeout (last observed 3m ago)`. A quota probe
that times out under high CPU load is labeled `delayed by load`.

## SYSTEM

The line immediately above POOLS shows CPU utilization, RAM free/total, running asks in the selected store
(total and per provider), and GPU utilization with used/total VRAM for each sampled GPU. Memory sizes use GiB.
Unknown readings appear as `?` or `n/a`. Narrow frames truncate the line.

GPU readings cover NVIDIA devices. The monitor loads NVML in process from the Windows system directory,
NVIDIA's Windows driver directory under Program Files, or fixed Linux library directories.
NVML memory info v2 reports used VRAM separately from driver reservations. The reader rounds used and
total VRAM to the nearest MiB to match `nvidia-smi`.
If NVML reports that a card's utilization or memory readings are unsupported, those fields are unknown
and the sample is partial. If NVML or its memory info v2 function is missing, or a call returns another error,
the reader tries `nvidia-smi` once if the 2-second probe budget still leaves time for child cleanup.
A timed-out NVML call can keep running on its daemon thread because Python cannot cancel native code.
Later draws share that pending read until it returns.
Live watch keeps its 5-second refresh interval for successful readings and retries failures after 30 seconds.

`--expand` or opening SYSTEM adds one DISK line with free/total GiB on the store volume. On short frames,
SYSTEM gives up space before POOLS.

## DECIDE

DECIDE follows SYSTEM and precedes POOLS. The compact view shows one row per CLI family, with `*`
on the value pick or a reason on the best measured candidate when no value pick
qualifies. Expand to see every profile with its published rate, source, checked date
and benchmark evidence. Published rates are relative weights for subscriptions.

HOST reports CPU and free RAM and advises holding new lanes under load. LEAD shows the
latest measured lead context size. NEXT agrees with the full plan's PICK.
Short frames give up HOST, LEAD and expanded detail first. POOLS keeps priority
when the remaining family rows cannot fit. See [planning options](commands.md#diagnostics-and-observation)
for per-peer and expiring pace ceilings.

## POOLS

`POOLS n` counts pools selected for the current view before row limits are applied. The table omits unavailable windows. Plan-omission evidence can appear in the POOLS notes, and `peerhub diag --plan` lists those windows as `n/a`.
The monitor hides retired readings, and the header age excludes them. `diag --plan` groups a reset window under `stale` with a scoped refresh command and omits it from
other pools' gates. Plan JSON retains the previous window's measured LEFT and reset time.

Both views include reported short windows. POOLS is open by default in every layout: height fitting and the compact
cap never fold it, and only your own fold (Left or `e` in the viewport) closes it. A printed frame that cannot hold every
row still cuts whole families from the bottom, and the omission notice counts them.
The default terminal view allocates room to those pool rows before RECENT and includes omitted pools in the `--expand` footer.

| Column | Meaning |
|---|---|
| POOL | peer and pool, for example `cc C-7D`. A child pool is indented under its parent with `└─` / `├─` (ASCII `` `- `` / `\|-`). |
| STATE | a glyph and the state word, see below. |
| bar | remaining quota and its even-burn tick. See [Bar glyphs](#bar-glyphs). |
| LEFT | remaining quota displayed with up to two decimal places and no trailing zeros. Positive values below the last place show `<0.01%`. An actual zero in the sampled window shows `0%`. Missing values and readings from a window that has reset show `—` (ASCII `?`). A low reserve has a trailing `!`. Stale evidence has a `~Xm` badge. |
| PACE(pp) | percentage points ahead of (`+`) or behind (`-`) even burn. A trailing `!` marks the rest band. After a [refill inside the window](commands.md#pace-after-a-refill) the even line starts at the refill. |
| MARGIN | time from reset to forecast exhaustion. A negative duration (yellow with colour) means exhaustion is expected before reset, a positive duration means the pool is expected to last past reset, and `0` means the times coincide. Shows `—` (`?` in ASCII) when either time is unavailable. |
| EXH/RESET | forecast time until exhaustion and time until reset. Different times that display the same way gain one unit of precision, for example `3d13h05m/3d13h40m!`. A `!` means the forecast is earlier than reset. When the displayed times still tie, the margin follows it (for example `!30s`). Either side can show `—` when unavailable (`?` in ASCII), as can a weekly pace gap. `OUT` marks a fresh zero and `past est.` marks a forecast that has already passed while measured quota remains positive. |
| FAMILY | the family label and configured profiles using the pool, including child pools. For example, `gemini: ag.effort,ag.neon +1` shows two profiles and counts one more. A child pool also shows its dependency, for example `limited by C-7D (own 26%)`. |

The gap line compares weekly parent pools with readings against `X-7D` in percentage points. It shows `—` when a
comparison cannot be calculated, for example when the baseline reading is missing or a reading is stale.
Expanded POOLS also includes pools without readings in the gap line. The gap line leaves the frame with POOLS.
All pools use the even-burn reference
of 0 pp. The design rejected per-pool targets in `[pool_targets]` and `[pools.<ID>]` (spend, rest and priority settings).
The pool table uses these definitions:

```text
PACE(pp)=EVN-LEFT, 0=even burn (|), <=-10 spend, >+20 rest!
EXH/RESET ! = early | MARGIN=EXH-RESET, - = early
? = too little data | EVN=even-burn left
```

<a id="state-words"></a>

**State words.** The word is always shown; colour and glyph never tell a state alone.

| State | Glyph | Meaning |
|---|---|---|
| `ok` | `●` | enough left. <a id="state-ok"></a> |
| `low` | `▼` | more than 0% and at most 10% left. <a id="state-low"></a> |
| `fast` | `▲` | more than 10% left, but the projection says `threat` (it would run out before the reset) with at least two samples. <a id="state-fast"></a> |
| `out` | `×` | fresh evidence shows 0% left. <a id="state-out"></a> |
| `blocked` | `×` | a child pool whose parent is out; LEFT shows the parent's 0%, its own value is in FAMILY. <a id="state-blocked"></a> |
| `aged` | `○` | the evidence has reached its time to live, or is marked stale if it has no TTL. `low` and `fast` win over `aged`. <a id="state-aged"></a> |
| `reset` | `○` | the reset time has passed, so the number is no longer true; refresh. <a id="state-reset"></a> |
| `n/a` | | the plan does not report this window: it stays `n/a` until a later report measures it. A window the provider switched off is `n/a` until its TTL, then aged. Listed by `peerhub diag --plan`. <a id="state-na"></a> |
| `?` | `○` | unknown: no number. <a id="state-unknown"></a> |

**Order.** POOLS sorts families by ascending 7D PACE of the parent, then shows unknown PACE and finally `out` pools.
All human layouts use this order. ATTN reports exhausted pools even when a fold or a short frame hides them.
Ties sort by peer and pool name. The most negative PACE shows the most under-used weekly pool. The heading shows
`use first` when there is room. POOLS shows every family by default. Only the physical limits of a printed frame cut it, and then each family is shown or omitted as a unit. The omission notice reports both pool rows and families. The gap line compares reported weekly windows.

**Child pools and the F-7D / C-7D rule.** A 5-hour pool (`C-5H`, `3P-5H`, `G-5H`) is shown under its 7-day pool of the
same family and account in both layouts. After a confirmed reset, a short window keeps a `reset · refresh pending`
row under that parent until refreshed. A short window retired by age with a future reset stays hidden. Fable's
scoped weekly pool `F-7D` is a child of the all-models weekly pool `C-7D` only when the configured profiles confirm it:
exactly one `C-7D` and one `F-7D` for the peer, and the profiles that use `F-7D` are a strict subset of the profiles
that use `C-7D`. Equal sets, duplicate names or different accounts never make a parent. Then the child's effective
value is the lower of the two: while `C-7D` has less left, `F-7D` shows its LEFT, PACE and state, the nearer reset, and
its own value in FAMILY. An aged, unknown, reset or missing parent never limits it. The same rule drives POOLS, QUOTA,
PEERS and `peerhub diag quota`.

### Reset credits and early restarts

`peerhub diag --plan` shows the available reset-credit count for each supported provider account and the nearest
available credit's expiry when reported. It shows `unknown` when the count is missing or stale. Plan JSON includes
the stored observation and credit fields in `reset_credits`, with credit IDs hashed. Both monitor layouts and
bare `peerhub diag` show the observed count and absolute expiry when those fields are available.

In the [X-7D captures from issue #546](https://github.com/greatgc-flow/peerhub/issues/546), a Codex Full reset credit
went from one available to zero on 2026-12-01 at 08:37 UTC. The window restarted at use, and the next reset moved
to 2026-12-08 at 08:37 UTC. In that capture, **the next reset was the use time plus the window length**.
On 2026-12-02 the window restarted again at 04:45 UTC, and the next reset moved to 2026-12-09 at 04:45 UTC.
Both captures surrounding the second restart reported zero available credits, so its cause remains unexplained.

The plan, bare diagnostics and both monitor layouts show the latest early restart per pool for 24 hours from its
reported start. PeerHub compares consecutive measured captures of the same pool and source. The start must advance
by more than 60 seconds, and the previous reset must still be more than 60 seconds away at both the restart and its
first confirming capture. The minute accounts for reset timestamps that alternate by one displayed minute. A full
window whose start tracks the probe clock has a rolling reset estimate. Its first use or a later full reading can
move that estimate without establishing an early restart.

`credit_used` means consecutive credit readings for the same peer and source show a drop during the bracket from
the last pre-restart quota capture to the first post-restart capture, and the stored credit list shows a redemption:
a credit that was `available` in the earlier reading is gone or no longer `available` in the later one while its
expiry was still ahead. A credit that expired is not a redemption, and a count alone is not evidence. A 30-second
allowance on each end accounts for probe ordering and clock skew. Other restarts are `unexplained`; the line says
`zero available in both captures`, `count fell, no redemption seen`, `no credit drop` or `cause unknown`. Captures
are compared per source, so another source reporting between two captures does not hide a restart. The
`early_restarts` JSON entries include the previous reset, the restart and the next reset as epoch seconds, along with
both counts when measured.

An existing store gains an index for this read at the next command that opens it for observation writes; building it
takes about a second on a store with a few hundred thousand observations. Until then the results are the same, but
these reads can take longer than in the previous release. A store that is only ever opened read-only stays in that state.

### Bar glyphs

| Output | Parent pool (filled / empty) | Child pool (filled / empty) |
|---|---|---|
| Unicode | `█░` | `▬╌` |
| ASCII | `#.` | `=-` |

- The filled part shows remaining quota. A positive reading reserves at least one fill cell before the tick is drawn.
- The `|` tick marks even-burn remaining when that fact is available, including when it covers a filled cell.
- In the rich view a parent bar draws its filled edge in eighths of a cell (`▏▎▍▌▋▊▉`), so a 24-cell bar resolves about
  half a point; the tick wins where it meets that edge. The fill takes the pace or reserve colour, the tick is bright and
  the empty track is dim. Child rows and the plain view keep whole cells. LEFT uses the same formatter in monitor and diagnostics. JSON retains numeric precision. The plan's LEFT step legend lists the displayed pools that report a step. A capped child uses its parent's step.
- POOLS right-align the LEFT value and left-align STATE, PACE(pp), MARGIN, EXH/RESET, and FAMILY. After the left data
  columns fit, the bar grows from 8 to 24 cells while FAMILY uses its abbreviated form. FAMILY then expands to show
  all profile IDs and inline parent-limit notes as space permits. Any remaining width grows
  the bar up to 40 cells. The tick scales with the bar, including on parent-limited child rows.
- PACE and the bar use cyan for spend, green for ok and yellow for rest. Fresh zero uses bold red.
  LEFT uses neutral text, a yellow low-reserve `!` at 10% or less, or bold red at fresh zero.
- The bar gives way when its minimum width no longer fits beside the left data and FAMILY labels. Data columns give way in order of AGE,
  FAMILY, EXH/RESET and MARGIN. STATE, LEFT and PACE stay.

For executable LEFT examples, see
[the formatter checks](../tests/communication/diag/test_monitor_visuals.py).
A zero displays as `0%`, a tiny positive reserve as `<0.01%`, an exact tenth
as `0.1%` and a whole percentage as `97%`. Display rounding leaves ordering,
gating and numeric JSON unchanged.

## RECENT

The main frame folds recent asks under their count. Open the fold to browse them, or use `--group activity --expand` for a static view.

`RECENT n (k running)` lists finished asks by end time. Compact shows up to `RECENT_CAP` rows. Bounded `--expand`
uses `RECENT_EXPAND` before fitting the terminal. Unbounded `--expand` shows up to `TEXT_NEWEST_ROWS` finished asks
plus the superseded asks in the read model's `SUPERSEDED_CAP` sample. A running ask stays in RUNNING.

Both monitor layouts show recent outcomes under the heading. For example,
`usable 24h (failed/asks, in/ok): cx.effort 98% 1/52 1.9M | ag.neon 93% 2/30 25.4K`. Per profile with finished asks in
the window (`RELIABILITY_WINDOW_HOURS`): usable rate, failed over finished asks (an open ask is not counted) and input
tokens per usable reply (total provider input, including reported cache reads and writes). Every finished ask contributes
to cost, including failures. An ask lacking telemetry counts at the measured mean. The most active profiles appear first.
Compact cuts it at a profile boundary with `+N`; unbounded expand wraps it
so every profile shows. The definitions are those of
`profile stats` (`OK%`). The store is read at most once a minute. Expanded entries end their first line with the ask ID,
and the `mark if unusable: peerhub outcome <id> <rejected|retried>` syntax follows the list once.

```
 ● ok 3m cc.effort lead7 s-ab12 R u3 62K/6% c91% "reply"
```

| Field | Meaning |
|---|---|
| state | `ok`, `unsure`, `empty`, `error`, ... The dot is green for `ok`, yellow for `unsure` and `overdue`, red otherwise. |
| age | time since the ask ended; `?` when the end is not exact. |
| profile | the profile that was asked (the peer when there is none), `cc.effort`. |
| lead | the caller's label (cut to 16 cells). |
| stream | the stream's name, `s-ab12`. |
| `R` / `F` | the ask resumed an existing session (`R`) or started a fresh one (`F`). |
| `u<n>` | how many times the stream's session has been used. |
| ctx | context at the end of the ask, `62K/6%` (tokens and share of the model's maximum input). For `cx` and `ag`, `est` marks a compatible SESSIONS sample observed at or after the ask started. |
| `c91%` | the cache-read share of the ask's input. |
| reply | the reply's first words, in quotes. |

The newest ask per stream and peer can show the live session's generation, mode, use count and context. A narrow
compact row drops the cache share first, then the lead, mode and uses, and context. The stream name and reply get
the remaining space.

## RUNNING

`RUNNING n | cc 2 cx 1` lists asks that have not ended (five rows in the compact frame; the head counts all of them). A
row is the elapsed time, profile, lead, the ask's first words and the stream. A flag comes first: `►` (`>`) running
normally, `!overdue` (the lease ran out), `!gone` / `×` (the caller is gone and the ask has no confirmed end),
`!orphan` (a provider process is still alive after both the caller and wrapper exited) and `?` (liveness unknown).
`--expand` lists every field of each sampled running ask. Both layouts count running asks beyond the detail sample.

Each row starts with the ask's 12-character record ID after the state flag. The RUNNING footer gives
`peerhub monitor open ID` to print the stored prompt as a JSON string, including inline and file-backed asks. `ID` can also be
an alert id (`alerts[].id` in `peerhub monitor --snapshot --json`, `code:ask-or-subject`, for example `a1:rec-0123456789ab`);
it opens the alert's `ask`. A bare code such as `a1` names no single alert and returns `ask_not_found` with a hint (#544).
An unknown ask ID returns `[ask_not_found]` and exit 1.
Use the same global `--db PATH` when you selected the monitor store explicitly. The ID still works after the ask ends.
A dash means the claim has no prompt record to open.

Continuous terminal watch reads activity every `min(5 s, --interval-seconds)` using `RUNNING_REFRESH_SECONDS`.
Activity rows, alerts, source status and the verdict update together, including when an activity alert clears.
Full reads and quota probes keep their existing schedules. Scripted cycles still use `--interval-seconds`.

### Recover an interrupted ask

1. Independently verify the exact absolute database path (`PATH`), nonempty original
   stream (`STREAM`) and peer (`PEER`), caller identity, and workspace generation
   before running any diagnostic command. Display labels may collapse repeated
   spaces, so verify the original path rather than relying on a normalized label,
   and apply shell-appropriate quoting to every argument.

   ```text
   peerhub --db PATH diag running
   peerhub --db PATH diag health --stream=STREAM --peer=PEER
   peerhub --db PATH followup list -- STREAM
   peerhub --db PATH followup list --after N -- STREAM
   ```

   - `diag running` is a cross-caller, cross-stream lease sample, normally limited
     to 20 rows. Absence, truncation and expiry cannot prove provider termination.
     If a provider is still running or its identity cannot be verified, leave its
     claim in place.
   - `diag health` selects the latest session for that stream and peer.
     Independently correlate the interrupted delivery and session before drawing
     recovery conclusions. Superseded or unmatched evidence leaves the original
     outcome unresolved.
   - Queue evidence is scoped by caller, generation and stream. Passing
     `--db PATH` selects the database only and leaves caller identity
     unchanged; listings and continuations must run under the verified original
     caller and workspace generation. Default listings cover pending, claimed
     and held entries. Missing annotations or tables establish neither
     eligibility nor emptiness. Reconstruct continuations with the verified
     database and returned cursor.
   - Printed worker, show and continuation hints are advisory. Never run the
     worker as diagnosis or recovery preparation. It can launch providers and
     deliver across streams.
2. **Recovery remains conditional.** The
   [stored total deadline](config-hierarchy.md#ask-timeouts) can trigger cleanup
   after caller exit. When the detached reaper has not settled a stranded local
   claim, explicit repair uses:

   ```text
   peerhub --db PATH monitor repair
   ```

   An active or unverifiable affected provider, uncertain scope or insufficient
   authority means stop. Explicit repair requires independent authority for all
   three effects: generation-wide claim recovery, possible deadline enforcement
   against other eligible orphan process trees and database-wide projection
   reconstruction. After every authorized repair, perform a subsequent scoped
   recheck of stream health and read the durable result or blocker. An expired
   deadline leaves possible provider effects uncertain and holds the offset.
3. Carry the verified scope (exact absolute `--db PATH`, original `--stream`
   and `--peer`, verified original caller and workspace generation) through
   [the linked recovery guidance](guidance-reference.md#ask_uncertain), replay,
   `monitor abandon` preview and apply, and downstream work, even when linked
   examples or printed hints omit `--db` or `--peer`. A committed reply replays
   with the identical request ID and inputs on the verified store and scope. For
   uncertain execution, inspect the affected workspace and review
   [the recovery guidance](guidance-reference.md#ask_uncertain). If health
   offers a `monitor abandon` preview, inspect its recorded changes and
   queued prompts before deciding whether to apply it under the verified store
   and scope. After the old invocation is confirmed stopped and its effects are
   reconciled, use a new stream and a new request ID on the verified store for
   follow-up work. Include any needed committed context in the new prompt.
   Follow health's downstream hint when it offers one, keeping the verified
   `--db PATH` and scope explicit.

## ALERTS

In JSON the alerts are the top-level `alerts` list whatever `--group` selects (alerts about asks need the `activity` group).
Each has a stable `id` (`code:ask-or-subject`), and an alert about an ask also has `ask`, the ID `monitor open` reads (#544).
Alerts reach line 1 as `ATTN n` and are listed in the `--expand` frame under `ATTN details`, most severe first. The window
for an ended or overdue ask is 30 minutes.

| Code | Meaning |
|---|---|
| `a1` | an ask ended badly (`empty`, `error` or `unsure`) in the last 30 minutes. Another lineage's ask is never an alert. |
| `a2` | `gone` (caller gone, ask has no confirmed end), `orphan running` (caller and wrapper gone, provider still alive), or `overdue` (lease expired within the last 30 minutes). |
| `a3` | `pool_out`: a pool has 0% left. |
| `a4` | not used by this version (the number is kept free). |
| `a5` | an account: `login` (logged out), `token_expired`, or (low severity) `token_expiring` within 48 hours. The expiry is the login token's, not billing. |
| `a6` | `store`: a group could not be read; or (low severity) `facts`: the model facts need a recheck. Its reasons are `<peer>: version_drift` (a current cached CLI version differs from the packaged version) and `ag: unknown_pool` (agy reported a pool the facts do not know). The footer adds `DRIFT:cc,ag`. Each drifted family is its own alert with both versions, `cx: version_drift 0.178.0 != 0.177.4 (event shape unverified)` (`id` `a6:cx`; JSON fields `peer`, `installed`, `tested`), also in the compact view. The tested version is the packaged `observed_versions`; the alert clears when the installed version equals it. |
| `a7` | watch stopped after agy reported model-token use during a probe. See [watch and refresh](#watch-and-refresh). |
| `a8` | `reply_incomplete`: a family (`cc`, `cx` or `ag`) has a spike of stored terminal asks with `reply_complete=false` (the newest 3 asks within 30 minutes, "newest" being the latest `terminal_at`; or more than 30% of at least 3 asks in 15 minutes, so 1 incomplete of 3 asks fires; the constants are in `peerhub/extensions/monitor_spike.py`). Every terminal delivery counts, including a superseded or rerun ask. The source is `alert_sources.spikes` (`read`, `truncated` when the 200-row read cap was reached inside the window, `error`, or `not_selected`); a failed read also shows as an `a6` `store` alert. In watch mode `a8` refreshes on the next full read, not on an activity-only read. It names the count, the most common stored `reason` (`unknown` when none) and the family's version drift. `id` `a8:cx`; JSON fields `peer`, `incomplete`, `total`, `window_s`, `top_reason`, `drift`. Inspect an affected ask with `peerhub result PROMPT_ID` or replay it in the original scope with `peerhub ask PEER --stream STREAM --request-id REQUEST_ID --json` and the original execution options. Replay shows only diagnostics and does not re-execute. Withheld text stays hidden. It is read with `diag --plan` and a full monitor read (activity plus capacity or peers). |

Monitor reads the executable-keyed version cache shared with `profile check`. Missing, expired or timed-out version evidence is unknown. Run `peerhub profile check` to check the installed version when current evidence is needed.

For a lease recorded on this host and in this PID namespace, PeerHub checks process identities for PID reuse. Linux
identities use the boot ID and process start ticks. A legacy timestamp mismatch, missing launch identity, or
unverified leaderless session leaves process liveness unknown. When the caller, wrapper and provider are confirmed
gone, monitor shows `gone, processes dead` in RECENT and clears `a2` immediately. `diag running` shows the same
outcome while the lease remains active. The result may have been lost. Older leases that recorded only the wrapper
use that identity as their caller evidence. A live orphan keeps its `a2` alert even after another ask takes over the
claim. Other hosts retain their lease-based behavior.

Recovery can run at the next `peerhub ask` start, `peerhub batch run`, or
explicit `peerhub --db PATH monitor repair` when the detached reaper has not
settled a stranded local claim. First complete the absolute-path, stream, peer,
caller and generation verification in
[Recover an interrupted ask](#recover-an-interrupted-ask). An active or
unverifiable affected provider, uncertain scope or insufficient authority means
stop. Explicit repair requires independent authority for all three effects:
generation-wide claim recovery, possible deadline enforcement against other
eligible orphan process trees and database-wide projection reconstruction.
After every authorized repair, perform a subsequent scoped recheck of stream
health and read the durable result or blocker. Verified cleanup permits claim
expiry. When exit is the only evidence after possible invocation, recovery
records `processes_dead` and keeps the result uncertain. A pre-invocation
wrapper exit can expire the claim with delivery certainty intact. Monitor
snapshots and diagnostics only report the evidence.

After the alerts, `--expand` lists every source that was not read completely (`source quota: stale`, then a `hint:`).
`0 alerts?` or `ATTN n?` on line 1 means such a source exists.

A peer-level probe failure clears when a newer measured pool row from the same peer and probe source arrives.

## LEADS

A lead is the session that launched asks: a Claude Code session read from the local session files of the registered
folders (`CLAUDE_CONFIG_DIR` or `~/.claude`, plus `PEERHUB_LEAD_DIRS`, plus the folder registry below), joined with the
ask history. `LEADS n entries |
k sessions found` counts entries before the display cap (three rows in the compact frame). Columns: label (16 cells),
state (`busy`, `?busy` = alive not confirmed, `?` unknown, `-` no session), age of the last activity, `ctx`, running
asks, model, title, and token counts where available. `ctx 11%` is a share of the model's maximum input, `ctx 106K` tokens with an unknown window, `ctx ?`
unknown; `!` after the percentage marks 80% or more. Both layouts show the capped percentage when a context count is too large to render. The rich view draws a five-cell meter
(`■■□□□`, ASCII `##...`). `PEERHUB_MONITOR_TEXT=off` hides names, titles and prompts. Historical lead-session measurements used Claude Code 2.1.323 and 2.1.325 on Windows 11. See the [packaged CLI version observations](../peerhub/config_data/model-defaults.toml).

Line 1 counts distinct caller leads with open asks. The LEADS header counts
display entries and discovered sessions, including sessions with unconfirmed
liveness. Read warnings such as `partial (1 unreadable, 2 not read)` appear in
the section header and leave the verdict alone. Expanded rows include process
identity, start time, working folder and recent conversation excerpts when
available. In JSON, see `groups.activity.data.leads[]` for caller entries and
their nullable `session` objects. The sibling `leads_read` reports `read`,
`partial` or `error` with the `unreadable` and `not_read` counts and `folders`,
the number of Claude folders attempted (labeled as attempted in the header when
`state` is `partial` or `error`). A caller entry needs a session ID to
join to a discovered Claude session.

Each workspace may set its own `CLAUDE_CONFIG_DIR`. Every completed
`peerhub ask` (each batch ask too, never a dry run) records the real path of its
Claude folder (`CLAUDE_CONFIG_DIR`, else `~/.claude`) in
`lead-dirs.json` under `PEERHUB_CONFIG_HOME` (default `~/.peerhub/config`). The
file holds only each folder's path, last-seen time and device and file id; a
different folder later found at the same path is dropped. A folder enters it only
with a real `sessions` folder, and the file keeps the newest 32 such folders.
The file is replaced atomically, rewritten at most hourly per folder, and pruned
of folders that are gone or have lost `sessions`. Every other command, and an
ask that fails or is rejected, writes nothing. The file is staged under a new random name.
Only a plain local absolute path that is its own real path is admitted:
never a UNC, device or `//?/` path, a network drive, `.` or `..` parts, or a
link or junction anywhere in the path; on POSIX a registry that is not owned by
the user or is group- or world-writable is ignored. LEADS reads its own folder,
then `PEERHUB_LEAD_DIRS`, then the registered folders, newest first. So a monitor
in one workspace finds the leads of every workspace where an ask has run. A
folder where no ask ran still needs `PEERHUB_LEAD_DIRS`. When a full
read finds no lead, the compact frame keeps one line, `LEADS none in 1 Claude
folder | others: PEERHUB_LEAD_DIRS`, and the expanded header ends `0 sessions
found in 1 Claude folder`, so `leads 0/0` is not read as every session on the
machine.

`cache r/w` shows cache read and write tokens and `out` shows output tokens from
the latest measured assistant turn. `start` adds measured input components and
output from the first measured assistant turn in the bounded transcript head.
An unavailable count appears as `?`.

`PEERHUB_LEAD_DIRS` accepts additional Claude folders separated by the system's
path separator (semicolon on Windows, colon on POSIX). The scan follows
neither links nor junctions inside those registered folders. It reads at most
eight folders, the newest 64 session files per folder, 16 KB per session file,
2,000 project folders per folder and the last 256 KB of a transcript. Exceeding
a bound can yield a partial read. On Windows, liveness requires the recorded
machine and process creation time to match. On Linux and macOS, liveness is
unverified. Claude's private file formats and session updates can leave cells
unknown or aged. Use the displayed age when checking context after `/clear`.

## TOKENS

When space allows, TOKENS summarizes measured asks by profile over 24 hours.
It shows the latest measured model and total input (`in`), output (`out`) and cache
write (`wr`) tokens. `cache read` is the share of prompt tokens read from cache
across asks with comparable counts. `hit` counts asks with a cache read out of
all asks in the profile's window. `uses` is the rounded number of asks per fresh
session, and `fresh-in` is the median prompt size for fresh asks. A `?` marks
unavailable measurements.

## The detail sections (`--expand`)

| Section | What it shows |
|---|---|
| PEERS | up to eight sampled peer records. Provider peers show quota or billing evidence, profile, session reuse, context and account plan. Other peers show session and context details when present, or a truncation notice if the session sample was capped. |
| EXECUTION | bridge delivery certainty (not started, may have started, started, terminal), session reuse and delivery latency. It measures delivery, not task success. |
| SESSIONS | per peer: sessions sampled and how many were resumed (generation > 1); then the three most-used sessions (uses, then handle). The full list is in `--json`. |
| USAGE | per peer: provider-reported tokens, sessions with and without usage, cache share; then the three heaviest sessions by provider input. |
| CONTEXT | context occupancy; an estimate for `cc` asks says `est` and its age, and is not a live measurement. |

The sampled sections (EXECUTION, SESSIONS, USAGE, CONTEXT) say `sample N/M` when the read was capped. PEERS says
`showing N of M peers` when capped.

The footer says how much was read. A read that failed or was cut (`ERROR`, `UNAVAILABLE`, or a failed, capped,
truncated or partly read source, wherever its state is stored) makes it `Coverage: partial`. This includes a partial
or unavailable GPU sample unless its reason is `utility_unavailable` or `refreshing`. Uncertain or old readings
(`UNKNOWN`, `STALE`) are exempt.
Otherwise it is `Coverage: complete`, or `Coverage: No scope evidence` when the coverage group holds no scope.

A frame printed at a terminal height without a viewport drops the footer before any detail row. When RUNNING does not
fit, it keeps the heading first, then the first ask (cut at its end, after its state mark), then further whole asks, and
the hint last, so a frame that these rows fill exactly does not say how many rows were cut.

Enter on a pool opens its evidence age, capture and expiry, own and effective quota, dependency, and reset time. Enter on POOLS opens shared notes, including accounts, plan omissions, refresh guidance and reset credits when available. With `--expand`, pool details appear under the corresponding rows in the same table.

### Accounts

`--expand` and JSON `capacity.accounts` report the plan, login state and login-token expiry. Logged-out, expired and within-48-hour tokens raise a line-1 alert. The observation is aged after six hours. `?` means unknown and `n/a` means unavailable for that login type. Agy reports access to `/credits` with plan `n/a`. An expiry omitted by the provider leaves login state separate. The refresh stores no account names, IDs or tokens.

For example, `cc login ok | plan pro | login token expiry 2026-11-26 | auth claude.ai | age 30s [MEASURED]`.
A failed probe keeps the last good reading with a probe-error note. See the
[probe contract](implementation/OBSERVATION_PROBES.md) for account collection.

A fresh account plan can fill in a quota note via `display_plan` and `plan_source: "account"` without replacing the stored reason. A newer ABSENT quota observation for the same login can report a changed plan via `plan_changed: true` and `plan_source: "quota"`. Account re-probes wait until the reading is at least five minutes old.

## Terminal layout and detail levels

- The default terminal frame puts POOLS and RUNNING before live SESSIONS and
  folds retained and recent work. Host, token and provenance rows are available
  below the priority sections. POOLS is open by default; the height fit closes
  the other blocks, never POOLS. Left or `e` folds it.
- **`--compact`** is the default for pipes. It prints a bounded summary, with
  overdue running asks first. As height decreases, the layout gives up notes,
  history and then running work. POOLS keeps every family that physically fits.
- **`--expand`** opens DB detail, any alerts, and every loaded pool. Peer,
  execution, session, usage and context details follow the priority sections.
  A live viewport scrolls the expanded document. A redirected snapshot prints
  the complete expanded document.
- `--view plain` (the default for pipes) is ASCII and never coloured; `--view rich` is the default on a terminal.
  `--snapshot` draws one frame and exits.

Use `peerhub monitor --snapshot --view rich --expand --group capacity` for individual quota windows, ages,
reset forecasts, accounts and reset credits. Add `--group activity` for active and recent asks or
`--group peers` for peer details. Use `peerhub monitor open ID` to inspect an ask shown in RUNNING.

LEADS and SESSIONS show context occupancy where the input count and model window
are known. The five-cell meter uses `#.` in ASCII. LEADS shows signed growth
per call when the latest comparable transcript calls support it. SESSIONS shows
the number of retained uses. A Claude Code receipt estimates occupancy from the last main-chain assistant
message's token counts and the reported model window. Expanded SESSIONS,
CONTEXT and PEERS label it with the estimate and age, for example
`2% est, 3m ago`. For cc, RECENT reads the newest session estimate for the
ask's stream through the activity group, even when the SESSIONS sample
omits that session.
Antigravity may report the last call's input with an unknown window. Read
the [retained session contract](implementation/RETAINED_SESSIONS.md) for
the session inspection fields.

Copy an `inspect` ref from a LEADS or CONTEXT row in `monitor --expand` and run
`peerhub monitor inspect-efficiency REF` on the same store. Add `--json` for
structured context, timestamps and available turns or token counts. If the
actor sample changes, copy the new ref. Inspection reads stored evidence and
registered lead transcripts without refreshing providers.

## Narrow and small terminals

Active session context and running work take priority over RECENT when space is limited. Retained sessions yield first.

- **Width.** All layouts fit the same POOLS columns, leaving one column free for terminal autowrap.
  Narrow screens shed family names, comparison notes and secondary metrics first. At the narrowest
  widths the pool name and bar take priority. The header fits the Guide link when there is room.
- **Height.** The following rules apply to `--compact` and `--expand`. Short frames give up optional details and extra rows as space runs out. Expanded RECENT switches to
  single-line rows before giving up rows. POOLS keeps its heading, a row and the weekly gap together when space allows.
  The two header rows have the highest priority.
- **Never cut.** A row that does not fit is shortened with `…` (ASCII `~`) or loses whole fields; a link is never cut.

## The alternate screen and LIVE_ROW_MARGIN

A continuous VT watch uses the full alternate screen and updates the clock and countdowns at most once a second.
The monitor rewrites changed rows at fixed screen positions with auto-wrap disabled. It repaints the full frame
when the row count changes and every 60 frames. On exit it restores the normal screen and prints the final frame there.

Clock and countdown redraws leave PACE and the forecast anchored to the
measurement. Finite watches use the normal screen. Bounded normal-screen frames reserve `LIVE_ROW_MARGIN` rows.
A terminal without VT (or `TERM=dumb`) appends each frame. A pipe receives one completed frame per cycle.

## Focus and input

The continuous watch on a terminal (`peerhub monitor`, no `--json`, no `--cycles`) reads the keyboard between ticks. Pipes,
finite watch, snapshots and dumb terminals read nothing. Every action is read-only.

| Key | Action |
|---|---|
| Up, Down | previous or next row of the document, across groups |
| PgUp, PgDn | move by the body height |
| Home, End | first or last row |
| Tab, Shift-Tab | next or previous group heading, wrapping |
| Right, Enter, Space | open the focused fold, detail or action; Left collapses the block |
| `e` | expand or collapse all folds |
| `?` | help pane with the keys, pool glossary and diagnostic guidance; Esc closes it and focus returns to the same row |
| `q`, Ctrl-C | exit and restore the terminal |

The focused row is reversed and carries a `>` marker in a reserved column. Keys repaint at once from the last frame
without reading the store, and refresh deadlines still run under repeated keys. The focus follows the row id, not the
line number, across ticks, folds, resizes and paging. Retained sessions are folded and a fold row loads more on
request; SESSIONS shows liveness (`active`, `idle` up to 300 s, `retained`) and the stored state stays in detail and
JSON. Set `PEERHUB_MONITOR_MOUSE=1` to map a left click to Enter on the row or link under it; mouse reporting is off
by default, so terminal text selection and OSC 8 links keep working, and it is restored on exit.

## The Guide link

In the rich view on a terminal with OSC 8 enabled, `Guide` stays at the right end of line 1 during watch and in
snapshots, in both layouts. The status fields on the left yield room to the link. It opens this page for the release
you run. Snapshots and terminal frames without a Guide link end with a copyable `Guide: <url>` line when it fits.
That URL uses `main` for development builds.

The rich view also links the database path and profile names to their files, and recorded query text to its local file.
The STATE words in POOLS link to the state descriptions for the package version. Local destinations must exist. These details keep the same
visible text when links are unavailable, and commands remain copyable text.

## Environment

| Variable | Effect |
|---|---|
| `PEERHUB_MONITOR_VIEW` | `auto`, `rich` or `plain`: the default of `--view` (an explicit `--view` wins). `plain` is the fix for a terminal that draws the glyphs two cells wide. |
| `PEERHUB_MONITOR_MOUSE` | `1` turns on mouse clicks in the watch (see Focus and input). Off by default. |
| `PEERHUB_MONITOR_KEY_TRACE` | `1` enables diagnostics for callers that attach a key trace to the input reader. The interactive watch does not attach this trace yet. |
| `PEERHUB_NO_LINKS` | `1` (any value except empty, `0`, `false`, `no`, `off`) disables OSC 8 and uses the plain Guide trailer when it fits. `NO_COLOR` also disables OSC 8 links. |
| `PEERHUB_GUIDE_URL` | Tests and mirrors can point the Guide to an HTTPS URL. The plain trailer also accepts HTTP. An override with controls or spaces is ignored. |
| `NO_COLOR` | no colour; the rich layout and its glyphs stay. |
| `PEERHUB_MONITOR_TEXT` | `off` hides the session name, the title and the conversation lines. |
| `PEERHUB_LEAD_DIRS` | extra folders that LEADS reads. |
| `PEERHUB_DB` | the store to read (`DB env`). |
