# Monitor TUI and AI diag view · order, navigation, folding and token budget

**8 December residual audit:** this remains the canonical monitor pre-TDD design. At main `5b80943f66844eff85669a9a6c61ae82ceccd303`, its proposed tests 1–50 are acceptance plans, not newly executed evidence. Issue [#779](https://github.com/greatgc-flow/peerhub/issues/779) and I779-1–6 map here; the consolidated [RT26–RT28](06-phase-e.md#red-first-acceptance-catalog) add the exact 50-row / six-pool / 108-session / 150-recent regression and evidence-level distinction. The existing A–H ownership and host-capture decision remain authoritative. The earlier 6–7 December statuses in other roadmap files do not supersede this design.

8 December 2026 · round 3, final (the build starts from this version) · follow-on to [design 07, M3b](07-monitor-and-fixes.md#m3b--focus-and-input). Scope stops just before TDD: decisions, contracts, mockups, first failing tests and work packages. Line references are to this worktree (`ef142b37`).

A lead opening `peerhub monitor` must see the pool to spend first, tell a live session from retained history, and reach every row with the keyboard. An agent running `peerhub diag --plan` must get the same decision in a few hundred tokens.

**Inputs and their limits.** This revision applies the round-1 review (R1–R6 and both nits), the owner decisions of 2026-12-08 (D1–D4) and the five required changes of the final review (F1–F5). There is no further review round. Two inputs were not available in any authoring session and are stated here so that nobody reads more into the doc than it contains:

- The requirements audit `monitor-reqs.md` was read at gate 0b. All `audit id` cells in the [traceability table](#traceability) are filled from audit §§1 and 6b; R3, R4 and R6 are design-process items with no audit id. Gate 0b is done (2026-12-08).
- `peerhub diag` could not be executed, so the diag byte sizes on main are not measured here. The only baseline figure is the owner's "8 KB". The budgets in [AI diag view](#d4--ai-diag-view) are targets pinned by tests; the first step of work package E records the measured baseline on the shared fixture.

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

The owner reported no movement, even between visible rows, on Windows Terminal (0.34.0). Reading the code gives three independent defects. Each is real whichever one the owner hit. The host capture (package H, after release) says which one it was.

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
| compact, adaptive, pipes | none since owner 2026-12-12 (was 8 rows, `POOLS_CAP`) | `RUNNING_CAP` 5, active sessions 6, RECENT `RECENT_CAP` 5, retained 0 (fold line only) |

**Owner update 2026-12-12.** POOLS is open by default in every layout. Only the user's own fold (Left, `e`) closes it. The compact cap and the height fit no longer fold or trim POOLS rows. A printed frame that physically cannot hold every row still cuts whole families from the tail after the other blocks have closed. This supersedes the cap row above and the "POOLS families from the tail last" step below (`R-monitor-pools-open`).
| `--expand` | none: every loaded family is in the document | every row of every group is in the document; the terminal shows a window of it |

**Height order.** Blocks claim rows in this order, and give them back in the reverse order:

1. Header (ATTN line, status line) and the one-line footer.
2. POOLS, every family (open by default since owner 2026-12-12).
3. RUNNING, overdue first.
4. Active sessions.
5. SYSTEM, one summary line (see open question 2).
6. RECENT.
7. Retained sessions.

When the frame is short: retained gives up its rows first (down to its fold line), then RECENT (down to its heading with a count), then SYSTEM, then active sessions and RUNNING down to one row plus a fold line each. POOLS does not shrink (owner 2026-12-12). A heading with a count never disappears while its group has data.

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
peerhub/cli/monitor_document.py                         (new, package C)
  Row(id, group, kind, text, fold=None)                 kind: heading | row | fold | action
  build_document(payload, facts, *, layout, width, height=None, folds=None) -> list[Row]

peerhub/cli/monitor_viewport.py                         (new, package D)
  ViewState(rows, height, *, load_more=None)            .top .focus_id .folds .pane
  ViewState.handle(key) -> bool                         True when a repaint is needed
  ViewState.window() -> list[Row]                       exactly the rows painted
  ViewState.paint() -> str
  ViewState.update(rows, *, height)                     tick or resize, keeps focus_id
```

`build_document` is the height-fitting entry point. `height` is the terminal height in rows: with a number, the default folds follow the D1 height order for that height; with `None` (pipes and snapshots) nothing is fitted to a height. `folds` holds the user's open and closed blocks and wins over the defaults. Tests 6–8 call it with `height=` and need no `ViewState`.

`load_more(group)` is the one store read a key can cause. `ViewState` calls it once when focus moves onto the last loaded row of a block whose heading reports more rows in the store, and the live loop answers with the scoped page read from package B.

Row ids are scoped and never parsed from text: `pool:<peer>:<pool_ref>`, `gpu:<index>`, `ask:<ask_id>`, `actor:<scoped key>`, `fold:<group>`, `head:<group>`. This removes K2.

**`--expand` fits the terminal.** It opens every fold and pins the two header lines and the footer. The body scrolls.

**Static output.** Piped or snapshot `--expand` stays the full static text: every row of the document, no height fit, no window, no footer, no focus marker and no escape sequences. Its content is not byte-identical to main, because D1 and D2 change it: the `RUNNING` heading, the block order, the liveness STATE and the fold lines for retained sessions and unregistered leads. Package C regenerates the affected goldens and the diff is reviewed there. Two properties are pinned apart from the goldens: static `--expand` is complete (test 47), and pipe output has the compact caps, no escapes and no input handler (test 48).

**Key map.**

| Key | Action |
|---|---|
| Up, Down | Previous or next row of the document, across group boundaries. The window scrolls at its edge. |
| PgUp, PgDn | Move by the body height. Clamp at the ends. |
| Home, End | First or last row of the document. |
| Tab, Shift-Tab | Next or previous group heading, wrapping. Header targets (ATTN, DB, Guide) come first. `[?]` and `[Tokens]` are opened from their headings. |
| Right, Enter, Space | Open the focused fold, row detail or action. |
| Left | Collapse the block, or go to its heading. |
| `e` | Expand or collapse all folds. |
| `?` | Open the help pane. Also reached by Enter on `[?]` in the POOLS heading. |
| Esc | Close the help or detail pane and return to the same row. No effect at the overview. |
| `q`, Ctrl-C | Exit and restore the terminal. |

Inside a pane, arrows scroll by a line, PgUp/PgDn by a body height, and Home/End reach its ends.

**Help pane.** It holds the key map above, the pool legend from `docs/monitor.md:103` (PACE sign and bands, `EXH/RESET`, `MARGIN`, `?`, `EVN`), the three liveness values and the meaning of `leads busy/total`. It is the only place the legend is guaranteed at any width.

**DB and Tokens detail.** Both targets of design 07 M3b stay, as panes of the same viewport. Enter on `[DB:<source>]` opens the DB detail: resolved path, source (`env`, config, default or override), schema version, size, read status with any store warning, and the read time. Enter on `[Tokens]` in the SESSIONS heading opens the usage detail: TOKENS per profile and USAGE per session, with cache share and sampling coverage. Content comes from the existing detail renderers; this design changes only how the panes scroll and close (tests 43, 44).

**Focus marker.** The focused row keeps reverse video and gains a plain `>` in a reserved first column, so focus is visible with colour off.

**Footer.** One line: `POOLS 3/14 · rows 12–37/212 · ↑↓ PgUp PgDn Home End · ? help · q quit`. It is dropped before the last body line.

**Tick and resize.** `update` keeps `focus_id`. If that row is gone, focus goes to the next surviving row in the previous order, then the previous one, then the group heading. Keys repaint from cached rows without reading the store; the one exception is the `load_more` page read above. Refresh deadlines are unchanged.

### D3a · Windows key path: fix and trace gated on the fake console, host capture after release

**The trace.** `PEERHUB_MONITOR_KEY_TRACE=1` keeps a bounded in-memory log (256 events) and prints it to stderr after the terminal is restored. Default runs write nothing.

| Stage | Written by | Recorded |
|---|---|---|
| open | reader (`_console.py`) | reader opened or the reason it did not; backend (`win-records`, `win-vt`, `posix`); input mode before, requested and read back |
| read | reader | wait result; read ok/count/error; per record: type, down, repeat, VK if it is a navigation key, otherwise `char` or an allowlisted VT token (`CSI A`, `CSI 6~`, ...) |
| decode | reader | key name emitted, or `dropped` |
| apply | live-loop hook (`monitor.py`) | cause (`key:<name>`, `tick` or `resize`); focus row and `top` before and after; body height; whether a repaint was issued and the running repaint count |

**Live-loop hook.** K2 and K3 happen outside the reader, so the reader cannot record them. `KeyTrace` lives in `_console.py` and the live loop calls `trace.view(cause, before, after, repainted)` at three points: after a key is applied to `ViewState`, after a tick `update`, and after a resize. With the trace off the call is a no-op.

**Opaque row ids.** A document row id contains a peer, pool, actor or ask id, so the trace never stores one. `KeyTrace` replaces each id with `r<n>`, numbered by first appearance in the run (`r1`, `r2`, ...), and adds the row kind (`heading`, `row`, `fold`, `action`). The mapping stays in memory and is never printed. Typed characters, row text, labels and identities are never recorded.

Procedure: start the watch, press Tab, Down, Down, PgDn, PgDn, then `q`. Reading: no records means open or delivery failed (K-open); records with `dropped` mean K1; a focus row that changes on `key:down` and reverts on the next `tick` means K2; a changed focus row with an unchanged `top` at the frame edge means K3.

**Gates.** The fix does not wait for a capture. K1–K3 are defects on any reading of the trace, and package A is gated on the fake-console tests 28–35 alone. The live capture on the affected Windows Terminal is package H: it runs after release in the NW workspace and on the owner's terminal (lead decision 1), gates no package, and decides only whether a fourth cause exists (open question 1).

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
| `diag --plan --json --monitor` (summary) | ≤ 500 tokens | ≤ 2,000 | owner: about 8 KB |
| `diag --json` (bare) | ≤ 1,000 tokens | ≤ 4,000 | to be recorded |

Every pin is taken on the complete standard output of the command, final newline included, not on one section of it. Under the formula 2,000 bytes is exactly 500 tokens; 2,048 bytes would be 512.

**Text, `diag --plan`.** Fixed line kinds, in this order:

```text
HOST  peerhub 0.34.0 (0.35.0 available: peerhub update)  CPU 33%  RAM 18/32G  GPU0 72% 8/12G
RUN   4/8   cx 1/3   ag 0/2   cc 3/3
START cx allowed: within pact
START ag allowed: within pact
START cc deferred: at cap 3/3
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
USABLE 3/8 profiles: cx.default cx.fast ag.default
```

- `HOST`: version, upgrade state (`current`, `X available: peerhub update`, or `check failed`), CPU, RAM, one item per GPU.
- `RUN`: running/cap for the host, then used/cap per peer.
- `START`: the workspace pact's start admission, one line per peer in today's wording (`peerhub/cli/diag_cmd.py:379–381`). The lines move from after the plan to after `RUN`. They are printed only when a pact is configured.
- `USABLE`: always the last line. It gives usable/total profiles, then the usable names in `--pick` order, so the first name is the `PICK`. A profile is usable when it is eligible, its limiting pool says `use` or `ok`, and its peer's start is not deferred. More than six names end in `+N`. With none usable it reads `USABLE 0/8 profiles; next: cx 5H resets in 2h10m (16:12Z)`.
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
| `start_admission` | `{<peer>: {allowed, reason}}` as today (`diag_cmd.py:404–405`), or `null` when no pact is configured |
| `alerts[]` | `{code, subject, severity, action}` |
| `pools[]` | `{ref, peer, parent, state, left_pct, pace_pp, resets_at, resets_in_s, action}` |
| `profiles[]` | `{name, pools[] (refs only), eligible, usable_pct, tier}` |
| `pick` | `{profile, pool, reason}` or `null` |
| `usable[]` | usable profile names in `--pick` order, the same set as the `USABLE` line, never truncated |
| `omitted` | `{na_pools, streams}` counts |

Each pool appears once, and profiles refer to it by `ref`. `n/a` pools are dropped and counted. `left_pct` and `pace_pp` keep stored precision, with no rounding. `resets_at` is absolute ISO-8601 UTC and `resets_in_s` is integer seconds at `read_at`.

**JSON summary, `diag --plan --json --monitor`.** Decision fields only, as rows under a column header to save keys:

```json
{"v":"2.0","at":"2026-12-08T14:02:00Z",
 "run":[4,8],"peers":{"cx":[1,3],"ag":[0,2],"cc":[3,3]},"leads":[2,5],
 "start_deferred":{"cc":"at cap 3/3"},
 "alerts":[["cc_at_cap","cc","queue or use cx"]],
 "pool_cols":["ref","state","left_pct","pace_pp","resets_in","resets_at","action"],
 "pools":[["cx:7D","ok",62.4,-18.0,"3d4h","2026-12-11T18:00:00Z","use"]],
 "pools_omitted":0,"pick":["cx.default","cx:7D"],
 "usable":["cx.default","cx.fast","ag.default"],
 "more":["--monitor capacity","--monitor activity","--monitor sessions","--monitor system","--monitor all"]}
```

`start_deferred` lists only the peers whose start the pact defers, each with its reason; `{}` means every start is allowed or no pact is configured. Pools are capped at 12 rows in D1 order, with the rest counted in `pools_omitted`. Drill-down: `--monitor GROUP` returns that group of the schema-2.0 monitor snapshot, and `--monitor all` returns today's full snapshot. `--monitor` becomes `nargs="?"` with `const="summary"`.

**Bare `diag --json`.** Streams become `{"total": 40, "by_state": {...}, "sample": [first five ids]}`. `--all` returns the full dump, and in text mode lists `n/a` pools. The 4,000-byte ceiling is asserted on the complete output of `diag --json` on the fixture, so any other section that grows past the budget fails the same test (test 40).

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
SESSIONS 3 [Tokens]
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
SESSIONS 3 [Tokens]             STATE    CTX used/limit   ACTIVITY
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
| "Active session context has space reserved ahead of extra pools and history" | `docs/monitor.md:386` | POOLS fills first (every family since owner 2026-12-12), then RUNNING, then active sessions. |
| "Active session context and running work take priority over RECENT" | `docs/monitor.md:421` | Kept, and extended: RECENT and retained shrink first. POOLS does not shrink; it is open by default (owner 2026-12-12). |
| Frame is "POOLS, SYSTEM, SESSIONS and WORK" | `docs/monitor.md:385` | POOLS, RUNNING, SESSIONS, SYSTEM, RECENT. `WORK` is renamed `RUNNING`. |
| `--expand` "lists every loaded pool" and clips with a hidden-rows note | `docs/monitor.md:390–392`, `:429` | On a live terminal `--expand` fits the height and scrolls; every row stays reachable. Static `--expand` stays complete and unclipped; its goldens are regenerated for the D1 and D2 content changes. |
| `POOLS_CAP` and `RUNNING_CAP` documented as 6 and 3 in round 1 of this design | round-1 table | Code values stand: `POOLS_CAP` 8, `RUNNING_CAP` 5, `RECENT_CAP` 5. Round-1 caps 6/12, 3/6, 8/24 are withdrawn. |
| Key table: Tab, arrows, Page keys, Enter, Space, Esc, Ctrl-C | `docs/monitor.md:449–455`, design 07 M3b | Adds Home, End, Left, Right, `e`, `?`, `q`. Arrows cross group boundaries. Tab moves by group, no longer by every target. |
| "The focused row is reversed" | `docs/monitor.md:457` | Reversed, plus a `>` marker in a reserved column. |
| Pool glossary only via Guide or `peerhub explain monitor-states` | `docs/monitor.md:391` | Also in the `?` help pane. |
| SESSIONS prints the stored mapping state | `docs/monitor.md:400–408`, design 07 M3b | STATE shows liveness. Stored state is in detail and JSON. Retained sessions are folded. |
| Header counts "leads with running asks" | round 1 of this design | `leads busy/total`. |
| `diag --monitor` is a flag that embeds the full monitor snapshot | `diag_cmd.py:69–70`, `:281–296` | Default is the 2,000-byte summary; `--monitor all` gives the former output. **Breaking for scripts that parse the embedded snapshot.** |
| `diag --json` lists streams with `total_streams` and `stream_sample` | `diag_cmd.py:531–532` | `streams: {total, by_state, sample}`; full list under `--all`. |
| `--pick` chooses by usable rate, then left | `diag_cmd.py:236–257` | Skips top tiers; peer order cx, ag, cc; then the old rule. |
| `START` admission lines follow the plan text | `diag_cmd.py:414–415` | They follow `RUN`. The last line of `diag --plan` is always `USABLE`. |
| Static goldens are byte-stable across this work | round 2 of this design | Goldens touched by D1 and D2 are regenerated in package C. Completeness of static `--expand` and pipe behaviour are pinned as properties (tests 47, 48). |

Unchanged: `monitor --json` and watch NDJSON (schema 2.0, additive `liveness` fields only), finite watch, dumb terminals, `--group` selection, pool row columns and width priority. Snapshots and pipes keep their behaviour (static, complete for `--expand`, compact caps for pipes, no escapes, no input handler); their text changes only where D1 and D2 say so.

## First failing tests

50 new tests, numbered 1–50: 44 red on main and 6 pins that pass on main and must keep passing (3, 35, 47–50). Files are under `tests/communication/diag/`. Each row names the entry point and the first assertion. Status was assigned by reading the code, since pytest could not be run in the authoring session. The owner of each test confirms its label as the first step of their package, once the test exists: run it on main, record red or pin in the pull request, and report a mismatch to the lead before implementing.

### Order and height (D1)

| # | Test | Entry point · first assertion | Status |
|---|---|---|---|
| 1 | test_monitor_pool_order.py · `test_adaptive_frame_uses_pace_order` | `render_grouped_frame(payload, adaptive=True, tty=True)` with pools at PACE −18, −4, +24, unknown, `out` · pool names appear in exactly that order | red |
| 2 | same · `test_pace_order_is_identical_in_all_layouts` | parameterize compact, expand, adaptive, plain pipe · each order equals test 1's | red (adaptive) |
| 3 | same · `test_out_family_sorts_last_even_when_only_a_child_is_out` | `ordered_pools(rows)` · family with an `out` child is last | pin |
| 4 | same · `test_cap_admits_whole_families_only` | `limit_pool_families(ordered, 8)` with families of 2, 3, 4, 1 rows · result is the first two families, 5 rows | red (new function) |
| 5 | same · `test_first_family_larger_than_cap_is_shown_whole` | one family of 10 rows, cap 8 · 10 rows returned | red |
| 6 | test_monitor_budget.py · `test_blocks_claim_height_in_owner_order` | `build_document(..., layout="compact", height=30)` · group sequence is POOLS, RUNNING, SESSIONS, SYSTEM, RECENT | red |
| 7 | same · `test_recent_and_retained_shrink_first` | `build_document(..., height=h)` for h from 30 down to 8 · at each step the first block to lose a row follows the shrink order | red |
| 8 | same · `test_pools_survive_150_recent_asks` | 6 pool rows, 150 ended asks, `build_document(..., layout="compact", height=30)` · 6 `pool:` rows and no `fold:pools` row | red |
| 9 | same · `test_families_past_the_old_cap_stay_open` (was `test_hidden_families_fold_into_one_line`) | 14 rows in 5 families · all 14 `pool:` rows and no `fold:pools` row (owner 2026-12-12) | red |
| 47 | test_monitor_expand_rich.py · `test_static_expand_is_complete_and_unwindowed` | `build_document(..., layout="expand", height=None)` and the piped `--expand` text, 14 pools and 111 actors · every loaded pool and actor has a line; no footer, no `>` marker, no escape sequence; line count does not depend on terminal height | pin (property, not bytes) |
| 48 | test_monitor_view.py · `test_pipe_output_is_compact_static_and_has_no_input` | `render_grouped_frame(payload, tty=False)` · at most `POOLS_CAP` pool rows, no escape sequence, no focus marker, and no key reader is opened | pin |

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
| 18 | test_monitor_sessions_paging.py (new) · `test_retained_page_read_is_scoped_and_continues_once` | `read_retained_page(scope, cursor)` in `monitor_sessions`, store with 108 retained rows in the scope and 20 in another, first page 100 · one continuation read returns the other 8, 108 unique ids in all, none from the other scope, and the cursor is then exhausted | red (new entry point) |
| 19 | test_diag_monitor_read_model.py · `test_json_keeps_state_and_adds_liveness` | `render_monitor_frame` JSON · `state` unchanged, `liveness` present, `schema_version == "2.0"` | red |
| 49 | same · `test_monitor_json_key_set_is_unchanged` | `monitor --json` on the shared payload · top-level and per-group key sets equal the recorded sets; after package B the only additions are `liveness` and `liveness_basis` on actor rows | pin |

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
| 43 | same · `test_db_detail_shows_path_source_and_schema` | Tab to `[DB:env]`, `handle("enter")` · pane contains the resolved path, the source and the schema version; `esc` restores `focus_id` and `top` | red |
| 44 | same · `test_tokens_detail_opens_from_sessions_heading` | Enter on `[Tokens]` in the SESSIONS heading · pane contains a TOKENS row per profile and scrolls with `pgdn`; `esc` returns to the heading | red |
| 46 | same · `test_down_across_loaded_boundary_loads_one_page` | `ViewState(rows, height=10, load_more=stub)` with `retained 100/108 loaded` open · `down` onto row 100 calls `load_more("retained")` exactly once; after `update` 108 unique ids are visited and further `down` calls read nothing | red |

### Windows key path (D3a)

| # | Test | Entry point · first assertion | Status |
|---|---|---|---|
| 28 | test_console_keys.py · `test_windows_vk_records_decode_every_navigation_key` | `KeyReader(kernel=FakeKernel32(...)).wait(0)` with VK records · keys are tab, down, pgdn, pgup, home, end, left, right | red (Home/End/Left/Right) |
| 29 | same · `test_windows_vt_character_records_decode` | mode has 0x0200 stuck on, records carry `ESC [ B` and `ESC [ 6 ~` as characters · keys are down, pgdn | red (K1) |
| 30 | same · `test_install_clears_vt_input_and_reads_back` | `_install` with initial mode 0x0207 · mode set without 0x0200, 0x0002, 0x0004, and `GetConsoleMode` called after | red |
| 31 | same · `test_repeat_count_emits_one_key_per_repeat` | one VK_DOWN record with `wRepeatCount=3` · three `down` keys | red |
| 32 | same · `test_split_escape_sequence_across_reads` | incremental decoder fed `ESC`, `[`, `6`, `~` in four reads · one `pgdn`; a lone ESC after 30 ms gives `esc` | red |
| 33 | same · `test_mode_restored_on_every_exit_path` | `q`, Ctrl-C, render error, failed `SetConsoleMode` · final mode equals the saved mode | red (failed-set path) |
| 34 | same · `test_key_trace_names_the_failing_stage` | `KeyReader` with the trace on, an open failure, then a dropped record · stderr names the `open` and `decode` stages; it contains no typed character | red |
| 35 | same · `test_trace_is_silent_by_default` | trace off · stderr empty | pin |
| 45 | test_monitor_live_refresh.py · `test_live_loop_trace_records_focus_scroll_and_repaint` | real live loop on `FakeKernel32`, trace on, keys down and pgdn, one tick, one resize · `apply` events with cause `key:down`, `key:pgdn`, `tick`, `resize`, each with focus row and `top` before and after and a repaint count; every row reference matches `r\d+`; stderr contains no peer, pool, actor or ask id of the fixture | red |

### AI diag (D4)

| # | Test | Entry point · first assertion | Status |
|---|---|---|---|
| 36 | test_diag_plan_budget.py · `test_plan_text_within_2400_bytes_with_required_lines` | `run_diag` text on `diag_plan_fixture` · `len(out.encode()) <= 2400`; lines start HOST, RUN, ALERT, POOL, PICK; every ALERT contains `->` | red |
| 37 | same · `test_plan_json_within_6000_bytes_exact_keys` | `--plan --json` · size ≤ 6000; top-level key set equals the table; no pool `ref` twice; no `n/a` pool; `left_pct` equals the stored float; `resets_at` parses as UTC | red |
| 38 | same · `test_plan_monitor_summary_within_2000_bytes` | complete stdout of `--plan --json --monitor` · size ≤ 2000; key set equals the example; `--monitor all` contains `selected_groups` | red |
| 39 | same · `test_pick_skips_top_tier_and_orders_cx_ag_cc` | `--pick` on the fixture · the profile is not a top-tier one, and equal candidates resolve cx, then ag, then cc; `--tier top` admits the top tier | red |
| 40 | same · `test_bare_json_within_4000_bytes_and_summarizes_streams` | complete stdout of `diag --json` on the fixture · `len(out.encode()) <= 4000`; `streams` has exactly `total`, `by_state`, `sample` with five ids; `--all` lists all 40 | red |
| 41 | same · `test_plan_keeps_start_admission` | fixture with a pact that defers cc · text has one `START` line per peer between `RUN` and the first `ALERT`; `--plan --json` has `start_admission.cc.allowed == False`; the summary has `start_deferred == {"cc": ...}`; without a pact there is no `START` line and `start_admission is None` | red |
| 42 | same · `test_plan_text_ends_with_usable_line` | `diag --plan` text · the last line starts `USABLE`, its count is usable/total, its first name equals the `PICK` profile, and the names equal `usable[]` of the JSON; with nothing usable it reads `USABLE 0/8` and names the next reset | red |
| 50 | same · `test_pick_output_shape_is_unchanged` | `diag --plan --pick` stdout on the fixture · one line in today's `profile pool=... left=...` shape, no `START` or `USABLE` line | pin |

The byte assertions in 36–38 and 40 measure the complete standard output of the command.

Existing tests that must stay green and are not counted above: `test_no_input_handler_for_pipes_and_dumb_terminals`, `test_input_repaints_at_once_without_reading_the_store_and_cleans_up` (covers round-1 test 5) and `test_pools_use_parent_pace_keep_the_tree_and_cap_the_tail` (its cap assertions move to tests 4 and 5).

**Goldens.** The plain and frame goldens (`test_monitor_plain_golden.py`, `test_monitor_frame_golden.py`, `tests/communication/fixtures/monitor/frames.json`) are not byte pins for this work. Those that show a `WORK` heading, the old block order, a stored session STATE, per-session floods or the state-rank pool order are regenerated in package C, in the same pull request as the change that moves them, and each regenerated frame is reviewed line by line against D1 and D2. A golden that these decisions do not touch must not change. What stays fixed across the work is pinned by properties instead: tests 47 and 48.

## Traceability

Audit ids were filled at gate 0b from `monitor-reqs.md` §§1 and 6b, matching by requirement text. Gate 0b also confirmed both readings: `L120` (ledger row 120, audit `L120 / E10`) is the host-local pact whose peer caps and 8 GB start floor are visible to leads, shown as the `START` admission in `diag --plan`; `R-monitor-usable-line` (requirements.md) is the usable line under RECENT and as the last line of `diag --plan`.

| Requirement | audit id | Section | Tests |
|---|---|---|---|
| DB path, source and schema detail; Tokens detail | `D-M3b-help` | D3 DB and Tokens detail | 43, 44 |
| Pact admission stays in the AI diag view | `L120` | D4 Text (`START`), JSON (`start_admission`, `start_deferred`) | 37, 38, 41 |
| The plan ends with a usable line | `R-monitor-usable-line` | D4 Text (`USABLE`), JSON (`usable[]`) | 42 |
| D1 PACE order in every view | `ORDER`, `L30/L85`, `L17` | D1 Order; Diagnosis 1 | 1, 2, 3 |
| D1 `out` pools last | `ORDER` | D1 Order | 1, 3 |
| D1 restore and pin the #654 regression | `O-1130a`, `L17` | Diagnosis 1 | 1, 2 |
| D1 cap 8, by family, never split | `#777`, `D-cap` | D1 Cap by family | 4, 5, 9 |
| D1 height order, RECENT and retained shrink first | `O-1130a`, `#777` | D1 Height order | 6, 7, 8 |
| D2 active sessions only, `+N retained` | `#779-1`, `#779-2` | D2 What the frame lists | 14 |
| D2 liveness on screen, stored state in detail and JSON | `#779-2` | D2 Liveness | 10–13, 19 |
| D2 unregistered leads in one line | `#779-3` | D2 | 15 |
| D2 id suffix on duplicate labels | `#779-3` | D2 | 16 |
| D2 leads busy/total | `#779-3` | D2 | 17 |
| D2 folded content fully reachable, keyboard and mouse | `D-M3b-scroll`, `R-monitor-focus-input`, `L79` | D2 Everything folded | 18, 24, 25, 46 |
| D3 `--expand` fits the height | `#779-1` | D3 | 23 |
| D3 static `--expand` and pipes keep their behaviour | `#779-1`, `L17` | D3 Static output | 47, 48 |
| D3 arrows, PgUp/PgDn, Home/End through every row | `KEYS`, `D-M3b-scroll`, `R-monitor-focus-input` | D3 Key map | 20, 21 |
| D3 `[?]` help pane with pool legend | `D-M3b-help`, `L79` | D3 Help pane | 26 |
| D3 Windows key path diagnosed, trace and fake console | `KEYS` | Diagnosis 2; D3a | 28–35, 45 |
| D4 host line with GPU and version | `R12`, `R-monitor-gpu-vram` | D4 Text | 36 |
| D4 per-peer used/cap | `L120 / E10`, `L30/L85/L105/L111` | D4 Text, JSON | 36, 37 |
| D4 alerts with next action | `L30/L85/L105/L111` | D4 | 36, 37 |
| D4 JSON without duplicates or n/a, full precision | `L7` | D4 JSON | 37 |
| D4 `--pick` tiers and peer order | `R-plan-pick` | D4 `--pick` | 39, 50 |
| D4 relative and absolute times, `resets_at` | `L12` | D4 | 36, 37 |
| D4 bare `--json` summary, `--all` | `D07-161`, `R-monitor-plan-projection` | D4 Bare | 40 |
| D4 token budgets | `L58/62/70/76` | D4 Budgets | 36, 37, 38, 40 |
| JSON contract unchanged apart from `liveness*` | `L7`, `R-monitor-plan-projection` | D2 Liveness; Supersedes | 19, 49 |
| R1 PACE diagnosis, examples fixed | `ORDER`, `L30/L85` | Diagnosis 1; Screen examples | 1, 2 |
| R2 trace as gate 0; duplicate-key focus | `KEYS` | D3a; Diagnosis 2 (K2) | 22, 34 |
| R3 red/pin labels, split tests, named API | n/a (design process) | First failing tests | all |
| R4 supersedes list | n/a (design process) | Supersedes | — |
| R5 cap by family | `#777`, `D-cap` | D1 | 4, 5 |
| R6 file ownership | n/a (design process) | Work packages | — |
| Nit: ACTIVE names its fields | | D2 Liveness | 11, 13 |
| Nit: WORK vs RUNNING | | D1 Naming; Supersedes | 6 |
| F1 audit ids and the three cited gaps | | Traceability; D3 DB and Tokens detail; D4 Text | 41–44 |
| F2 gates B and D, one owner per file, owners confirm status | | Work packages; First failing tests | 18, 46 |
| F3 A gated on fake console, live-loop hook, opaque row ids | | D3a | 28–35, 45 |
| F4 2,000-byte summary, bare JSON ceiling on complete output | | D4 Budgets, Bare | 38, 40 |
| F5 goldens updated, static and pipe pinned apart, `height` argument | | D3 One document, Static output | 6–8, 47, 48 |

## Work packages and gates

Each source and test file has exactly one owner, and nobody edits a file outside their row. In particular `peerhub/_console.py` and `test_console_keys.py` belong to A alone, `monitor_document.py` to C alone and `monitor_viewport.py` to D alone. An existing test file not named below is edited only by the owner of the module it tests. Step 1 of every package is the same: write the package's tests, run them on main, and record the observed red or pin status of each against the tables above.

| WP | Owns | Depends on | Gate |
|---|---|---|---|
| A · Input transport and key trace | `peerhub/_console.py` (reader, incremental decoder, `KeyTrace`), `fake_console.py`, `test_console_keys.py` | none | Tests 28–35 green on `FakeKernel32`, which include mode restore on every exit path (33). No live capture is needed. |
| B · Actor evidence and paging | `peerhub/extensions/monitor_read_model.py`, `monitor_activity.py`, `monitor_sessions.py`, `monitor_queries.py`; `test_monitor_context_coherence.py`, `test_diag_monitor_read_model.py`, new `test_monitor_sessions_paging.py` | none | **The scoped page read: test 18.** Also tests 10–13, 19 and pin 49. Review of scope, the 300 s bound and unchanged JSON. |
| C · Order and document | `peerhub/cli/monitor_format.py`, `monitor_view.py`, `monitor_quota_view.py`, `monitor_compact.py`, `monitor_expanded.py`, `monitor_recent_view.py`, `monitor_running_view.py`, `monitor_leads_view.py`, new `monitor_document.py`; `test_monitor_pool_order.py`, `test_monitor_budget.py`, `test_monitor_leads_view.py`, `test_monitor_context_view.py`, `test_monitor_expand_rich.py`, `test_monitor_view.py`, the two golden test files and `frames.json` | B's `liveness` fields for tests 14–17 | Tests 1–9 and 14–17, pins 47 and 48, affected goldens regenerated and reviewed. Tests 1–5 can land first as a standalone regression fix. No test here needs navigation. |
| D · Viewport, focus and live loop | `peerhub/cli/monitor_focus.py`, new `monitor_viewport.py`, `peerhub/cli/monitor.py` (with the `trace.view` calls); `test_monitor_viewport.py`, `test_monitor_focus.py`, `test_monitor_live_refresh.py` | A, B, C | **Keyboard traversal: test 46 across the page boundary, with 20 and 21.** Also tests 22–27 and 43–45, run through the real live loop with `FakeKernel32`. Existing focus tests migrated or kept as pins. |
| E · Diag view | `peerhub/cli/diag_cmd.py`, plan modules it imports; `test_diag_plan_budget.py` and the existing `test_diag_plan_*.py` | C's `ordered_pools` (tests 1–5) | After the baseline sizes on the fixture are recorded in the test file: tests 36–42 and pin 50. |
| 0b · Audit ids (done) | the Traceability table of this doc | read access to `monitor-reqs.md` | Every partial or unmet item of audit §§1 and 6b has a row with a test or an explicit supersession, and the two readings noted under Traceability are confirmed. Blocks F only. |
| F · Docs | `docs/monitor.md`, design 07 note, `test_monitor_order_docs.py` | C, D, E, 0b | Every Supersedes row applied. Doc tests green. |
| H · Host capture | no files | the release | Scheduled after release, in the NW workspace and on the owner's terminal: the trace procedure of D3a and a real mode-restore check after `q`, Ctrl-C and a forced exception. It gates no package. A fourth cause or a failed restore opens a follow-up fix. |

Order:

1. A, B, C tests 1–5 and 0b, in parallel.
2. C (rest) and E.
3. D.
4. F.
5. Release, then H.

### Status on main (2026-12-08, after #793 / W5)

#793 implemented parts of A, B and C under the name W5 without the document model or the viewport. Status was read from test names in `tests/communication/diag/`; the tests were not run in this session. Covering tests are cited by name. A test number marked DONE may be covered by a differently named test; the owner confirms it as step 1.

| WP | Status | Tests | Covering test (main) or remaining work |
|---|---|---|---|
| A · Input transport and key trace | DONE | 28–35 | `test_windows_vk_records_decode_every_navigation_key`, `test_windows_vt_character_records_decode`, `test_install_clears_vt_input_and_reads_back`, `test_repeat_count_emits_one_key_per_repeat`, `test_split_escape_sequence_across_reads`, `test_mode_restored_on_every_exit_path`, `test_key_trace_names_the_failing_stage`, `test_trace_is_silent_by_default` in `test_console_keys.py` (plus restore-retry and repeat-debt tests). Not in A: test 45. |
| B · Actor evidence and paging | DONE | 10–13, 18, 19, 49 | `test_stored_active_18_days_old_is_retained`, `test_running_ask_with_live_process_is_active`, `test_idle_boundary_is_300_seconds_inclusive`, `test_overdue_dead_or_wrong_generation_is_never_active`, `test_retained_page_read_is_scoped_and_continues_once`, `test_json_keeps_state_and_adds_liveness`, `test_monitor_json_key_set_is_unchanged`. |
| C · Order and document | DONE (#795, with #793) | done 1–5; open 6–9, 14–17, 47, 48 | 1, 2: `test_human_layouts_share_family_pace_order`, `test_pools_use_parent_pace_keep_the_tree_and_cap_the_tail`. 3: no dedicated test found (pin by the same file). 4, 5: `test_cap_admits_whole_families_only`, `test_first_family_larger_than_cap_is_shown_whole`. 47, 48: only older look-alikes (`test_expand_shows_every_pool_without_a_cap_or_an_overflow_line`, `test_no_input_handler_for_pipes_and_dumb_terminals`), so PARTIAL. Open: `monitor_document.py` does not exist, so the height order (6–8), the `fold:pools` line (9; `test_compact_reports_all_families_when_the_first_cannot_fit` is only adjacent), the leads view (14–17) and the regenerated goldens. |
| D · Viewport, focus and live loop | DONE (#800, #799) | 20–27, 43, 44, 46; 45 | `monitor_viewport.py` holds `ViewState` and its `load_more` hook; the live loop pages retained sessions with the read's scope, also when its sample holds no retained row (`test_retained_block_pages_through_every_stored_session`, `test_retained_paging_starts_when_the_sample_holds_no_retained_row`). Every printed frame is a document (#799): the compact pipe prints the compact document, bounded `--expand` the top of the expand document cut at whole entries, and the adaptive live frame without a key reader the adaptive document (with ACCOUNTS, USABLE and the detail groups) without its footer, leaving out closed tail blocks with one hint line. The fit ladder (`frame_line_ladder`, `fit_adaptive`) is gone. 45 is PARTIAL: `test_live_loop_trace_records_focus_resize_and_repaint` covers focus, resize and repaint, not `key:down`/`key:pgdn`/`tick` causes or `top`. K2 (focus identity) is still open (test 22). |
| E · Diag view | DONE (#797); follow-up #796 | 36–42, 50 | No `test_diag_plan_budget.py`. `start_admission` already exists in `diag_cmd.py` (test 41 baseline). |
| 0b · Audit ids | DONE | — | Traceability table. |
| F · Docs | DONE (this change) | — | Waits for C, D, E. |
| H · Host capture | OPEN | — | After release. |

The lead owns the integration review and the release decision. The main risk is leaving a user's console in a changed input mode after a failure. Test 33 covers it before release on the fake console, and H checks it on a real console afterwards.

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
