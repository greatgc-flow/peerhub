# Monitor TUI and AI diag view · order, navigation, folding and token budget

8 December 2026 · round 2 · follow-on to [design 07, M3b](07-monitor-and-fixes.md#m3b--focus-and-input). Scope stops just before TDD: decisions, contracts, mockups, first failing tests and work packages. Line references are to this worktree (`ef142b37`).

A lead opening `peerhub monitor` must see the pool to spend first, tell a live session from retained history, and reach every row with the keyboard. An agent running `peerhub diag --plan` must get the same decision in a few hundred tokens.

**Inputs and their limits.** This revision applies the round-1 review (R1–R6 and both nits) and the owner decisions of 2026-12-08 (D1–D4). Two inputs were not available in the authoring session and are stated here so that nobody reads more into the doc than it contains:

- The requirements audit `monitor-reqs.md` could not be opened (read permission outside the worktree was not granted). The [traceability table](#traceability) is therefore keyed on D1–D4 and R1–R6, with an empty `audit id` column. Filling that column, and checking that every not-done or partial audit item has a row, is gate 0b.
- `peerhub diag` could not be executed, so the diag byte sizes on main are not measured here. The only baseline figure is the owner's "8 KB". The budgets in [AI diag view](#ai-diag-view) are targets pinned by tests; the first step of work package E records the measured baseline on the shared fixture.

## Diagnosis

### 1. PACE order lost on the default terminal (regression, PR #654)

`docs/monitor.md:122` promises one order: families by ascending 7D PACE of the parent, then unknown PACE, then `out`. The code keeps it only for forced `--compact`, `--expand` and pipes.

| Step | Code | Effect |
|---|---|---|
| Default TTY is adaptive | `peerhub/cli/monitor.py:308` | Neither `--compact` nor `--expand` is set, so `adaptive=True`. |
| Adaptive builds a priority map | `peerhub/cli/monitor_view.py:44–45,62–63` | `_pool_priority` maps `out`→0, `low`→1, aged→2, other→3. |
| The map replaces the sort | `peerhub/cli/monitor_format.py:248–255` | With `priority` set, `tops.sort(key=use_first)` is skipped. Groups sort by lowest state rank, then `(peer, pool_ref)`. |

Result on the default screen: `out` pools first, then `low`, then everything else alphabetically. PACE plays no part. The map was added to decide which pools survive a short frame, and it was allowed to decide their order as well. `tests/communication/diag/test_monitor_pool_order.py:18` parameterizes `view` and `expand` only, so no test covers the adaptive path.

### 2. Keys: three defects found by reading, one report still unexplained

The owner reported no movement, even between visible rows, on Windows Terminal (0.34.0). Reading the code gives three independent defects. Each is real whichever one the owner hit. The trace in gate 0a says which one it was.

| # | Defect | Evidence | Symptom |
|---|---|---|---|
| K1 | Windows reader decodes virtual-key codes only | `_install` (`peerhub/_console.py:322–337`) clears line input and echo, and leaves `ENABLE_VIRTUAL_TERMINAL_INPUT` (0x0200) as inherited. The `SetConsoleMode` result is ignored. `_wait_windows` (`:365–406`) maps `key.vk` through `_WIN_KEYS` (`:263`) and reads `key.char` only for Ctrl-C. With 0x0200 inherited, arrows and page keys arrive as character records (`ESC [ B`, `ESC [ 6 ~`) with no navigation VK. All are dropped, and the leading ESC can decode as `esc`. | No movement at all. Tab and Enter may still work. |
| K2 | Focus identity is not unique | `find_targets` builds the key as `re.sub(r"\d+", "", text)[:30]` (`peerhub/cli/monitor_focus.py:55`). `update` re-selects the **first** target with that key on every tick (`:81`). Rows that differ only in digits, or after column 30, share a key. | Down moves the highlight, then the next 1 Hz tick snaps it back to the first look-alike row. |
| K3 | Navigation cannot reach hidden rows | The frame is fitted before focus sees it (`monitor_view.py:37–55`, then `monitor.py:350–359`). Focus moves over painted lines only (`monitor_focus.py:88–97`). PgDn at the last painted row does nothing. | Rows cut by the fitter are unreachable. |

Smaller gaps in the same path: `_WIN_KEYS` has no Home, End, Left, Right, `?` or `q`; `wRepeatCount` is ignored; `WaitForSingleObject`, `GetNumberOfConsoleInputEvents` and `ReadConsoleInputW` have no declared `argtypes`; a reader that fails to open leaves a silent passive watch (`monitor.py:404–416`, `_console.py:308–321`). None of this is covered: `tests/communication/diag/test_monitor_focus.py:31–58` tests `parse_keys` and a synthetic `FocusState`, never `_wait_windows`.

### 3. Rows lost or flooded

- **Compact shows one of six pools.** Adaptive admits one priority pool as critical and ranks RECENT above the other pools (`peerhub/cli/monitor_expanded.py:203–231,249–281`). Many ended asks push five pools out.
- **`--expand` floods with sessions.** Every returned actor becomes a line (`peerhub/cli/monitor_compact.py:260–298`). The fit ladder then removes pools before actors (`:197–214,223–238`).
- **Old ACTIVE peers.** The table prints the stored mapping state (`peerhub/extensions/monitor_read_model.py:468–482`). The bridge writes ACTIVE on create or resume and LOST only on observed loss (`peerhub/extensions/bridge_sessions.py:281–297,342–355`). A mapping untouched for 18 days still reads ACTIVE.
- **Eight unregistered leads, header says zero.** The header counts leads of running asks (`peerhub/extensions/monitor_activity.py:410–434`). The actor list emits every caller key seen in sampled asks, joined or not (`monitor_read_model.py:446–465`). Both numbers are right and the screen does not say what each counts.

## Decisions

### D1 · One pool order, one height order

**Order.** Every human view uses `use_first` (`monitor_format.py:238–246`): ascending parent 7D PACE, then unknown PACE, then `out` families last. Ties sort by peer, then pool. This holds for compact, expand, the adaptive TTY default and pipes. `ordered_pools` always sorts by `use_first`; its `priority` parameter no longer changes order and is removed with `_pool_priority`. An exhausted pool stays visible through `ATTN`, which already names it on line 1.

**Cap by family.** A family is a parent row plus its child windows (`pool_tree`). POOLS admits whole families in order while the row total stays within the cap. It never shows a parent without its children, or children without their parent. `limit_pool_rows` (which trims children inside a family) is replaced by `limit_pool_families(ordered, cap)`. One exception: if the first family alone exceeds the cap, it is shown whole. Hidden families fold into one `+N pools (M families)` line.

| Layout | POOLS cap | Other blocks |
|---|---|---|
| compact, adaptive, pipes | 8 rows (`POOLS_CAP`, unchanged value) | `RUNNING_CAP` 5, active sessions 6, RECENT `RECENT_CAP` 5, retained 0 (fold line only) |
| `--expand` | none: every loaded family is in the document | every row of every group is in the document; the terminal shows a window of it |

**Height order.** Blocks claim rows in this order, and give them back in the reverse order:

1. Header (ATTN line, status line) and the one-line footer.
2. POOLS, up to its cap, whole families.
3. RUNNING, overdue first.
4. Active sessions.
5. SYSTEM, one summary line (see open question 2).
6. RECENT.
7. Retained sessions.

When the frame is short: retained gives up its rows first (down to its fold line), then RECENT (down to its heading with a count), then SYSTEM, then active sessions and RUNNING down to one row plus a fold line each, and POOLS families from the tail last. A heading with a count never disappears while its group has data.

**Naming.** The running-asks block is headed `RUNNING` everywhere. `WORK` (`docs/monitor.md:385`) is retired.

### D2 · Sessions and leads

**Liveness replaces the stored state on screen.** The STATE column shows one of three values. The stored mapping state (`ACTIVE`, `LOST`, tombstoned) moves to the row detail and stays in JSON.

| Shown | Rule, with the fields it reads |
|---|---|
| `ACTIVE` | The session handle is in `active_handles` (`monitor_read_model.py:479`): it owns an ask whose row state is `run`, with `gen_match` and `wsgen_match` true and `ask_process_state` not `PROCESSES_DEAD` (`monitor_activity.py:234–240`). For a lead: `lead["running"] > 0` and caller liveness `alive is True` from `_liveness_of` (`monitor_activity.py:141–162`, caller pid plus creation time). |
| `idle` | No running ask, and positive evidence within 300 s inclusive of the read time: caller `alive is True` for a lead, or `last_seen` within the bound for a peer mapping that is not tombstoned. |
| `LOST` | Stored state `LOST` on this generation, or a running claim whose process state is `PROCESSES_DEAD` or `ORPHAN_RUNNING`. Age alone never makes a row LOST. |
| (retained) | Anything else, including stored `ACTIVE` with `last_seen` 18 days ago. Retained rows have no place in the default frame. Their STATE shows `LOST` or `-` when the block is opened. |

An `overdue` row is not proof of life: its lease has expired. Future timestamps and a wrong generation never count. JSON keeps `state` unchanged and gains two additive fields on each actor row, `liveness` (`active`, `idle`, `lost`, `retained`, `unknown`) and `liveness_basis` (`running_ask`, `caller_process`, `last_seen`, `stored_lost`, `none`). Schema stays 2.0.

**What the frame lists.**

- `SESSIONS` lists `ACTIVE` then `idle` rows only, one per scoped key.
- One fold line follows: `+108 retained (3 LOST)`.
- Leads with no registration collapse into one fold line: `+8 unregistered leads`. A partial or failed registration lookup reads `+? unregistered leads (lookup partial)`.
- Two rows with the same label get a short id suffix: `review#3fa2`, `review#9c1e`. The suffix is the first four characters of the public id, lengthened until unique.
- The header shows leads as busy/total: `leads 2/5` means two registered live leads have a running ask, out of five registered live leads. Unregistered leads are not in either number.

**Everything folded stays reachable.** A fold line is a focus target. This applies to every fold: hidden pool families, RUNNING overflow, session overflow, RECENT overflow, retained sessions and unregistered leads.

| Action | Keyboard | Mouse (`PEERHUB_MONITOR_MOUSE=1`) |
|---|---|---|
| Expand in place | Enter, Space or Right on the fold line | left click on the fold line |
| Collapse | Left on any row of the block, or Enter on its `[-]` heading | left click on the `[-]` heading |
| Expand or collapse all | `e` | none |

An expanded block adds its rows to the document, and the viewport scrolls. Nothing is truncated: the retained block pages through the store with the existing scoped continuation (`peerhub/extensions/monitor_sessions.py:146–164`) when focus crosses the loaded boundary, and its heading reads `retained 100/108 loaded` until then. Fold state survives ticks and resizes and resets on exit.

### D3 · Navigation

**One document, one window.** The renderer builds a *document*: the ordered list of every row of every selected group, each with a stable id, after folding and before any height fit. The screen is a window onto it. Height fitting only chooses the default folds (D1); it no longer discards rows.

```text
peerhub/cli/monitor_viewport.py                         (new)
  Row(id, group, kind, text, fold=None)                 kind: heading | row | fold | action
  build_document(payload, facts, *, layout, width, folds) -> list[Row]
  ViewState(rows, height)                               .top .focus_id .folds .pane
  ViewState.handle(key) -> bool                         True when a repaint is needed
  ViewState.window() -> list[Row]                       exactly the rows painted
  ViewState.paint() -> str
  ViewState.update(rows, *, height)                     tick or resize, keeps focus_id
```

Row ids are scoped and never parsed from text: `pool:<peer>:<pool_ref>`, `gpu:<index>`, `ask:<ask_id>`, `actor:<scoped key>`, `fold:<group>`, `head:<group>`. This removes K2.

**`--expand` fits the terminal.** It opens every fold and pins the two header lines and the footer. The body scrolls. Piped or snapshot `--expand` is unchanged: the full static text.

**Key map.**

| Key | Action |
|---|---|
| Up, Down | Previous or next row of the document, across group boundaries. The window scrolls at its edge. |
| PgUp, PgDn | Move by the body height. Clamp at the ends. |
| Home, End | First or last row of the document. |
| Tab, Shift-Tab | Next or previous group heading, wrapping. Header targets (ATTN, DB, Guide) come first. |
| Right, Enter, Space | Open the focused fold, row detail or action. |
| Left | Collapse the block, or go to its heading. |
| `e` | Expand or collapse all folds. |
| `?` | Open the help pane. Also reached by Enter on `[?]` in the POOLS heading. |
| Esc | Close the help or detail pane and return to the same row. No effect at the overview. |
| `q`, Ctrl-C | Exit and restore the terminal. |

Inside a pane, arrows scroll by a line, PgUp/PgDn by a body height, and Home/End reach its ends.

**Help pane.** It holds the key map above, the pool legend from `docs/monitor.md:103` (PACE sign and bands, `EXH/RESET`, `MARGIN`, `?`, `EVN`), the three liveness values and the meaning of `leads busy/total`. It is the only place the legend is guaranteed at any width.

**Focus marker.** The focused row keeps reverse video and gains a plain `>` in a reserved first column, so focus is visible with colour off.

**Footer.** One line: `POOLS 3/14 · rows 12–37/212 · ↑↓ PgUp PgDn Home End · ? help · q quit`. It is dropped before the last body line.

**Tick and resize.** `update` keeps `focus_id`. If that row is gone, focus goes to the next surviving row in the previous order, then the previous one, then the group heading. Keys repaint from cached rows without reading the store. Refresh deadlines are unchanged.

### D3a · Windows key path: trace first, then the fix

**Gate 0a: the trace.** `PEERHUB_MONITOR_KEY_TRACE=1` keeps a bounded in-memory log (256 events) and prints it to stderr after the terminal is restored. Default runs write nothing.

| Stage | Recorded |
|---|---|
| open | reader opened or the reason it did not; backend (`win-records`, `win-vt`, `posix`); input mode before, requested and read back |
| read | wait result; read ok/count/error; per record: type, down, repeat, VK if it is a navigation key, otherwise `char` or an allowlisted VT token (`CSI A`, `CSI 6~`, ...) |
| decode | key name emitted, or `dropped` |
| apply | `focus_id` and `top` before and after; repaint count |

Typed characters, row text and identities are never recorded. Procedure: start the watch, press Tab, Down, Down, PgDn, PgDn, then `q`. Reading: no records means open or delivery failed (K-open); records with `dropped` mean K1; a `focus_id` that changes and reverts on the next tick means K2; a changed `focus_id` with an unchanged `top` at the frame edge means K3.

**The fix does not wait for the capture.** K1–K3 are defects on any reading of the trace. The capture decides only whether a fourth cause exists (open question 1).

**Input contract.**

- On a Windows console handle, read the saved mode, then clear `ENABLE_VIRTUAL_TERMINAL_INPUT`, line input and echo, keep `ENABLE_PROCESSED_INPUT`, and read the mode back. If the read-back still has 0x0200, switch the backend to `win-vt`.
- `win-records` decodes VK for Tab, Enter, Esc, Space, PgUp, PgDn, End (0x23), Home (0x24), Left (0x25), Up, Right (0x27), Down, and characters `q`, `?`, `e`. It emits one key per `wRepeatCount`.
- `win-vt` feeds `key.char` of key-down records into the same incremental decoder POSIX uses.
- The incremental decoder replaces the one-shot `parse_keys` call: it keeps a pending prefix across reads, accepts CSI and SS3 forms, and expires a lone ESC after 30 ms.
- Every kernel32 call gets `argtypes` and a checked result. A failed setup restores the saved mode and shows `input unavailable: <reason>` in the footer.
- Exit by `q`, Ctrl-C, exception or partial setup restores the input mode, output mode, mouse reporting, cursor, wrap and the alternate screen.

**Fake console.** `tests/communication/diag/fake_console.py` provides `FakeKernel32`: a mode register, a queue of `INPUT_RECORD` batches with the real ctypes layout, scripted wait results and injectable failures for each call. `KeyReader` takes the kernel object as a constructor argument, so the tests drive the production `_install` and `_wait_windows`.

### D4 · AI diag view

One decision per turn should cost a few hundred tokens. All three outputs carry precomputed decision fields, so the agent does no arithmetic. Pool order is the D1 order.

**Budgets.** Tokens are counted as `ceil(utf-8 bytes / 4)`, the ratio in the owner's "2 KB (~500 tokens)". The tests pin bytes on a shared fixture (`diag_plan_fixture`: 3 peers, 12 pools in 5 families of which 2 are `n/a`, 8 profiles, 3 alerts, 2 GPUs, 4 running asks, 40 streams).

| Output | Budget | Byte pin | Baseline on main |
|---|---|---|---|
| `diag --plan` (text) | ≤ 600 tokens | ≤ 2,400 | to be recorded by WP E, step 1 |
| `diag --plan --json` | ≤ 1,500 tokens | ≤ 6,000 | to be recorded |
| `diag --plan --json --monitor` (summary) | ≤ 500 tokens | ≤ 2,048 | owner: about 8 KB |
| `diag --json` (bare) | ≤ 1,000 tokens | ≤ 4,000 | to be recorded |

**Text, `diag --plan`.** Fixed line kinds, in this order:

```text
HOST  peerhub 0.34.0 (0.35.0 available: peerhub update)  CPU 33%  RAM 18/32G  GPU0 72% 8/12G
RUN   4/8   cx 1/3   ag 0/2   cc 3/3
ALERT cc at cap 3/3 -> queue or use cx
ALERT ag 3P-7D out, resets in 2d1h (12-10 15:00Z) -> use cx until then
ALERT cx login expires in 20h (12-09 10:00Z) -> run: peerhub login cx
POOL          STATE  LEFT   PACE  RESET                   DO
cx 7D         ok     62.4%   -18  in 3d4h (12-11 18:00Z)  use
  cx 5H       ok     81.0%    -9  in 2h10m (16:12Z)       use
cc 7D         rest   21.5%   +24  in 1d2h (12-09 16:00Z)  rest
ag 3P-7D      out     0.0%     ?  in 2d1h (12-10 15:00Z)  wait
(2 n/a pools omitted; --all lists them)
PICK  cx.default  pool=cx:7D  left=62.4%  pace=-18
```

- `HOST`: version, upgrade state (`current`, `X available: peerhub update`, or `check failed`), CPU, RAM, one item per GPU.
- `RUN`: running/cap for the host, then used/cap per peer.
- `ALERT`: one line each, most severe first, always ending in `-> next action`.
- `POOL`: `LEFT` to one decimal, `PACE` signed in percentage points, `RESET` relative and absolute UTC, `DO` one of `use`, `ok`, `rest`, `wait`.
- `n/a` pools are counted, not listed.

**`--pick`.** It returns one profile. It skips the top tier of each peer unless `--tier top` is given, and breaks ties in the order cx, then ag, then cc. Within a peer the existing rule holds: highest usable rate, then most left (`peerhub/cli/diag_cmd.py:236–257`). The tier of a profile comes from the profile configuration; the exact source field is open question 3.

**JSON, `diag --plan --json`.** Exact top-level keys:

| Key | Fields |
|---|---|
| `schema_version`, `read_at` | string, ISO-8601 UTC |
| `host` | `version`, `latest`, `upgrade` (`current`/`available`/`unknown`), `cpu_pct`, `ram_free_gib`, `ram_total_gib`, `gpus[]` of `{index, util_pct, vram_used_gib, vram_total_gib}` |
| `running` | `{used, cap}` |
| `peers[]` | `{peer, used, cap}` |
| `alerts[]` | `{code, subject, severity, action}` |
| `pools[]` | `{ref, peer, parent, state, left_pct, pace_pp, resets_at, resets_in_s, action}` |
| `profiles[]` | `{name, pools[] (refs only), eligible, usable_pct, tier}` |
| `pick` | `{profile, pool, reason}` or `null` |
| `omitted` | `{na_pools, streams}` counts |

Each pool appears once, and profiles refer to it by `ref`. `n/a` pools are dropped and counted. `left_pct` and `pace_pp` keep stored precision, with no rounding. `resets_at` is absolute ISO-8601 UTC and `resets_in_s` is integer seconds at `read_at`.

**JSON summary, `diag --plan --json --monitor`.** Decision fields only, as rows under a column header to save keys:

```json
{"v":"2.0","at":"2026-12-08T14:02:00Z",
 "run":[4,8],"peers":{"cx":[1,3],"ag":[0,2],"cc":[3,3]},"leads":[2,5],
 "alerts":[["cc_at_cap","cc","queue or use cx"]],
 "pool_cols":["ref","state","left_pct","pace_pp","resets_in","resets_at","action"],
 "pools":[["cx:7D","ok",62.4,-18.0,"3d4h","2026-12-11T18:00:00Z","use"]],
 "pools_omitted":0,"pick":["cx.default","cx:7D"],
 "more":["--monitor capacity","--monitor activity","--monitor sessions","--monitor system","--monitor all"]}
```

Pools are capped at 12 rows in D1 order, with the rest counted in `pools_omitted`. Drill-down: `--monitor GROUP` returns that group of the schema-2.0 monitor snapshot, and `--monitor all` returns today's full snapshot. `--monitor` becomes `nargs="?"` with `const="summary"`.

**Bare `diag --json`.** Streams become `{"total": 40, "by_state": {...}, "sample": [first five ids]}`. `--all` returns the full dump, and in text mode lists `n/a` pools.

## Screen examples

Same data in each: 14 pool rows in 5 families, 4 running asks, 2 active and 1 idle session, 8 unregistered leads, 108 retained sessions, 150 ended asks. `{...}` abbreviates consecutive rows of the same kind and is not a control.

Default (adaptive) and `--compact` · 100 × 30

```text
ATTN 1  ag 3P-7D out            4 running   leads 2/5   14:02Z
PeerHub Monitor   [DB:env]   quota age 3m   refresh 30s        [Guide]
> POOLS 14 [?]  use first: cx 7D     LEFT    PACE   EXH/RESET
  cx 7D         ok                   62%     -18    -/3d4h
    cx 5H       ok                   81%      -9    -/2h10m
  cc F-7D       ok                   48%      -4    -/1d2h
    cc C-7D     ok                   55%      -2    -/1d2h
    cc 5H       ok                   90%      -1    -/40m
  cc 7D-b       rest                 21%     +24    6h/1d2h
  +8 pools (2 families)
RUNNING 4
  {four asks, overdue first}
SESSIONS 3
  review#3fa2   peer cc   ACTIVE   80k/200k
  review#9c1e   peer cc   ACTIVE   34k/200k
  build         lead cx   idle     12k/128k
  +8 unregistered leads
  +108 retained (3 LOST)
SYSTEM  RAM 18/32G free   CPU 33%   GPU0 72% 8/12G
RECENT 150
  {five ended asks}
  +145 recent
POOLS 1/14 · rows 1-26/31 · arrows PgUp PgDn Home End · ? help · q quit
```

Six pool rows are shown because the next family (`cx-b 7D` with three children) would pass the cap of 8. Admission stops at the first family that does not fit, so the shown rows are always a prefix of the order. The `out` family `ag 3P-7D` is last in the order and sits behind the fold; `ATTN` names it.

`--expand` · 100 × 30, after PgDn twice

```text
ATTN 1  ag 3P-7D out            4 running   leads 2/5   14:02Z
PeerHub Monitor   [DB:env]   quota age 3m   refresh 30s        [Guide]
    cc 5H       ok      90%   -1    -     -/40m     14:01Z
  {seven further pool rows, ag 3P-7D out last}
RUNNING 4
  {four asks with owner, elapsed and result action}
SESSIONS 3                      STATE    CTX used/limit   ACTIVITY
  review#3fa2   peer cc         ACTIVE   80k/200k         5s
  review#9c1e   peer cc         ACTIVE   34k/200k         8s
  build         lead cx         idle     12k/128k         2m
> [-] unregistered leads 8
  {eight leads with last attributable ask}
  +108 retained (3 LOST)
SYSTEM {three rows}
SESSIONS 4/7 · rows 49-74/212 · arrows PgUp PgDn Home End · ? help · q quit
```

Help pane · `?`

```text
ATTN 1  ag 3P-7D out            4 running   leads 2/5   14:02Z
PeerHub Monitor   [DB:env]   quota age 3m   refresh 30s        [Guide]
HELP
  Up/Down row · PgUp/PgDn page · Home/End ends · Tab group
  Enter/Right open · Left collapse · e all folds · Esc back · q quit
POOLS  order: lowest 7D PACE first, unknown next, out last
  PACE(pp) = EVN-LEFT, 0 = even burn, <=-10 spend, >+20 rest!
  EXH/RESET ! = early · MARGIN = EXH-RESET · ? = too little data
SESSIONS  ACTIVE running ask with live process · idle seen <= 5m · LOST
  leads 2/5 = registered live leads with a running ask / all of them
HELP 1-9/9 · Esc back · q quit
```

Row detail · Enter on a retained session

```text
SESSIONS / retained / review#77b0   generation 2
  Liveness        retained          Basis           none
  Stored state    ACTIVE            Last seen       18d ago (11-20 09:14Z)
  Context         80k/200k          Current run     none observed
> [Close]
retained 104/108 · Esc back · q quit
```

## Supersedes

Rules in `docs/monitor.md` and design 07 that this design replaces. Each is rewritten in the same change as the code (work package F).

| Old rule | Where | New rule |
|---|---|---|
| Adaptive frame orders pools by state rank (`out` first) | `monitor_view.py:62–63` (behaviour since PR #654; `docs/monitor.md:122` already states PACE) | PACE order in every view; the doc line now holds without exception. |
| Compact POOLS gives priority "to parents and tighter child windows" under `POOLS_CAP` | `docs/monitor.md:124` | Cap counts rows, admits whole families, never splits one. |
| "Active session context has space reserved ahead of extra pools and history" | `docs/monitor.md:386` | POOLS fills to its cap first, then RUNNING, then active sessions. |
| "Active session context and running work take priority over RECENT" | `docs/monitor.md:421` | Kept, and extended: RECENT and retained shrink first; POOLS shrinks last. |
| Frame is "POOLS, SYSTEM, SESSIONS and WORK" | `docs/monitor.md:385` | POOLS, RUNNING, SESSIONS, SYSTEM, RECENT. `WORK` is renamed `RUNNING`. |
| `--expand` "lists every loaded pool" and clips with a hidden-rows note | `docs/monitor.md:390–392`, `:429` | On a live terminal `--expand` fits the height and scrolls; every row stays reachable. Static `--expand` is unchanged. |
| `POOLS_CAP` and `RUNNING_CAP` documented as 6 and 3 in round 1 of this design | round-1 table | Code values stand: `POOLS_CAP` 8, `RUNNING_CAP` 5, `RECENT_CAP` 5. Round-1 caps 6/12, 3/6, 8/24 are withdrawn. |
| Key table: Tab, arrows, Page keys, Enter, Space, Esc, Ctrl-C | `docs/monitor.md:449–455`, design 07 M3b | Adds Home, End, Left, Right, `e`, `?`, `q`. Arrows cross group boundaries. Tab moves by group, no longer by every target. |
| "The focused row is reversed" | `docs/monitor.md:457` | Reversed, plus a `>` marker in a reserved column. |
| Pool glossary only via Guide or `peerhub explain monitor-states` | `docs/monitor.md:391` | Also in the `?` help pane. |
| SESSIONS prints the stored mapping state | `docs/monitor.md:400–408`, design 07 M3b | STATE shows liveness. Stored state is in detail and JSON. Retained sessions are folded. |
| Header counts "leads with running asks" | round 1 of this design | `leads busy/total`. |
| `diag --monitor` is a flag that embeds the full monitor snapshot | `diag_cmd.py:69–70`, `:281–296` | Default is the 2 KB summary; `--monitor all` gives the former output. **Breaking for scripts that parse the embedded snapshot.** |
| `diag --json` lists streams with `total_streams` and `stream_sample` | `diag_cmd.py:531–532` | `streams: {total, by_state, sample}`; full list under `--all`. |
| `--pick` chooses by usable rate, then left | `diag_cmd.py:236–257` | Skips top tiers; peer order cx, ag, cc; then the old rule. |

Unchanged: `monitor --json` and watch NDJSON (schema 2.0, additive `liveness` fields only), snapshots, pipes, finite watch, dumb terminals, `--group` selection, pool row columns and width priority.

## First failing tests

44 new tests: 38 red on main and 6 pins that pass on main and must keep passing (numbered 1–38 below, plus two flag tests and four static-output pins listed after the tables). Files are under `tests/communication/diag/`. Each row names the entry point and the first assertion. Status was assigned by reading the code, since pytest could not be run in the authoring session; gate 0b confirms each label by running it.

### Order and height (D1)

| # | Test | Entry point · first assertion | Status |
|---|---|---|---|
| 1 | test_monitor_pool_order.py · `test_adaptive_frame_uses_pace_order` | `render_grouped_frame(payload, adaptive=True, tty=True)` with pools at PACE −18, −4, +24, unknown, `out` · pool names appear in exactly that order | red |
| 2 | same · `test_pace_order_is_identical_in_all_layouts` | parameterize compact, expand, adaptive, plain pipe · each order equals test 1's | red (adaptive) |
| 3 | same · `test_out_family_sorts_last_even_when_only_a_child_is_out` | `ordered_pools(rows)` · family with an `out` child is last | pin |
| 4 | same · `test_cap_admits_whole_families_only` | `limit_pool_families(ordered, 8)` with families of 2, 3, 4, 1 rows · result is the first two families, 5 rows | red (new function) |
| 5 | same · `test_first_family_larger_than_cap_is_shown_whole` | one family of 10 rows, cap 8 · 10 rows returned | red |
| 6 | test_monitor_budget.py · `test_blocks_claim_height_in_owner_order` | `build_document(..., layout="compact")` at height 30 · group sequence is POOLS, RUNNING, SESSIONS, SYSTEM, RECENT | red |
| 7 | same · `test_recent_and_retained_shrink_first` | heights 30 down to 8 · at each step the first block to lose a row follows the shrink order | red |
| 8 | same · `test_pools_survive_150_recent_asks` | 6 pool rows, 150 ended asks, height 30, adaptive · all 6 pool ids in `window()` | red |
| 9 | same · `test_hidden_families_fold_into_one_line` | 14 rows in 5 families · one `fold:pools` row reading `+8 pools (2 families)` | red |

### Sessions and leads (D2)

| # | Test | Entry point · first assertion | Status |
|---|---|---|---|
| 10 | test_monitor_context_coherence.py · `test_stored_active_18_days_old_is_retained` | actor projection in `monitor_read_model` · `liveness == "retained"`, `state == "ACTIVE"` | red |
| 11 | same · `test_running_ask_with_live_process_is_active` | handle in `active_handles`, process alive · `liveness == "active"`, basis `running_ask` | red |
| 12 | same · `test_idle_boundary_is_300_seconds_inclusive` | `last_seen` at 300 s and 301 s · `idle`, then `retained` | red |
| 13 | same · `test_overdue_dead_or_wrong_generation_is_never_active` | overdue row, `PROCESSES_DEAD`, wrong generation, future stamp · none is `active` | red |
| 14 | test_monitor_leads_view.py · `test_frame_lists_only_active_and_idle_sessions` | `build_document` with 3 live and 108 retained · 3 `actor:` rows and one `fold:retained` reading `+108 retained (3 LOST)` | red |
| 15 | same · `test_unregistered_leads_collapse_to_one_line` | 8 unregistered caller keys · one `fold:unregistered` row, no per-lead rows | red |
| 16 | same · `test_duplicate_labels_get_unique_id_suffix` | two actors labelled `review` · labels differ and each ends `#` plus an id prefix | red |
| 17 | same · `test_header_shows_leads_busy_over_total` | 5 registered live leads, 2 with running asks, 8 unregistered · header contains `leads 2/5` | red |
| 18 | test_monitor_context_view.py · `test_retained_block_pages_once_across_loaded_boundary` | stub 100/108 with a continuation · moving past row 100 triggers one read and yields 108 unique ids | red |
| 19 | test_diag_monitor_read_model.py · `test_json_keeps_state_and_adds_liveness` | `render_monitor_frame` JSON · `state` unchanged, `liveness` present, `schema_version == "2.0"` | red |

### Navigation and folds (D2, D3)

| # | Test | Entry point · first assertion | Status |
|---|---|---|---|
| 20 | test_monitor_viewport.py · `test_down_visits_every_row_of_every_group` | `ViewState(rows, height=10)` with 212 rows · 211 `handle("down")` calls visit every id once, in order | red |
| 21 | same · `test_page_and_home_end_clamp` | `handle("pgdn")` until the end, `home`, `end` · `focus_id` is last, first, last; no wrap | red |
| 22 | same · `test_focus_survives_tick_among_lookalike_rows` | two rows whose text differs only in digits · focus on the second, then `update(rows)` · `focus_id` is still the second | red (K2) |
| 23 | same · `test_expand_fits_terminal_height` | `layout="expand"`, 212 rows, height 30 · `len(paint().splitlines()) == 30` and footer shows `/212` | red |
| 24 | same · `test_fold_toggles_by_key_and_keeps_rows_reachable` | Enter on `fold:retained`, walk down, Left · rows appear, all reachable, then collapse | red |
| 25 | same · `test_click_on_fold_line_equals_enter` | `handle("click:R:C")` on the fold line · same rows as test 24 after Enter | red |
| 26 | same · `test_help_pane_shows_pool_legend_and_returns` | `handle("?")` · pane contains `PACE(pp)`; `esc` restores `focus_id` and `top` | red |
| 27 | same · `test_removed_focus_row_moves_to_next_neighbor` | `update` without the focused id · focus is the next surviving id | red |

### Windows key path (D3a)

| # | Test | Entry point · first assertion | Status |
|---|---|---|---|
| 28 | test_console_keys.py · `test_windows_vk_records_decode_every_navigation_key` | `KeyReader(kernel=FakeKernel32(...)).wait(0)` with VK records · keys are tab, down, pgdn, pgup, home, end, left, right | red (Home/End/Left/Right) |
| 29 | same · `test_windows_vt_character_records_decode` | mode has 0x0200 stuck on, records carry `ESC [ B` and `ESC [ 6 ~` as characters · keys are down, pgdn | red (K1) |
| 30 | same · `test_install_clears_vt_input_and_reads_back` | `_install` with initial mode 0x0207 · mode set without 0x0200, 0x0002, 0x0004, and `GetConsoleMode` called after | red |
| 31 | same · `test_repeat_count_emits_one_key_per_repeat` | one VK_DOWN record with `wRepeatCount=3` · three `down` keys | red |
| 32 | same · `test_split_escape_sequence_across_reads` | incremental decoder fed `ESC`, `[`, `6`, `~` in four reads · one `pgdn`; a lone ESC after 30 ms gives `esc` | red |
| 33 | same · `test_mode_restored_on_every_exit_path` | `q`, Ctrl-C, render error, failed `SetConsoleMode` · final mode equals the saved mode | red (failed-set path) |
| 34 | same · `test_key_trace_names_the_failing_stage` | trace on, with open failure, dropped record, reverted focus · stderr names open, decode, apply; contains no typed text | red |
| 35 | same · `test_trace_is_silent_by_default` | trace off · stderr empty | pin |

### AI diag (D4)

| # | Test | Entry point · first assertion | Status |
|---|---|---|---|
| 36 | test_diag_plan_budget.py · `test_plan_text_within_2400_bytes_with_required_lines` | `run_diag` text on `diag_plan_fixture` · `len(out.encode()) <= 2400`; lines start HOST, RUN, ALERT, POOL, PICK; every ALERT contains `->` | red |
| 37 | same · `test_plan_json_within_6000_bytes_exact_keys` | `--plan --json` · size ≤ 6000; top-level key set equals the table; no pool `ref` twice; no `n/a` pool; `left_pct` equals the stored float; `resets_at` parses as UTC | red |
| 38 | same · `test_plan_monitor_summary_within_2048_bytes` | `--plan --json --monitor` · size ≤ 2048; key set equals the example; `--monitor all` contains `selected_groups` | red |

Kept pins, existing tests that must stay green and are not counted above: `test_no_input_handler_for_pipes_and_dumb_terminals`, `test_input_repaints_at_once_without_reading_the_store_and_cleans_up` (covers round-1 test 5), the plain and frame goldens for static output, and `test_pools_use_parent_pace_keep_the_tree_and_cap_the_tail` (its cap assertions move to tests 4 and 5). Four further pins are written new, in existing files: static `--expand` snapshot bytes unchanged, pipe output has no focus escapes, `monitor --json` key set unchanged apart from `liveness*`, and `--pick` output shape unchanged. With tests 3 and 35 they make the 6 pins.

`--pick` and bare `--json` get one red test each in WP E (`test_pick_skips_top_tier_and_orders_cx_ag_cc`, `test_bare_json_summarizes_streams`). With the 36 red tests in the tables they make the 38.

## Traceability

`audit id` is empty until gate 0b (see Inputs).

| Requirement | audit id | Section | Tests |
|---|---|---|---|
| D1 PACE order in every view | | D1 Order; Diagnosis 1 | 1, 2, 3 |
| D1 `out` pools last | | D1 Order | 1, 3 |
| D1 restore and pin the #654 regression | | Diagnosis 1 | 1, 2 |
| D1 cap 8, by family, never split | | D1 Cap by family | 4, 5, 9 |
| D1 height order, RECENT and retained shrink first | | D1 Height order | 6, 7, 8 |
| D2 active sessions only, `+N retained` | | D2 What the frame lists | 14 |
| D2 liveness on screen, stored state in detail and JSON | | D2 Liveness | 10–13, 19 |
| D2 unregistered leads in one line | | D2 | 15 |
| D2 id suffix on duplicate labels | | D2 | 16 |
| D2 leads busy/total | | D2 | 17 |
| D2 folded content fully reachable, keyboard and mouse | | D2 Everything folded | 18, 24, 25 |
| D3 `--expand` fits the height | | D3 | 23 |
| D3 arrows, PgUp/PgDn, Home/End through every row | | D3 Key map | 20, 21 |
| D3 `[?]` help pane with pool legend | | D3 Help pane | 26 |
| D3 Windows key path diagnosed, trace and fake console | | Diagnosis 2; D3a | 28–35 |
| D4 host line with GPU and version | | D4 Text | 36 |
| D4 per-peer used/cap | | D4 Text, JSON | 36, 37 |
| D4 alerts with next action | | D4 | 36, 37 |
| D4 JSON without duplicates or n/a, full precision | | D4 JSON | 37 |
| D4 `--pick` tiers and peer order | | D4 `--pick` | pick test |
| D4 relative and absolute times, `resets_at` | | D4 | 36, 37 |
| D4 bare `--json` summary, `--all` | | D4 Bare | bare-json test |
| D4 token budgets | | D4 Budgets | 36, 37, 38 |
| R1 PACE diagnosis, examples fixed | | Diagnosis 1; Screen examples | 1, 2 |
| R2 trace as gate 0; duplicate-key focus | | D3a; Diagnosis 2 (K2) | 22, 34 |
| R3 red/pin labels, split tests, named API | | First failing tests | all |
| R4 supersedes list | | Supersedes | — |
| R5 cap by family | | D1 | 4, 5 |
| R6 file ownership | | Work packages | — |
| Nit: ACTIVE names its fields | | D2 Liveness | 11, 13 |
| Nit: WORK vs RUNNING | | D1 Naming; Supersedes | 6 |

## Work packages and gates

Each source and test file has one owner. Nobody edits a file outside their row.

| WP | Owns | Depends on | Acceptance |
|---|---|---|---|
| 0a · Key trace | trace hooks in `peerhub/_console.py` (handed to A afterwards), `fake_console.py`, tests 34–35 | none | Owner runs the procedure on the affected Windows Terminal and attaches the trace. Gate: the trace names K1, K2, K3 or a new cause. |
| 0b · Audit mapping | this doc only | read access to `monitor-reqs.md` | Every not-done or partial audit item has a row in Traceability with a test. Each red/pin label confirmed by a pytest run. |
| A · Input transport | `peerhub/_console.py`, `test_console_keys.py` | 0a | Tests 28–33. Independent Windows review, including a real mode-restore check after `q`, Ctrl-C and a forced exception. |
| B · Actor evidence | `peerhub/extensions/monitor_read_model.py`, `monitor_activity.py`, `monitor_sessions.py`, `monitor_queries.py`; `test_monitor_context_coherence.py`, `test_diag_monitor_read_model.py` | none | Tests 10–13, 19. Review of scope, the 300 s bound and unchanged JSON. |
| C · Order and document | `peerhub/cli/monitor_format.py`, `monitor_view.py`, `monitor_quota_view.py`, `monitor_compact.py`, `monitor_expanded.py`, `monitor_recent_view.py`, `monitor_running_view.py`, `monitor_leads_view.py`, new `monitor_viewport.py` (`build_document` half); `test_monitor_pool_order.py`, `test_monitor_budget.py`, `test_monitor_leads_view.py`, `test_monitor_context_view.py` | B for tests 14–18 | Tests 1–9, 14–18. Tests 1–5 can land first as a standalone regression fix. Static goldens unchanged. |
| D · Viewport and focus | `peerhub/cli/monitor_focus.py`, `monitor_viewport.py` (`ViewState` half, after C's first merge), `peerhub/cli/monitor.py`; `test_monitor_viewport.py`, `test_monitor_focus.py`, `test_monitor_live_refresh.py` | A, C | Tests 20–27 through the real live loop with `FakeKernel32`. Existing focus tests migrated or kept as pins. |
| E · Diag view | `peerhub/cli/diag_cmd.py`, plan modules it imports; `test_diag_plan_budget.py` and the existing `test_diag_plan_*.py` | C's `ordered_pools` for order | Step 1: record baseline sizes on the fixture in the test file. Then tests 36–38 and the two flag tests. |
| F · Docs | `docs/monitor.md`, design 07 note, `test_monitor_order_docs.py` | C, D, E | Every Supersedes row applied. Doc tests green. |

Order: 0a and 0b first, in parallel with B and C tests 1–5. Then A, C, E. Then D. Then F. The lead owns the integration review, the Windows host gate and the release decision. The main risk is leaving a user's console in a changed input mode after a failure, which test 33 and the host check in A cover.

## Open questions

| # | Question | Default if unanswered |
|---|---|---|
| 1 | Which cause does the owner's trace show? | Ship K1–K3. Open a follow-up only if the trace shows a fourth cause. |
| 2 | Where does SYSTEM sit? D1 does not list it. | One summary line after active sessions, shrinking after RECENT and retained. |
| 3 | What defines a "top tier" for `--pick`? The audit likely says; it was not readable here. | The costliest model class per peer, read from profile configuration, overridable with `--tier top`. |
| 4 | `--monitor` default changes from full snapshot to summary. Is a breaking change acceptable in a minor release? | Yes, with a release note and `--monitor all` as the one-flag restore. |
| 5 | Is 300 s right for `idle` on long quiet sessions? | Start at 300 s and review false-retained cases after one release. |

## Lead decisions on open questions (2026-12-08)

Taken as recommended defaults under the owner's standing rule; the owner may override.

1. Key defect: implement fixes for K1-K3 and the key trace in the same package; the live Windows Terminal check runs in the NW workspace and the owner's terminal after release.
2. SYSTEM: one line after active sessions.
3. Top tier for `--pick`: profiles marked opt-in or top tier in the profile configuration.
4. `--monitor` defaults to the summary; `--monitor all` restores the full projection. The owner approved the summary default (D4).
5. Idle bound: 300 s.
