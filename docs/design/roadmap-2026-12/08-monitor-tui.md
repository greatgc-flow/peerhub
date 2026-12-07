# Monitor TUI · navigation, paging and row budget

8 December 2026 · follow-on to [design 07, M3b](07-monitor-and-fixes.md#m3b--focus-and-input). A lead opening the live monitor should see the available pools, distinguish a running conversation from retained history, and reach the last entry with the keyboard. This design covers the continuous human watch. The reproduction baseline is the owner's Windows Terminal report on 0.34.0. Line references below are to the pre-#778 worktree.

## Where the first screen loses information

**1. Keys and the live loop.** There are two boundaries to diagnose. A native Page Down that reaches the reader *is* mapped and applied. The confirmed defect is that applying it cannot page the data.

| Stage | Evidence and consequence |
|---|---|
| Open | Continuous human TTY watch enters `watch_live` at `peerhub/cli/monitor.py:483`. At lines 404–416 it creates focus only if the reader opens. Non-TTY stdin/stdout, dumb terminal or failed installation can give a silent sleep-only loop (`peerhub/_console.py:308–321`). |
| Decode | Output VT enablement at `peerhub/_console.py:65–83` is separate from stdin. Windows saves the input mode, clears line/echo, sets ENABLE_PROCESSED_INPUT for Ctrl-C and inherits ENABLE_VIRTUAL_TERMINAL_INPUT (0x0200). It ignores the SetConsoleMode return at lines 328–338. Wait/count/ReadConsoleInputW at lines 385–405 consumes key-down records and maps VK_UP/DOWN/PRIOR/NEXT. Only Ctrl-C uses the character field. A VT arrow or page sequence delivered as character records without the mapped VKs never reaches the VT decoder. An ESC record can even decode as a standalone Esc. Windows Terminal's front end alone does not establish the representation on the app handle. POSIX reads bytes and calls parse_keys, which recognizes complete CSI A/B and 5~/6~. Its 30 ms lookahead covers an isolated ESC, but a split after ESC-[ loses the prefix (lines 260–294, 354–363). |
| Apply | The pause at `peerhub/cli/monitor.py:409–416,474–479` blocks only until the next monotonic deadline, dispatches the returned batch and immediately paints cached text. Scheduled activity/full reads remain in the outer loop (lines 420–443). In `peerhub/cli/monitor_focus.py:88–97,113–133`, arrows clamp to the available targets, Page Down steps by screen height minus three, and an open detail ignores movement. A second Page Down at the last target has no visible effect. |
| Render | `peerhub/cli/monitor_view.py:37–55` fits compact, adaptive or expanded output *before* `peerhub/cli/monitor.py:350–359` passes the resulting string into focus. `peerhub/cli/monitor_focus.py:46–62,76–84,135–143` discovers only nonblank painted lines and marks the selected line in reverse video. Neither renderer receives an offset or selection. Input can repaint a highlight but cannot bring back a discarded entry. The synthetic GPU list and injected names/frame in `tests/communication/diag/test_monitor_focus.py:47–58,140–163` bypass these boundaries. |

For the owner's report of **no movement even between visible rows**, input loss remains unconfirmed. Add an opt-in, bounded in-memory trace (`PEERHUB_MONITOR_KEY_TRACE=1`), printed to stderr after terminal restoration. Record reader-open reason, backend, input mode before/requested/read-back, wait result, read success/count/error, record type/down/repeat and navigation VK or allowlisted VT token/pending length, decoded action, group/cursor/first-visible ordinals before and after and repaint count. Suppress arbitrary character data, row text and identities. Press Tab, Down, PgDn twice on an overflowing group, then q or Ctrl-C. No records distinguishes delivery/open failure, records without actions locate decode failure, changed cursor without changed slice locates fit failure. Compare the synthetic native and fragmented-VT cases below with one opt-in local Windows Terminal capture.

**2. Compact POOLS 6, one displayed.** Default TTY selects adaptive unless forced compact/expanded (`peerhub/cli/monitor.py:307–309`). The RECENT builder supplies all sampled ended asks to adaptive (`peerhub/cli/monitor_recent_view.py:308–315`). `peerhub/cli/monitor_expanded.py:203–231,249–281` admits at least one priority pool as critical, the other pools as detail, and RECENT as higher-ranked routing. Admission charges headings and whole rows and sums rejected entries by group. With one critical pool and many ended asks, the reported five hidden pools follow directly. Forced compact has its own early pool trimming when actors exist (`peerhub/cli/monitor_compact.py:197–214`). Take #777 / PR #778 as the compact baseline before changing this allocator.

**3. Expanded SESSIONS flood.** Explicit expand disables adaptive. All returned actors become lines (`peerhub/cli/monitor_compact.py:260–298,467`). Expanded flattens top and detail blocks, drops details and walks the compact ladder when top alone is too tall (`peerhub/cli/monitor_expanded.py:143–193`). That ladder removes extra pools first, then protects actors until after other heads, including POOLS, are cleared (`peerhub/cli/monitor_compact.py:197–214,223–238`). Ordering POOLS first in the output cannot prevent its removal during fitting. The reported 108 is a population size. The underlying reader takes 100 ordinary entries plus separately resolved active mappings and publishes coverage (`peerhub/extensions/monitor_sessions.py:146–164,190–196`).

**3a. Old ACTIVE and LOST peers.** The bridge writes ACTIVE on creation/resume and LOST on observed loss (`peerhub/extensions/bridge_sessions.py:281–297,323,342–355`). The monitor reads history state and last_seen separately (`peerhub/extensions/monitor_queries.py:345–355`), forwards state unchanged and carries running membership separately (`peerhub/extensions/monitor_read_model.py:468–482`). The human table prints that raw state. Its AGE prefers context observation time to last activity (`peerhub/cli/monitor_compact.py:277–295`). Eighteen days can pass without any transition in the stored mapping.

**3b. Eight unregistered leads, zero in header.** Activity aggregates by caller key across sampled asks, including ended asks. Its header count uses only distinct leads of running asks (`peerhub/extensions/monitor_activity.py:410–434`, `peerhub/cli/monitor_alert_view.py:98–100`). Registration joins on the key, and distinct keys may share a label (`peerhub/extensions/monitor_activity.py:121–128,474–483`). The actor projection emits each lead even when the join finds no session (`peerhub/extensions/monitor_read_model.py:446–465`). The compact formatter prints the label and unknown token pair for each. Both counts can be accurate while the unlabeled populations suggest a contradiction.

## Live viewport contract

Use one ordered model of groups and logical entries for auto, forced compact and expanded. Both renderers receive the same payload revision, selected groups and coverage, stable scoped group/entry/action IDs, summary values, detail fields, page continuations and viewport state. Each entry supplies one fitted overview line and separately wrapped detail lines. Model pool identity by provider/pool, GPU by device index, work by scoped invocation ID and actors by scoped actor ID. Projection precedes fitting. A renderer returns the physical lines, target IDs with hit rectangles, and actual first/last visible IDs. Keep counts, identity and geometry out of parsed display text.

Reserve two physical header lines (ATTN and refresh/status, then DB/source and Guide) and one footer for focus, range and keys. Use the drawable height after the existing live margin once (`peerhub/cli/monitor.py:592–594`). Leave the autowrap column free. Keep the plain ASCII prefix `>` for the focused control, row or heading and optional inverse video. Reserve its column even with color off. Clip fields by display cells and keep label plus used/limit together. Pool order, bars, child indentation, unknowns and units retain their existing meanings.

| Overview group in order | Source / detail destinations | Compact / expanded maximum overview entries |
|---|---|---|
| POOLS | Capacity hierarchy, help, accounts, quota evidence and usable profiles | 6 / 12 |
| SYSTEM | Host summary, then individual GPUs | 3 / 6 |
| SESSIONS | Live leads/peers, idle, registration and history summaries, Tokens link | 4 / 6 |
| RUNNING | Activity and execution, overdue first, selected result locator | 3 / 6 |
| RECENT | Ended asks and their result locators | 8 / 24 |
| TOKENS, PEERS, EXECUTION, USAGE, CONTEXT, RUNTIME, STORE | Remaining selected facts in this order. Nest repeated actor, execution and quota evidence under its owning entry. Give a scoped group with no parent on screen its own heading. | 2 / 4 per group |

Allocate one heading for each selected, populated group (also show requested empty/error groups with status on their heading). Give the first data slot to POOLS, then one each to SYSTEM, SESSIONS and RUNNING where available. Fill POOLS to its cap, then SYSTEM, SESSIONS, RUNNING, other selected groups and finally RECENT to their caps. Compact and expanded differ in caps and field detail only. A heading with a count can stand alone. When all headings plus the first pool entry cannot fit, use a vertically scrolling list of headings, starting at POOLS with its first entry, and bring the focused group into view. At one drawable body line show the focused group and current entry together. At height two keep the headers, at height one keep ATTN. Suppress the footer before the last body line. Extra space after all caps stays blank.

Put `+N` for locally hidden entries on the heading, with the first/last range in the focused footer. A collapsed family counts as one overview entry with its member count in its label. Report source truncation separately as, for example, `100/108 loaded` or `partial, total ?`. A focused group opens a full-body list with the same order and access to every returned entry, independent of the overview cap. Page retained sessions with existing scoped continuation on explicit boundary crossing. Cache each result and deduplicate by stable ID. For sources with no continuation, stop at the loaded boundary and state coverage. Never imply local scrolling fetched additional evidence.

**Navigation.** Tab/Shift-Tab cycle in both directions through ATTN, DB, Guide, then each selected heading in screen order, its inline actions (POOLS help, Tokens), visible entries and their Result actions. Skip decorative rules. Scrolling brings an off-screen focus target into view. Up/Down select adjacent logical entries in the current list and scroll at its edge. On a heading Down enters its first entry. Left returns to the heading or parent, Right enters the group or row detail. PgUp/PgDn on a group or one of its rows open its full-body list and move by one visible page of entries, clamped at the ends. From the header they target the first group. Home/End select the first/last available entry in the current list. For a paged source End goes to the last loaded entry and offers the continuation. Enter/Space opens the focused group, family, row, action or help. In detail, arrows scroll a line, page keys scroll a body height, Home/End reach its ends, and Tab cycles detail actions including Close. Esc pops one level and restores the opener and offset. At overview Esc leaves focus in place. q and Ctrl-C exit cleanly anywhere. `?` opens key help and Esc returns. Optional mouse uses the painted rectangles and invokes the same selection/open action once.

**Resize and refresh.** Keep group, row ID, first visible ID, offset within wrapped detail and the stack of openers. On resize recompute widths, body capacity and hit rectangles, hold the anchor when possible, then scroll the minimum needed to show selection. On refresh update readings in place for a scrolled list. Preserve its ordering and first row, indicate new entries in the heading, and merge new ordering on Home or reopening the group. If the selected identity disappears, pick its next surviving neighbor in the previous order, then its predecessor, then the heading. Use the same rule for a removed top anchor. Refit cached data immediately on input or resize. Only explicit continuation may schedule a bounded page read, outside the input wait. Keep activity reads, provider probes and 1 Hz ticks on existing deadlines, including during key repeat.

**Input decision.** On a Windows console handle use record mode deliberately. Save the exact input mode, clear ENABLE_VIRTUAL_TERMINAL_INPUT, line and echo, preserve processed Ctrl-C behavior, check mode changes and restoration, and declare HANDLE-sized ctypes signatures. Decode native VK, modifiers, key-down repeats and allowlisted text commands. Accept VT character sequences from a VT transport using the same incremental decoder as POSIX (including split CSI/SS3, lone Esc expiry at 30 ms and optional SGR mouse). Route each event through exactly one decoder. Limit work per batch and service the earliest escape/tick/activity deadline. On init failure unwind changes and show a passive watch with an input-unavailable reason. Restore input/output modes, mouse, cursor, wrapping and alternate screen after q, Ctrl-C, exception or partial setup.

## Session and lead readings

Classify per scoped identity and generation at the displayed observation time. Use a five-minute freshness bound inclusive, measured against liveness evidence. An old context sample may still describe a current actor. Show context age in detail separately from activity age.

| Display state in precedence order | Required evidence |
|---|---|
| LOST | Explicit loss on this generation in the bridge. Preserve tombstoned/closed as distinct historical reasons. Age alone never establishes loss. |
| unregistered | A complete scoped registration lookup found no session for this caller key. A partial or failed lookup yields unknown registration with its coverage reason. Attribute any running ask separately. |
| ACTIVE | Matched current delivery for this exact generation or registered lead doing current work, plus positive process/worker liveness or renewed lease observed within five minutes, still valid at display time. Reject future timestamps, expired lease, ended run and contrary death evidence. Polling an old running row again cannot renew proof. |
| idle | Registered live lead with fresh identity-checked process observation and no running ask, or a usable peer mapping with attributable activity within five minutes and no current run. Show the measurement basis in detail. |
| retained | Historical mapping/registration without current proof, including raw ACTIVE last seen 18 days ago. A running claim with stale or missing proof shows retained with an unverified-running reason if history is known. Otherwise show unknown. |

Within SESSIONS show current actors first, then the unregistered and retained summaries when present, then individual idle actors. Use one row per scoped key even if several asks refer to it. Distinct keys with identical labels remain individually inspectable with a short unique public ID suffix. Aggregate missing registrations into one `8 unregistered leads` row. Opening it lists distinct scoped identities and last attributable asks. Summarize historical peers, including LOST, behind `108 retained sessions (N LOST)` with stable paging. The live header labels the activity count `leads with running asks`. Detail gives registered, unregistered and unread counts with their scope. Keep redacted values and unknown denominators intact.

## Screen examples

Selected capacity, system, context and activity. The examples use six pools, two system entries, two running asks, 150 returned recent entries and two collapsed families. Repeated ranges in braces abbreviate consecutive physical lines in these drawings. The footer occupies the last drawable row. No brace line is a UI control.

Compact · 140 x 50

```text
ATTN 1  ag quota exhausted                           2 running   0 leads with running asks   14:02Z
PeerHub Monitor   [DB:env]   quota age 3m   refresh 30s                                      [Guide]
> POOLS 6 [?]                       LEFT      PACE      MARGIN      EXH/RESET
  ag 3P-7D  out   ............        0%         ?           ?         -/2d
  {five further ordered pool rows}
SYSTEM
  RAM 18/32 GiB free   CPU 33%   DISK 260 GiB free
  GPU 0   72%   VRAM 8/12 GiB
SESSIONS +2 [Tokens]
  peer cc review   ACTIVE   80k/200k
  peer ag build    ACTIVE   34k/128k
  8 unregistered leads
  108 retained sessions (3 LOST)
RUNNING 2
  {two current asks}
RECENT 150 +142
  {eight ended asks}
POOLS 1-6/6    Tab focus   PgDn page   ? keys   q quit
```

Compact · 100 x 30

```text
ATTN 1  ag quota exhausted    2 running   0 leads with running asks
PeerHub Monitor   [DB:env]   quota age 3m   14:02Z   [Guide]
> POOLS 6 [?]          LEFT      RESET
  ag 3P-7D  out          0%         2d
  {five further pool rows}
SYSTEM
  RAM 18/32 GiB free   CPU 33%
  GPU 0   8/12 GiB
SESSIONS +2 [Tokens]
  peer cc review   ACTIVE   80k/200k
  peer ag build    ACTIVE   34k/128k
  8 unregistered leads
  108 retained sessions (3 LOST)
RUNNING 2
  {two current asks}
RECENT 150 +142
  {eight ended asks}
POOLS 1-6/6    Tab focus   PgDn page   ? keys   q quit
```

Expanded · 140 x 50

```text
ATTN 1  ag quota exhausted                  2 running   0 leads with running asks   14:02Z
PeerHub Monitor   [DB:env]   quota age 3m   next refresh 30s                        [Guide]
> POOLS 6 [?]        STATE       LEFT        PACE       MARGIN       EXH/RESET
  ag 3P-7D           out           0%           ?            ?          -/2d
  {five further pool rows with measured fields}
SYSTEM
  RAM 18/32 GiB free   CPU 33%   DISK 260/1900 GiB free
  GPU 0   utilization 72%   VRAM 8/12 GiB
SESSIONS [Tokens]              CTX used/limit       ACTIVITY AGE
  peer cc review   ACTIVE            80k/200k                 5s
  peer ag build    ACTIVE            34k/128k                 8s
  8 unregistered leads
  108 retained sessions (3 LOST)
  {two idle actors}
RUNNING 2
  {two asks with owner, elapsed and result control}
RECENT 150 +126
  {24 ended asks with outcome, age and result control}
POOLS 1-6/6    Enter details   PgDn page   ? keys   q quit
```

Expanded · 100 x 30

```text
ATTN 1  ag quota exhausted    2 running   0 leads with running asks
PeerHub Monitor   [DB:env]   quota age 3m   14:02Z   [Guide]
> POOLS 6 [?]       STATE        LEFT     EXH/RESET
  ag 3P-7D          out            0%          -/2d
  {five further pool rows}
SYSTEM
  RAM 18/32 GiB free   CPU 33%
  GPU 0   8/12 GiB
SESSIONS [Tokens]           CTX used/limit
  peer cc review   ACTIVE         80k/200k
  peer ag build    ACTIVE         34k/128k
  8 unregistered leads
  108 retained sessions (3 LOST)
  {two idle actors}
RUNNING 2
  {two current asks}
RECENT 150 +144
  {six ended asks}
POOLS 1-6/6    Enter details   PgDn page   ? keys   q quit
```

Focused detail · Enter on a history entry

```text
ATTN 1  ag quota exhausted
PeerHub Monitor   [DB:env]   14:02Z   [Guide]
SESSIONS / retained / peer cc review   generation 2
  Display state    retained          Last activity    18d ago
  Mapping state    ACTIVE            Current run      none observed
  Context          80k/200k          Basis            last-call input
> [Close]
History 104/108    Esc back to page   ? keys   q quit
```

## Compatibility

Apply the new viewport only to the continuous interactive human display. Keep repeatable `--group` selection, source scope and coverage. `--expand` starts the wider-detail overview and retains access to every selected detail destination, including ATTN and DB. `--compact` selects compact caps. Snapshots including expanded TTY snapshots use their existing static path and fixtures. Piped stdout, finite watch, dumb terminals and redirected stdin install no reader. Preserve existing append/finite behavior and text encoding. JSON snapshots and watch NDJSON keep schema 2.0, current group selection, raw mapping states, actor rows, cursors and CLI validation. Human classification uses an internal evidence projection with proof kind/time, lease expiry and registration coverage alongside the existing readings. Paint/scroll actions have no public wire fields. Static output compatibility includes the pre-existing snapshot behavior on the integration base after #778.

## First failing tests

Write the following 16 test functions before implementation. File names are relative to `tests/communication/diag/`. Use deterministic clocks and in-memory fixtures. For input integration, inject at the OS transport and store-read boundaries, use the real live loop, both real fitters and captured FrameOutput writes. Preserve the existing regression pins.

| # | File and function | Setup and first assertion |
|---|---|---|
| 1 | test_monitor_focus.py · `test_windows_records_reach_hidden_pool` | Fake HANDLE/get/set/wait/count/ReadConsoleInputW with actual INPUT_RECORD layout, initial VT+echo+line, mouse off. Feed key-up then key-down Tab to POOLS, VK_DOWN, VK_NEXT (repeat), VK_PRIOR, q in distinct waits. Across both layouts and 20 pools assert native mode read-back, one move per down/repeat, pool ID beyond overview cap painted and previous page restored. |
| 2 | test_monitor_focus.py · `test_fragmented_vt_navigation_reaches_renderer` | Deliver CSI Down, PgDn, PgUp, SS3 Up, Shift-Tab and lone Esc as Windows VT character records and POSIX read chunks split at every byte, including across waits. From an overflowing group compare visible IDs and focus after each complete action with native equivalents. Only lone Esc closes after timeout. |
| 3 | test_monitor_focus.py · `test_key_map_and_modal_return` | Traverse both Tab directions through ATTN, DB, Guide, POOLS help, Tokens, rows and Result. Exercise Left/Right, arrows, Home/End, Enter/Space, ?, Esc and q. Assert wrap, plain-text marker, scrollable help/detail, restored opener and clean exit. Compare mouse hit with Enter. |
| 4 | test_monitor_focus.py · `test_console_mode_round_trip_on_every_exit` | Inject preexisting flags, mouse on/off, mode-set/read-back failure, render error, q and Ctrl-C. Assert original input/output modes and cursor/wrap/alternate/mouse teardown, passive fallback on setup failure and no spin on failed wait. |
| 5 | test_monitor_focus.py · `test_key_repeat_preserves_refresh_deadlines` | Repeat navigation faster than tick with fake monotonic clock. Assert repaint before next tick, unchanged read/probe counts versus no keys and same tick/activity deadlines. |
| 6 | test_monitor_budget.py · `test_each_group_pages_every_logical_entry` | Parameterize all group headings in the table, both layouts, 31 IDs per group, five body slots, and nested wrapped details. Walk with arrows and pages in both directions. Assert all 31 reachable in order, first/last/clamping and exact +N. |
| 7 | test_monitor_budget.py · `test_pools_precede_recent_in_all_live_layouts` | Six ordered pools, first exhausted, 150 recent. At 100x30 and 140x50 in auto, forced compact and expand, assert all six before any RECENT and no orphan heading. At four drawable lines assert first pool reachable and other groups focusable. |
| 8 | test_monitor_budget.py · `test_expand_fits_108_sessions_without_starving_groups` | Six pools, two host rows, two running, 108 historical peers, two active peers, eight unregistered leads, two idle actors, 150 recent. At both example sizes assert header/footer positions, group counts, six pool IDs, family summaries, RECENT 6/24 and every row within drawable width. |
| 9 | test_monitor_context_coherence.py · `test_actor_state_requires_fresh_scoped_proof` | Raw ACTIVE last seen 18 days ago, explicit LOST twin, expired lease, wrong generation, future stamp, registered idle lead, and current matched worker proofs aged 300/301 s. Assert retained/LOST, no false ACTIVE, inclusive boundary and separate context age. |
| 10 | test_monitor_leads_view.py · `test_unregistered_summary_counts_scoped_keys` | Eight distinct ended callers sharing two names, repeated deliveries for one key, zero running. Assert one family of eight, explicit running-lead count zero, eight distinct details, unique labels. Partial/error registration becomes unknown. |
| 11 | test_monitor_focus.py · `test_resize_preserves_anchor_and_rebuilds_hits` | Select GPU 12 on page three, shrink 140x50 to 100x30 then grow. Assert same ID, valid first row, two headers, one marker, click matches Enter at the new position. |
| 12 | test_monitor_focus.py · `test_refresh_while_scrolled_preserves_neighbor` | Scroll into RECENT, insert newer rows, vary counts/ages then remove selected and top IDs. Assert stable anchor on insertion, new-entry notice, next surviving neighbor on removal, Home includes new rows. |
| 13 | test_monitor_context_view.py · `test_retained_family_continues_scoped_page_once` | Stub 100/108 plus a valid continuation, eight further identities and one overlapping active ID. Cross the boundary twice. Assert one deferred read, unique rows through 108, back retains selection. Expired cursor yields a visible reload action. |
| 14 | test_monitor_frame_golden.py · `test_snapshot_contract_survives_live_viewport` | Freeze input, clock and geometry. Invoke snapshot default, expanded and scoped on TTY and pipe against pre-change goldens plus JSON fixture. Assert identical bytes (including schema/cursor), zero key installs. |
| 15 | test_monitor_live_refresh.py · `test_passive_watch_keeps_machine_and_pipe_contract` | Parameterize finite human watch, redirected stdin/stdout, dumb TTY and JSON watch. Assert no input-mode changes, unchanged append/NDJSON records, no focus escapes in pipes. |
| 16 | test_monitor_focus.py · `test_input_trace_locates_first_missing_stage` | Toggle trace with open failure, read failure, unknown character, fragmented sequence and native page event. Assert bounded stage counters, decoder/cursor/repaint outcome, empty default stderr, and absence of arbitrary typed text or actor IDs. |

## Work packages and gates

| Order / ownership | Acceptance and review |
|---|---|
| A · Input transport. Own `peerhub/_console.py` and transport fixtures in test_monitor_focus. Can start against main. | Tests 1–4 and 16 for native/VT transport, then end-to-end after C. Independent Windows review and a Windows Terminal trace plus actual mode-restoration check. The safety-adjacent risk is leaving the user's terminal in a broken mode on failure or exit. |
| B · Actor evidence. Own `extensions/monitor_{read_model,activity,sessions}.py` under peerhub, context coherence fixtures and scoped paging evidence. Can start beside A. | Test 9 and evidence parts of 10/13. Independent review of scope, freshness, deduplication and unchanged JSON. |
| C · Live model, budget and render. After #778 merges, capture its static goldens, reuse its compact pool-before-history rule, then replace competing live fit policies. Own `peerhub/cli/monitor_{view,compact,expanded,layout,focus,leads_view}.py` and budget/lead/context-view fixtures. Consume B. | Tests 6–13 across both layouts, golden examples, local overflows and source coverage. Independent review of bounded allocation and #777/#779 regressions. |
| D · Loop and compatibility. Integrate A–C in `peerhub/cli/monitor.py`, monitor guide, live refresh and frame fixtures. Serialize remaining focus-test edits after A. | Tests 1–16 through the CLI, static golden baseline and M3b acceptance on host. Lead owns independent integration review, Windows host gates and release decision. |

## Open questions

| Evidence still needed | Recommended default |
|---|---|
| Which input representation and mode did the affected Windows Terminal handle actually supply? | Capture the opt-in trace on the owner's launcher. Use verified record mode for a console handle and bounded incremental decoding for a VT stream. |
| Is the five-minute liveness bound suitable for long quiet asks? | Start at five minutes. Accept a fresh matching lease renewal or identity-checked liveness observation during a quiet ask. Review measured false-idle cases before adjusting it. |
