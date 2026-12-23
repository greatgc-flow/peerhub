# Quota views state one truth (#1278, #1279 item 1)

Status: draft, design only. Line references are to main `864769a5` (v0.47.15).

## Problem
On 2026-12-20 a lead moved nine lanes between pools on what `diag --plan`, `diag quota` and `monitor` showed. The views disagreed about one pool and did not show what the caller's own pace limit would refuse (#1278). Since then #1294, #1296, #1283 and #1299 added the DECIDE board, `--max-pace-pp`, `--pace-until` and `next.not_before`. This paper says what is still wrong and decides only that.

## State on main
Run: one scratch test through `main(["diag", "--plan", ...])` with the harness of `tests/communication/diag/test_diag_plan_retry.py:62`. Store: cc C-7D 22% left (PACE +6.36), cc F-7D 40% left, ag G-7D PACE +11.47, ag G-5H 80%, cx X-7D aged. Profiles: `cc.standard` (C-7D), `cc.fable` (C-7D, F-7D), `ag.default`, `cx.default`.

| # | Defect | Main now | Left |
|---|---|---|---|
| 1 | PICK ignores the caller's pace limit | Done. `--max-pace-pp N\|PEER=N`, `--pace-until` (`decision_options.py:24-59`, `diag_plan_view.py:126-134`). Run: ceiling 10 gives `PICK  -  over ceiling 10pp 2, quota pace calls for rest 2` and `USABLE 0/4`; ceiling 15 gives `PICK  ag.default`. | Nothing. The config form `pick.max_pace_pp` is not built and not needed. |
| 2 | Nested pool share differs | Open. The POOL row prints the own share and own reset (`diag_plan_view.py:438-443`) while PICK and DECIDE use the capped one (`:67`, `:129`, `:151`). Run: `  cc F-7D  ok  40%  +6.36  in 2d19h`, no note; JSON `left_pct` 40.0, `effective_left_pct` 22.0. `diag quota` and `diag readiness` each apply their own cap rule (`diag_quota.py:510-527`, `diag_readiness.py:116-128`). | D1, D2, D3 |
| 3 | `DO rest` reads as a block | Partly. DECIDE says `over pace` or `pool out` (`diag_plan_view.py:299-302`). The POOL row still prints `rest`, and nothing says an ask still runs. Run: `cc C-7D  ok  22%  +6.36  ...  rest`. | D4 |
| 4 | Aged readings not called out | Done. Run: `cx X-7D  aged  76% ... hold \| peerhub observation refresh --peers cx` (`:723-724`); an aged pick ends `aged; refresh` (`:981`); `next` says `refresh` when every pool is aged (`:907-911`). | Nothing. No refresh inside `diag`: it only reads. |
| 5 | Reset-credit footer | Open. Run of `format_quota_table`: `reset credits (read-only; durations computed at read time)`, then `  cx       MEASURED  age=2m     available=0 nearest=-` (`diag_quota.py:594`, `:626`). | D6 |
| 6 | USABLE gives no reasons | Partly. With no pick the PICK line counts the reasons, and JSON has a reason per profile in `decision.families`. With a pick, text shows none. Run: `USABLE 2/4 profiles: ag.default cx.default`. | D5 |
| 7 | #1279 item 1: wait form | Covered by `next.not_before` (#1283). Run with ceiling 10: `next: ag G-7D not before 13:13Z (in 2h25m) if nothing more is used; then peerhub observation refresh --peers ag`. | D7: document, do not build |

Found while checking, same root as defect 2:
- `--monitor summary` and `--brief --json` put two meanings in the `left_pct` column: the capped share with a monitor frame (`diag_plan_view.py:675`), the own share without one (`:650`). Run without a frame: `["quota:cc:F-7D","ok",40.0,...]`.
- `diag quota` caps a child by a parent whose window has already reset. Run: C-7D reset 60 s ago, still `effective=22% (limited by quota:cc:C-7D)`. Plan and monitor do not cap there: such a reading has state `reset` and cannot limit (`pool_health.py:145-147`).
- `diag quota` caps without the profile test that plan and monitor apply (`quota_windows.py:111-113`). Read in the code, not run.

## Requirements
1. Every view takes a pool's usable share, own share, capping pool and reading age from one function. No view applies the cap rule itself.
2. Where a view shows one LEFT number for a pool, it is the usable share. The own share appears only next to it, with the capping pool named.
3. The text says which words are advice and which are a block.
4. With a pick present, the plan still says why the other profiles were skipped.
5. Reset credits cannot be read as quota left.
6. Existing JSON keys keep their names and meanings. `rest`, `hold` and `fast` stay.
7. New text lines fit 80 columns.

## Decisions
**D1. One function.** `usable_share(row: PoolRow) -> UsableShare` in `peerhub/extensions/quota_read_model.py`. It reads the row that `project_pool_rows` (`:35-52`) already builds for the plan and the monitor. It adds no rule.

| Field | Holds | None or false when |
|---|---|---|
| `left_pct` | share a caller can use: the lower of own and parent, by `limit_pool_health` | no usable reading (state `?`, `reset`, `n/a`) |
| `own_left_pct` | the pool's own reading | the pool has no measured reading |
| `limited_by` | ref of the parent that lowers the share or worsens the state | the pool's own reading is the limit |
| `age_s` | age of the oldest reading the share is read from (own, and the parent when capped) | no reading |
| `aged` | that reading is past its TTL | fresh, or no reading |

Rejected: a new cap rule in a fourth place, or new JSON keys per view. Every value exists already; the fault is that three places work it out.

**D2. Views that compute it themselves today, and what changes.**

| View | Today | After |
|---|---|---|
| `diag --plan` POOL row, summary and brief JSON rows | own share and own reset (`diag_plan_view.py:438-443`, `:650`) | `left_pct` and the reset of the usable share |
| `diag quota` | `_limit_scoped` (`diag_quota.py:510-527`): caps when both states are MEASURED | `project_pool_rows` on the same readings |
| `diag readiness` | its own loop (`diag_readiness.py:116-128`) | the same call |
| `diag --plan --all`, `--brief` text, PICK, DECIDE, USABLE, monitor | already from `PoolRow` or the plan row | no change |

Rejected: leaving `diag quota` as "raw evidence". It prints `effective=`, so it states a usable share, and today that share can differ from the plan's.

**D3. The capped pool in text.** The LEFT cell holds the usable share. A note line under the row names the cap, in the words the monitor already uses (`monitor_format.py:324-326`). Rejected: `22% eff (own 40%, capped by C-7D)` in the row, as the issue asks. It does not fit the row in 80 columns, and `limited by` is already the word in four views and the JSON key.

**D4. Words.** No rename.

| Fact | Text | JSON |
|---|---|---|
| Pace advice: PICK skips the pool, an ask that names the profile still runs | DO `rest`; STATE `fast` (forecast runs out before reset, 2+ samples); DECIDE `over pace` | `action: "rest"`, `state: "fast"` |
| Block: nothing to use, or unknown | DO `wait`; STATE `out`, `blocked`, `?`; DECIDE `pool out` | plan `action: "blocked"`; summary and monitor `"wait"` |
| The caller's own limit | `over ceiling Npp` | the same text in `decision.families[].candidates[].reason` |
| No advice | DO `ok`; `hold` on an aged row | plan `action: "hold"` |

One line under the POOL table, only when a row says `rest` or `wait`, states the difference. Rejected: `slow down` or `over pace +15.9pp` in the DO cell. A script that matches `rest` would stop matching and read the pool as free, which is the wrong direction. Text and JSON would also use different words for one action.

**D5. Skipped profiles.** When PICK names a profile and others were skipped, one `SKIP` line before USABLE gives the counts in the words of the empty PICK line (`no_pick_reason`, `diag_plan_view.py:181-184`): at most three reasons, then `+N`. Full JSON gets `skipped`, an object of reason to count, `{}` when none. Rejected: reasons on the USABLE line. It is the longest line already, and callers read the profile list from it.

**D6. Reset credits.** A blank line, a heading that says what a credit is, and `reset_credits=N` in place of `available=N`. JSON does not change.

**D7. No `--until`.** A caller can wait with what exists:
1. `peerhub diag --plan --json --monitor summary --max-pace-pp cx=15` (add `--peer cx` to ask about one peer).
2. If `pick` is not null, launch. Else sleep until `next.not_before`.
3. `peerhub observation refresh --peers cx`, then step 1.

`not_before` is when PeerHub's PICK would choose. `rest` outlasts any ceiling above about 4.8 pp, so a caller that launches on its own limit alone can go sooner. That needs no new command either: full JSON gives `pools[].pace_inputs.own` (`remaining_fraction`, `window_started_at`, `resets_at`), and PACE reaches the ceiling at `start + (1 - remaining - ceiling/100) × (reset - start)`. Rejected: a blocking `--until "cx<15"` or a monitor event. It would hold a process open only to sleep, and it must still refresh at the end, which is a provider call inside a read command.

## Exact outputs
`diag --plan`, the store of the run above. The note line is indented two spaces more than its row. The summary and brief JSON row becomes `["quota:cc:F-7D","ok",22.0,6.36,"1d23h","2026-11-10T10:22:41Z","rest"]`.

```
POOL       STATE     LEFT  PACE(pp)  RESET                   DO
cc C-7D    ok         22%     +6.36  in 1d23h (11-10 10:22Z)  rest
  cc F-7D  ok         22%     +6.36  in 1d23h (11-10 10:22Z)  rest
    limited by C-7D (own 40%)
ag G-7D    ok      80.53%    +11.47  in 6d10h (11-14 21:17Z)  ok
  ag G-5H  ok         80%    +11.47  in 2h12m (13:00Z)       ok
(rest: over pace, PICK skips it, an ask still runs; wait: nothing left)
PICK  ag.default  pool=quota:ag:G-5H  left=80%  pace=+11.47pp
SKIP  quota pace calls for rest 2
USABLE 2/4 profiles: ag.default cx.default
```

`diag quota`: the row keeps its columns and measurements and loses the `effective=` tail (shown here with its padding cut). A note line follows it.

```
pool quota:cc:F-7D
  cc   quota   MEASURED   age=2m   src=claude_cli_usage  remaining_fraction=0.4
    usable 22%, limited by C-7D (own 40%)

reset credits (spare window restarts; not quota left)
  cx       MEASURED  age=2m     reset_credits=0 nearest=-
```

JSON, no new key except `skipped`:

| Key | Meaning | Null |
|---|---|---|
| plan `pools[].left_pct` | own share | no measured reading |
| plan `pools[].effective_left_pct` | usable share | no usable reading |
| plan `pools[].own_left_pct` | own share, set only when capped | not capped: read `left_pct` |
| plan `pools[].limited_by` | capping pool ref | not capped |
| summary and brief `pools[][2]` | usable share, with or without a monitor frame | no usable reading |
| monitor `decision.pools[].left_pct` | usable share | no usable reading |
| monitor `decision.pools[].own_left_pct` | own share, always set | no measured reading |
| `diag quota` `items[].effective` | present only when capped | key absent |

## Error and unknown cases
| Case | Result |
|---|---|
| A profile's pool has no reading | all fields None, `aged` false; text `?`; PICK reason `unmeasured pool`. No change. |
| Parent missing, aged, `?`, reset or `n/a` | no cap; the row shows the own share and no note. The plan still blocks a child whose weekly parent is unknown (`diag_read_model.py:774-777`). |
| Child aged | no cap is applied (`pool_health.py:185`); `aged` true; the row keeps `aged`, the last value and the refresh hint. |
| Parent and child equal | no cap, no note (`quota_projection.py:45`). |
| Parent only worsens the state | `limited_by` set, share unchanged; the note is `limited by C-7D` without `(own ...)`. |
| Bad `--max-pace-pp` or `--pace-until` | parser error, as today (`decision_options.py:35-58`). |
| Ceiling given to `--all`, text `--brief` or `monitor --json` | parser error, as today (`diag_cmd.py:472`, `monitor.py:124`). |
| Store missing or unreadable | each view's present message. No change. |

## Compatibility
Places in this repository that read the words (a search for the quoted words):
- `rest`: `diag_plan_view.py:30`, `:59`, `:146`, `:301`, `:448`, `:889`, `:893`; `diag_read_model.py:439`, `:478`, `:484`, `:682`, `:863`; `view.py:184`, `:193`, `:207`, `:238`; `monitor_format.py:279`, `:362`; `monitor_view_model.py:153`; `pool_health.py:74`.
- `hold`: `diag_plan_view.py:30`, `:68`, `:722`; `diag_read_model.py:438-439`, `:476`, `:480`, `:488`.
- `fast`: `pool_health.py:24`, `:88`; `diag_plan_view.py:145`; `diag_read_model.py:774`, `:780`; `view.py:211`; `monitor_format.py:278`; `monitor_layout.py:301`, `:304`.
- Printed for people: `PLAN_LEGEND` (`diag_read_model.py:434-435`), `monitor_legend.py:18`, `:24`, `lessons.toml:15`, `:268`. `tools/quota_report.py:234` has its own `fast` (PACE above 10) and does not read PeerHub's.

A changed word would silently change PICK (`:68`, `:863`), the DECIDE reason (`:145`, `:301`) and the monitor colours and glyphs, and outside the repository any launcher that matches the DO cell or `action`. So no word changes.

What users who do nothing will see:
- The POOL row and the summary and brief JSON row of a capped pool show a lower LEFT and a nearer reset. A script that read 40% reads 22%, the number PICK already used.
- Three new text lines can appear: the `limited by` note, the legend and `SKIP`. A script that takes "the line before USABLE" as PICK must match the `PICK` prefix. USABLE stays last.
- `diag quota` text: ` effective=N% (limited by REF)` moves from the row to a note line, and `available=N` becomes `reset_credits=N`. A script that matches either string stops matching.
- `diag quota` and `diag readiness` no longer cap by a parent whose window has reset or whose profiles do not contain the child's. The JSON `effective` key is then absent.
- `--pick`, `--by value`, DECIDE, PICK, USABLE, monitor text and monitor JSON do not change.

## Tests
New file `tests/communication/diag/test_quota_views_one_truth.py`.

| Test | Fails today because |
|---|---|
| Plan text, F-7D 40% under C-7D 22%: the row shows 22%, the parent's reset and the note | the row shows 40%, the own reset, no note |
| Summary JSON without a monitor frame: F-7D `left_pct` 22.0 | it is 40.0 |
| Summary JSON with and without a frame gives the same pool rows | the two branches differ for a capped pool |
| `diag quota`, parent reset 60 s ago: no `effective` | `effective` 0.22 is present |
| `diag quota`, child profiles not inside the parent's: no `effective` | it caps |
| One store read by plan, monitor model, `quota_report` and readiness: the same usable share, own share and `limited_by` for every pool | the two cases above |
| Parent only worsens the state: the note has no `(own ...)` | no note line exists |
| Plan text with a pick and skipped profiles has `SKIP`; full JSON has `skipped` | neither exists |
| The legend line appears with a `rest` or `wait` row and not otherwise | no such line |
| `diag quota` footer: blank line, new heading, `reset_credits=0` | old heading, `available=0` |
| The new text lines of the fixture are at most 80 columns | the lines do not exist |
| `docs/commands.md` glossary names `rest`, `fast`, `hold`, `wait`, usable and own share, reset credits | no glossary |

Guards that pass today and must still pass: ceiling 10 with G-7D at +11.47 gives no pick and the reason, ceiling 15 picks ag; an aged row carries the refresh hint; the byte budgets of `test_diag_plan_budget.py:27`; the monitor golden `fixtures/monitor/main-80.txt`.

## Documents to update
- `docs/commands.md`: a glossary (the D4 table, usable and own share, reset credits), the JSON null table, the D7 loop and formula after the `not_before` paragraph (`:237-245`), the `diag quota` row.
- `docs/monitor-fields.md`: `own_left_pct` is always set in the monitor and only when capped in the plan.
- `docs/monitor.md`: point to the glossary.
- Lesson `parallel-quota`: the D7 loop with a ceiling. Regenerate `docs/lessons.md` and its goldens.
- `changelog.d/`: one entry with the Compatibility list.
- `docs/design/README.md`: this file. Close #1278 when merged; answer #1279 item 1 with D7.

## Order of work
(1) Failing tests. (2) `usable_share`, and `diag quota` and `diag readiness` on `project_pool_rows`. (3) Plan POOL row, note line, summary and brief rows. (4) `SKIP`, `skipped`, the legend line, the reset-credit footer. (5) Documents, goldens, changelog. Steps 2 and 3 can be one pull request, step 4 a second.

## Not worth doing
| Item | Reason |
|---|---|
| `pick.max_pace_pp` in config | The limit is the caller's and changes per run. A stored copy would be a second place to keep it, and PeerHub would hold caller limits. |
| A ceiling for `monitor --json`, `--all` and text `--brief` | They are refused with a clear error. `diag --plan --json` is the form for scripts. |
| Refresh inside `diag --plan` | `diag` reads only. A refresh is a provider call. |
| `--until` or a monitor event | D7. |
| Renaming `rest`, `hold`, `fast`, or the `left_pct` keys | Compatibility. |
| Making `own_left_pct` mean the same in plan and monitor JSON | Either change breaks a reader. The documents state the difference. |
| Shortening the aged row and the `next:` line to 80 columns | Shipped work (#1283), outside this paper. In the run they are 107 and 132 columns. |

## Not known
- Whether any outside script matches ` effective=` or `available=` in `diag quota` text.
- The DECIDE lines were not in the run (the harness has no rates). Their width and their text for a capped pool were read from the code only (`diag_plan_view.py:373-382`).
- `--peer cx` in step 1 of D7 was read (`diag_read_model.py:338`, `:355`), not run.
- The human monitor with `--max-pace-pp` was not run.
- Whether `age_s` should be the older of two readings when capped. Both are fresh then, so the difference is under the TTL. Recommended as written.
- The byte cost of the three new lines against the 2400-byte text budget on its fixture.
