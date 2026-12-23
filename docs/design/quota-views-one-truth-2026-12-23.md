# Quota views state one truth (#1278, #1279 item 1)

Status: Active. Second version after an independent score of 52; it then scored 93, and the ten trivial changes of that score are applied. Two of the first score's 19 points are refused in part (table at the end); the others were checked and taken, points 1, 2, 4, 9, 10 and 13 by reading, the rest by the runs named below. Line references are to main `864769a5` (v0.47.15).

## Problem
On 2026-12-20 a lead moved nine lanes between pools on what `diag --plan`, `diag quota` and `monitor` showed. The views disagreed about one pool and did not show what the caller's own pace limit would refuse (#1278). Since then #1294, #1296, #1283 and #1299 added the DECIDE board, `--max-pace-pp`, `--pace-until` and `next.not_before`. This paper says what is still wrong and decides only that.

## State on main
Runs: scratch tests through `main(["diag", "--plan", ...])` with the harness of `tests/communication/diag/test_diag_plan_retry.py:62`. Store: cc C-7D 22% left (PACE +6.36, forecast runs out early), cc F-7D 40%, ag G-7D PACE +11.47, ag G-5H 80%, cx X-7D aged. Profiles: `cc.standard` (C-7D), `cc.fable` (C-7D, F-7D), `ag.default` (G-5H, G-7D), `cx.default`. "With a frame" means the monitor's pool decisions for the same readings were passed in, as a normal run does.

| # | Defect | Main now | Left |
|---|---|---|---|
| 1 | PICK ignores the caller's pace limit | Done (`decision_options.py:24-59`, `diag_plan_view.py:126-134`). Run: `--max-pace-pp 10` gives `PICK  -  over ceiling 10pp 2, quota pace calls for rest 2`; 15 gives `PICK  ag.default`. | Nothing |
| 2 | Nested pool share differs | Open. The POOL row prints the own share and own reset (`diag_plan_view.py:438-443`); PICK and DECIDE use the capped one (`:67`, `:129`, `:151`). Run: `  cc F-7D  ok  40%  +6.36  in 2d19h`, no note. The summary row has 22.0 with a frame and 40.0 without. | D1, D2 |
| 3 | `DO rest` reads as a block | Partly. DECIDE says `over pace` (`:299-302`) and lesson `parallel-quota` explains it (`lessons.toml:268`). The table itself says nothing, and the summary gives other advice (below). | D3, D4 |
| 4 | Aged readings not called out | Done. Run: `cx X-7D  aged  76% ... hold \| peerhub observation refresh --peers cx` (`:723-724`). | Nothing. `diag` only reads, so it does not refresh. |
| 5 | Reset-credit footer | Open in the output: `reset credits (read-only; durations computed at read time)`, `  cx  MEASURED  age=2m  available=0 nearest=-` (`diag_quota.py:594`, `:626`); bare `diag` prints `Credits cx:0 available` (`view.py:317`). The lesson explains it. | D6 |
| 6 | USABLE gives no reasons | Partly. With no pick the PICK line counts them; JSON has one per profile in `decision.families`. With a pick, text has none. | D5 |
| 7 | #1279 item 1: wait form | Covered by `next.not_before` (#1283). Run, ceiling 10: `next: ag G-7D not before 13:13Z (in 2h25m) if nothing more is used; then peerhub observation refresh --peers ag`. | D7: document, do not build |

Found while checking:
- Two rules give the action. The plan's (`diag_read_model.py:467-488`, gates at `:644-689`) says `rest` for PACE above +20 or a forecast that runs out early, and applies sibling windows. The monitor's (`monitor_view_model.py:152-153`) knows only PACE above +20. The summary takes the monitor's with a frame (`diag_plan_view.py:668-683`). Run with a frame: C-7D and F-7D `ok` where the POOL row says `rest`; G-5H `use` (its own PACE -34.67) where the row says `ok` (weekly PACE +11.47); cx X-7D `refresh` where the row says `hold`, and `ok` without a frame.
- `diag quota` caps a child by a parent whose window has reset. Run: C-7D reset 60 s ago, still `effective=22% (limited by quota:cc:C-7D)`. `pool_health` on the same two readings gives no cap (run: `left 40, limited_by None`).
- `diag quota --pool quota:cc:F-7D` and `--max-age-seconds` drop the parent before the cap is worked out (`diag_quota.py:365-374`, `:410`), so the cap vanishes. Read, not run.
- An aged C-7D at 0 with F-7D at 40%: the F-7D row reads `ok  40% ... ok`, no note, and PICK refuses `cc.fable` (run: `PICK  -  aged quota 2, ...`).

## Requirements
1. For one account's fresh readings, the plan POOL row, the summary row, `diag quota` and the monitor give the same usable share and own share of a pool. Not promised: the same `limited_by` when the parent only worsens the state (the quota read has no sample count, so no parent is `fast` there, `diag.py:410-414`); profile sets where the child's users are not inside the parent's (plan and monitor then apply no cap, `quota_windows.py:111-113`; `diag quota` has no profiles and still caps); two reporters of one account (`diag quota` finds the parent by subject, `diag_quota.py:517`, plan and monitor by ref, `quota_windows.py:99-100`, so only the latter cap across them; unchanged behaviour).
2. LEFT in the POOL row is the usable share: the own share, lowered by a fresh scoped parent. It is not all a caller can use. A short window under an empty or unknown weekly pool shows its own share; DO and PICK carry that.
3. For a fresh pool, the summary row and the POOL row give the same action.
4. The plan text says what `rest` and `wait` mean, and why profiles were skipped when a pick exists.
5. Reset credits cannot be read as quota left.
6. JSON keys keep their names and meanings. `rest`, `hold`, `fast` stay. New text lines fit 80 columns.

## Decisions
**D1. The plan text shows the fields its rows already hold.** No new type and no new projection. `_design_pool` adds display-only fields from the plan row: usable share (`effective_left_pct`), `own_left_pct`, `limited_by`, and the reset of the usable share (`health.effective_reset_in_seconds`). The POOL row and the no-frame summary row print these. The aged note takes its data from the table row at `scoped_parent_ref(ref)`, only when this row's `parent` names it (`limited_by` is null there); it prints when that row is stale and its share is below this row's own, whether or not this row is aged. `left_pct` and `resets_*` of that row stay as they are: `next` and the refresh choice read them (`diag_plan_view.py:881-896`, `:910`). Rejected: the first version's `usable_share` type with `age_s` and `aged` (no view reads them), and changing the row's `resets_in_s` (with F-7D blocked by its own pace and a lower C-7D that resets first, `next` would wait for C-7D only).

**D2. `diag quota` corrects only its cap rule.** `_limit_scoped` keeps its matching by subject and account scope (`diag_quota.py:517`) and its row text. Three changes: (a) parents are looked up among all rows of the read, and `--pool` and `--max-age-seconds` filter the output afterwards; (b) a `historical_only` row is no parent; (c) the test "both MEASURED" becomes `pool_health(child, parent, now)`, with each reading built from the item's shown state, age, measurements and window and no TTL, so the shown state decides staleness. `effective` is set only when the result is lower than the own share. Rejected: `project_pool_rows` here. Without profiles it finds no parent at all (`quota_windows.py:113`), and it matches by pool ref only, so another account's C-7D could cap this account's F-7D. `diag readiness` is not touched: it already refuses a reset parent and a non-subset (`diag_readiness.py:111-127`).

**D3. One place decides the action: the plan row** (`_plan_advice`), because only it has the forecast and the gates that PICK uses. In the summary with a frame, a row whose monitor action is not `refresh` takes the action of the plan row with the same ref (`use`, `ok`, `rest`, `wait`); a ref the plan does not have keeps the monitor's. The monitor, its JSON and `monitor_view_model.py` do not change. Rejected: (a) teaching the monitor the plan's rule. It changes `decision.pools[].action` in `monitor --json` for every reader and needs the plan's gate pass in each monitor frame. (b) Taking every action from the plan row, as the score proposed. An aged row would go from `refresh` to `ok` (see Refused).

**D4. Words.** No rename. One legend line under the POOL table when a row says `rest` or `wait`.

| DO | Means |
|---|---|
| `use` | PACE at or under -10: behind even use |
| `ok` | no advice |
| `hold` | the reading is aged; the value is the last one known |
| `rest` | PACE above +20, or the forecast runs out before the reset (any sample count), on this window or one that gates it. PICK skips the pool; PeerHub refuses no ask for it |
| `wait` | empty, unknown, an aged zero, or gated by an empty window |

STATE `fast` is narrower than `rest`: forecast runs out early with two or more samples (`pool_health.py:87`), so a `rest` row often has STATE `ok`. Summary and monitor actions are `use`, `ok`, `rest`, `wait`, `refresh` (aged, `?`, reset). Plan JSON `action` is `spend`, `hold`, `rest`, `blocked`. Rejected: `slow down` or `over pace +15.9pp` in the DO cell. A script that matches `rest` would stop matching and read the pool as free.

**D5. Skipped profiles.** When PICK names a profile and others were skipped, one `SKIP` line before USABLE gives the counts in the words of the empty PICK line (`no_pick_reason`, `:181-184`). Whole reasons are added, most frequent first, while the line fits 80 columns, at most three; then ` +N more`, N being the profiles not shown. A profile counts under one reason (`:137-138`). No JSON key: `decision.families` has the reasons. Rejected: reasons on the USABLE line, which callers read the profile list from.

**D6. Reset credits.** `diag quota`: a blank line before the heading when there are credits, a heading that says what they are, `reset_credits=N` and `reset_credits=UNKNOWN` in place of `available=`. Bare `diag`: `Reset credits cx:0 available`. JSON does not change.

**D7. No `--until`.** The loop a caller runs, to be put in the documents:
1. `peerhub observation refresh --peers cx`.
2. `peerhub diag --plan --json --monitor summary --peer cx --max-pace-pp cx=15`. Without `--peer`, other peers are picked with no ceiling.
3. If `pick` is not null, launch. Else if `next.not_before` is there, sleep until then, at least 60 s. Else sleep 5 minutes: `refresh`, `unknown` and a plain reset wait carry no `not_before` (`:911-926`). Go to 1, up to the caller's retry limit.

The first refresh is needed because the summary `pick` does not say when it comes from an aged reading (run: `--peer cx` picked `cx.default` on the aged X-7D). `not_before` is PeerHub's time; a caller's own limit can clear sooner, and this paper gives no formula for that: the ceiling tests the routing pool's PACE, and JSON does not name that pool (`:612`). Rejected: a blocking `--until "cx<15"` or a monitor event. It holds a process open only to sleep and must still refresh at the end, a provider call inside a read command.

## Exact outputs
`diag --plan`, the store above:
```
POOL       STATE     LEFT  PACE(pp)  RESET                   DO
cc C-7D    ok         22%     +6.36  in 1d23h (11-10 10:22Z)  rest
  cc F-7D  ok         22%     +6.36  in 1d23h (11-10 10:22Z)  rest
    limited by C-7D (own 40%)
ag G-7D    ok      80.53%    +11.47  in 6d10h (11-14 21:17Z)  ok
  ag G-5H  ok         80%    +11.47  in 2h12m (13:00Z)       ok
(rest: PICK skips it, it blocks no ask; wait: empty, gated or unknown)
PICK  ag.default  pool=quota:ag:G-5H  left=80%  pace=+11.47pp
SKIP  quota pace calls for rest 2
USABLE 2/4 profiles: ag.default cx.default
```
The note is indented two spaces more than its row. Its forms:

| State of the row | Note |
|---|---|
| a fresh parent lowers the share | `limited by C-7D (own 40%)` |
| the parent is out (row STATE `blocked`) | `C-7D out (own 40%)` |
| the parent only worsens the state (run: STATE `fast`, share 40, own 40) | `limited by C-7D` |
| the scoped parent is aged and its last share is lower | `C-7D aged (last 0%); not applied` |

The monitor prints `(own N%)` in the third case too (`monitor_format.py:324-326`); the plan leaves it out when own and usable are equal. Summary rows with a frame, today and after:
```
["quota:cc:C-7D","ok",22.0,6.36,"1d23h","2026-11-10T10:22:41Z","ok",null]     -> "rest"
["quota:ag:G-5H","ok",80.0,-34.67,"2h12m","2026-11-08T13:00:00Z","use",null]  -> "ok"
["quota:cx:X-7D","aged",76.0,14.1,"6d07h","2026-11-14T18:00:00Z","refresh",null]  (same)
```
`diag quota` rows do not change. The footer, after one blank line:
```
reset credits (spare window restarts; not quota left)
  cx       MEASURED  age=2m     reset_credits=0 nearest=-
```
JSON meanings to state in the documents; none changes except the summary share without a frame and the summary `action` with a frame (D3):

| Key | Meaning | Null |
|---|---|---|
| plan `pools[].left_pct` | own share; a reset or parent-unknown row keeps its last one | no measured reading |
| plan `pools[].effective_left_pct` | usable share | no measured reading |
| plan `pools[].own_left_pct`, `limited_by` | set when a parent lowers the share or worsens the state; the monitor's `decision.pools[].own_left_pct` is always the own share | neither applies |
| summary and brief `pools[][2]` | usable share, with or without a frame | no measured reading |
| `diag quota` `items[].effective` | present only when the share is lowered | key absent |

## Error and unknown cases
| Case | Result |
|---|---|
| A profile's pool has no reading | text `?`; PICK reason `unmeasured pool`. No change. |
| Parent missing, `?`, reset or `n/a` | no cap, no note. The plan still blocks a child whose weekly parent is unknown (`diag_read_model.py:774-777`). |
| Parent or child aged | no cap (`pool_health.py:158`, `:185`). An aged child keeps `aged`, its last value and the refresh hint. For an aged scoped parent with a lower last share the note says so. |
| Short window under an empty, low or unknown weekly | LEFT is the own share; DO is `wait` or `rest`. Stated in the glossary. |
| Child's users not inside the parent's | plan and monitor: no cap; `diag quota`: cap. Stated in the glossary. |
| Bad `--max-pace-pp` or `--pace-until`; a ceiling with `--all`, text `--brief` or `monitor --json` | parser error, as today (`decision_options.py:35-58`, `diag_cmd.py:472`, `monitor.py:124`). |

## Compatibility
`rest`, `hold` and `fast` are read in `diag_plan_view.py:30`, `:59`, `:68`, `:145-146`, `:301`, `:448`, `:722`, `:889-893`; `diag_read_model.py:438-439`, `:476-488`, `:682`, `:774-780`, `:863`; `view.py:184-238`; `monitor_format.py:278-279`, `:362`; `monitor_layout.py:301-304`; `monitor_view_model.py:153`; `pool_health.py:24`, `:74`, `:88`; and printed in `PLAN_LEGEND`, `monitor_legend.py:18-24` and `lessons.toml:15`, `:268`. A changed word would change PICK and the monitor colours without notice, so none changes. `tools/quota_report.py:234` has its own `fast`.

Readers of the texts that do change (search of `peerhub`, `tests`, `tools`, `docs`):

| Text | Readers | Effect for a user who does nothing |
|---|---|---|
| POOL row LEFT and RESET of a capped pool; summary share without a frame | no test pins the capped row; `test_diag_plan_budget.py` byte budgets | 40% becomes 22%, the number PICK used |
| Summary and brief `action` with a frame | `test_monitor_shared_facts.py` (it asserts summary `action` equals the monitor's: drop `action` from that key list and compare it with the plan row), `test_diag_plan_budget.py`, `cli_extension_effects.py` use the rows | `ok` or `use` can become `rest`, `wait` or `ok`; never a looser word than the POOL row. `refresh` rows are unchanged |
| New lines: note, legend, `SKIP` | scripts that take "the line before USABLE" as PICK | match the `PICK` prefix; USABLE stays last |
| `available=N` in `diag quota`; `Credits cx:` in bare `diag` | `test_cli_diag_reset_credits.py:120`, `:138`; `test_cli_view_snapshots.py:485`, `:501`, `:517`; `lessons.toml:268`, `docs/lessons.md:211`, eight goldens in `tests/golden/cli/explain/` | a script that matches either stops matching |
| `diag quota` `effective` | `test_monitor_sampling_394_store.py:225`, `:232` | absent when the parent has reset, or when the child's own window has reset (`pool_health` returns its own facts); present under `--pool`. An aged parent already gives none (`diag_quota.py:519`) |

`--pick`, `--by value`, DECIDE, PICK, USABLE, `diag readiness`, monitor text and monitor JSON do not change.

## Tests
New file `tests/communication/diag/test_quota_views_one_truth.py`.

| Test | Fails today because |
|---|---|
| Plan text, F-7D 40% under C-7D 22%: 22%, the parent's reset, the note | 40%, own reset, no note |
| Summary with the frame fallback forced: F-7D share 22.0 | 40.0 |
| Summary with a frame: C-7D and F-7D `rest`, G-5H `ok`; for fresh rows the action equals the DO cell, and ref, share and action equal the no-frame rows | `ok`, `ok`, `use` |
| `diag quota`, parent reset 60 s ago, and the child's own window reset: no `effective` | `effective` 0.22 |
| `diag quota --pool quota:cc:F-7D`, and `--max-age-seconds` hiding the parent: `effective` present | absent |
| Aged C-7D at 0, F-7D 40%: the `not applied` note. Parent only worsens the state: note without `(own ...)`. C-7D out, F-7D 40%: `C-7D out (own 40%)`, row STATE `blocked` | no note |
| `SKIP` with a pick; the widest reasons stay within 80 columns with `+N more` | no line |
| Legend with a `rest` row, with a `wait` row that is unknown, and absent otherwise | no line |
| `diag quota` footer (with `reset_credits=UNKNOWN`; no blank line or heading when there are no credits) and bare `diag` credit line; the glossary in `docs/commands.md` names the five DO words, `fast`, usable and own share, reset credits | old texts; no glossary |

Guards that pass today: `diag quota` gives no `effective` for an aged parent whose stored row has a TTL (D2 c); with F-7D blocked by its own pace and a lower C-7D that is out and resets first, `next` is as today (D1; call `plan_decision` with `later=None`, else `not_before` wins and row resets are not read); in the framed summary the aged row stays `refresh`; two accounts with one pool name do not cap each other in `diag quota`; a reset row keeps its share; plan, `diag quota` and readiness give equal usable and own share on the store above; ceiling 10 gives no pick and 15 picks ag; the aged row's refresh hint; `fixtures/monitor/main-80.txt`.

## Documents to update
`docs/commands.md` (glossary, JSON table, the D7 loop after `:237-245`); `docs/monitor-fields.md` (summary action, `own_left_pct`); lesson `parallel-quota` (the D7 loop, `reset_credits=0`), then `docs/lessons.md` and the eight goldens; `changelog.d/` with the Compatibility table; `docs/design/README.md`. Close #1278 when merged; answer #1279 item 1 with D7.

## Order of work
(1) Failing tests. (2) D1 and D3: `_design_pool`, POOL row, note, summary rows. (3) D2: `diag quota`. (4) D4 to D6: legend, `SKIP`, credit texts. (5) Documents and goldens. Steps 2 and 3 are separate pull requests; they share no code.

## Not worth doing
- `pick.max_pace_pp` in config: the limit is the caller's and changes per run.
- A ceiling for `monitor --json`, `--all` or text `--brief` (refused with a clear error today); a refresh inside `diag` (it only reads); `--until`, a monitor event, a formula for the caller's own limit (D7).
- One PACE in the summary: with a frame it is the window's own (G-5H -34.67), without one the weekly pool's (+11.47). After D3 the action no longer follows the first.
- Moving `effective=` out of the `diag quota` row, and shortening the aged row and the `next:` line (107 and 132 columns in the run): shipped texts with readers, and no defect asks for it.

## Refused points of the score
| Point | Evidence |
|---|---|
| 3, in part: every summary action from the plan row | Run: the aged cx X-7D is `refresh` with a frame and `ok` from the plan row (`PLAN_DO`, `diag_plan_view.py:30`, `:445`). The rule would replace `refresh` by `ok` on an aged pool. D3 keeps `refresh`. |
| 8b, in part: the note for any aged parent | The plan row's `parent` of a short window is its weekly sibling (`diag_read_model.py:513-515`), which does not cap the share. The note is limited to the scoped parent (`quota_projection.py:34`). |

## Not known
The bytes of the three new lines against the 2400-byte text budget. DECIDE lines were not run (the harness has no rates; read at `diag_plan_view.py:373-382`). The human monitor with `--max-pace-pp` and `diag quota` on a real store were not run. Whether outside scripts match `available=`, `Credits cx:` or the summary `action`. Whether the summary's PACE should also be one number.
