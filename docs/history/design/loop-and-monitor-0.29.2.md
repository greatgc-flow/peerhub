# Feedback loop and monitor (0.29.2)

Status: **BUILT in 0.29.2** (2026-11-30); sections 7 and 8 record the review decisions and the progress. Inputs: the efficiency review and the cross-review of the
AI feedback loop and the human monitor (cx.astra 68/64, the former Argon seat 78/71, 2026-11-30), the maintainer's requests of the same
day, and a harvest of a downstream project's peer lessons (53 entries, 11 about PeerHub, 4 not yet in PeerHub's lessons).

The maintainer asked, 2026-11-30:

- 「관련 교훈은 개선 또는 타 세션이 참고 할 수 있도록 peerhub 작업시나리오 내에 넣어줘. 제안안으로 ㄱㄱㄱ」
- 「모니터링은 bar 를 좀더 길게? 해주고, 시각 효과? 에 신경을 써줘. 그리고 잔여 % 도 소수점이 필요」

## 1. Findings

| Area | Finding | Evidence |
|---|---|---|
| Loop: delivery | Cheap: `guide` 1.6 KB per session, `explain lessons --since` 192 B after 0.29.1 | measured |
| Loop: currency | The most-read text is stale: `guide` still says "3 independent peers, unanimity" and `batch run tasks.json`; practice and 0.29.0 docs use the two-seat `batch run --prompt-file F --to ...`; no line on OK% or marking only unusable replies | `peerhub guide` |
| Loop: input | 103 issues since 2026-11-01, essentially all by the lead; no experience report from peers or downstream projects, while one downstream project holds 11 PeerHub-related lessons | issue list; downstream lesson file |
| Monitor: compact | 24 lines, high signal (header verdict, pools, running, recent) | snapshot |
| Monitor: expand | 371 lines; SESSIONS 102 + USAGE 102 = 204 lines (55%) of raw per-session samples; QUOTA repeats the POOLS table (14); each RECENT ask carries its own `peerhub outcome` line (20) | snapshot |
| Monitor: missing facts | per-profile usable rate (75-99% on the shared store), failed replies, an ask's input size (20-60M on some cx asks) | profile stats, store |
| Monitor: bar | 8 cells at minimum, 16 at the middle stage, up to 40 only on very wide terminals; whole-cell fill, so a 16-cell bar moves in 6.25-point steps | `quota_format.BAR_CELLS`, `monitor_format.BAR_MIDDLE_CELLS` |
| Monitor: LEFT | whole percent (`12%`) although agy reports 0.1208 and others two decimals | `format_percent`, readings |

## 2. Changes

### A. Feedback loop

A1. `peerhub guide` (cap 1,600 bytes, unchanged):
- `Votes:` -> "routine check = ONE reviewer; consequential (release, schema, deletion, public API) = two seats of different
  families in one command: `batch run --prompt-file F --to cx:cx.astra --to ag:ag.neon` (fresh, read-only, own empty
  folder; class review). Reply VERDICT / BLOCKERS / NITS."
- `Batch:` keeps the load and quota facts and drops the manifest-first example (a manifest only for different prompts or
  repository access).
- One line: "Results: profile stats OK% counts usable replies; mark only a reply you did not use (receipt `mark if unusable:`)."
- Make room by trimming the `Models:` model list. See the [current top-tier guidance](../../batch.md#choosing-profiles-and-concurrency-manual).

A2. A currency test: every `peerhub ...` command shown in `guide` must parse with the current CLI parser (no unknown
subcommand or option). This catches the next drift mechanically, at no runtime cost.

A3. Lessons from the downstream harvest, folded into existing lessons (no new lesson ids, so `explain lessons --since 0.29.1`
shows them):
- `ag-recipe`: a headless agy seat composes its own helper commands (an existence check, `git log`) when its rules list
  commands, and one denied command empties the whole reply. Say "use ONLY your file read tool; run NO shell command" for
  reading tasks; diagnose a `denied_empty` from the agy brain transcript (`.system_generated/logs/transcript.jsonl`,
  field `error`), not by guessing.
- `independent-peer-votes`: re-review rounds on one reused stream grew to 4.79M cumulative input over 7 rounds (ag 177k
  by round 6); a fresh stream with a self-contained delta (the diff plus the previous findings) cost 16k for the same ag
  round. Re-vote fresh; cap rounds; deep-effort seats re-read the whole packet each round, so rechecks go to an
  effort-level seat with a short handoff. Also replace the 3-peer unanimity text with the two-seat command (as A1).
- `cc-allow-rules` (cx part): in the cx Windows sandbox a bash wrapper dies (Git Bash cannot map its shared memory) and
  `tempfile.TemporaryDirectory` folders (mode 0o700) cannot be reopened; give tools a `.cmd` entry that does not start
  bash, and run such suites in the lead session.
- `store-and-upgrade`: an upgrade plan is blocked while an ask lease is live (wait for the lane); after an upgrade the
  lane sandbox write roots can change, so probe one write from a lane before the next wave.

A4. Input channel: one line in the lead rules and the session-start prompt: "when a PeerHub surprise costs an ask, file
an experience report (or add it to the downstream lesson file and harvest it)". No automatic promotion, no new store.

### B. Monitor

B1. Bar (both views; rich and plain):
- Longer: minimum 12 cells (was 8), middle stage 24 (was 16), maximum 40 (unchanged); the layout gives the bar the room
  the narrower LEFT and FAMILY cells leave.
- Smoother (unicode only): the filled edge uses eighth blocks (`▏▎▍▌▋▊▉`), so a 24-cell bar resolves about 0.5 points;
  the even-burn tick `|` stays; plain stays ASCII (`#`, `.`, `|`).
- Colour (rich only): the filled part keeps the pace-band colour; the empty track is dim; the tick is bright. No new
  colours or thresholds: the existing pace bands and reserve states are the only sources.

B2. LEFT with one decimal in the monitor (`12.1%`, `99.0%`, `<0.1%` for a tiny nonzero value): pool table, header
`min quota`, QUOTA soonest-exhaust line. One named constant (`LEFT_DECIMALS = 1`). `diag --plan` (the AI view) keeps
whole percent: its pace columns carry the decision and every byte is read by an AI each turn.

B3. Expand density:
- USAGE: the per-peer summary that the bounded view already renders (tokens, sessions with and without usage, cache
  share) plus the three heaviest sessions (`handle | input | cache`), instead of one line per session.
- SESSIONS: per peer, sessions sampled, resumed share (generation > 1), the three most-used sessions; the full list stays
  in `--json`.
- QUOTA: drop the second pool table in expand (POOLS shows it); keep the QUOTA header line with the soonest exhaust and
  the ACCOUNTS rows.
- RECENT: the `peerhub outcome <id> <rejected|retried>` syntax once below the list, not under every ask; the ask IDs stay.
- Target: about 150 lines instead of 371 on the same store.

B4. Reliability in both views: one line under RECENT, `usable 24h: cx.effort 98% (1 failed) · ag.neon 94% (2) · ...`,
from the `profile stats` definitions (usable, failed, open), most failures first, window named once
(`RELIABILITY_WINDOW_HOURS = 24`). Compact truncates by width; expand shows all profiles with asks in the window.

B5. Input size: compact RECENT gains an `in` cell (`63.6M`), expand already shows it; no threshold, the human compares.

B6. Links: a failed RECENT ask's state links to the guidance anchor of its error code (`docs/guidance-reference.md#<code>`),
like pool states already link to their docs anchor; nothing new when links are off.

## 3. Not built

A third monitor mode, a health score, hard-coded alert thresholds, an interactive TUI, automatic lesson promotion, a
second lesson store, whole-percent-to-decimal in `diag --plan`, per-session rows in compact.

## 4. Requirement rows (drafted)

| ID | Requirement | Test |
|---|---|---|
| R-guide-commands-parse | Every `peerhub ...` command in `peerhub guide` parses with the current CLI. | `tests/communication/package/test_guide_currency.py` |
| R-monitor-left-decimal | Monitor LEFT, header minimum and soonest-exhaust show remaining quota with one decimal; `diag --plan` keeps whole percent. | `tests/communication/diag/test_monitor_visuals.py` |
| R-monitor-bar-resolution | The pool bar is at least 12 cells, 24 at the middle stage, and in unicode resolves an eighth of a cell; plain stays ASCII. | `tests/communication/diag/test_monitor_visuals.py` |
| R-monitor-reliability-line | Both views show usable rate and failed count per profile over a named window, from the profile stats definitions. | `tests/communication/diag/test_monitor_visuals.py` |
| R-monitor-expand-density | Expand summarizes sessions and usage per peer with the heaviest three, shows the pool table once, and prints the outcome syntax once. | `tests/communication/diag/test_monitor_visuals.py` |

## 5. Order (TDD)

1. Lessons and guide (A1-A4) with the currency test.
2. `format_percent` decimals and the bar (B1, B2) with unit tests on the formatters, then the layout widths.
3. Reliability line and `in` cell (B4, B5) from a shared helper over `ask_measurements`.
4. Expand density (B3) and the failed-state link (B6).
5. Eyeball compact and expand, rich and plain, at 80, 100 and 140 columns; full suite; review; release.

## 6. Risks

- Monitor tests pin many exact strings; each change updates its own snapshot tests, not unrelated ones.
- Eighth blocks are ambiguous-width in some East-Asian terminals; plain view (`--view plain`, `PEERHUB_MONITOR_VIEW`)
  already exists for that and stays ASCII.
- The usable line reads the store with its own window-bounded query, at most once a minute per store in the monitor (a
  failed read is not cached) and once per `diag --plan` run.

## 7. Design review (2026-11-30) and decisions

cx.astra 79, the former Argon seat 86 (mean 82.5). Decisions taken into the build:

| Finding | Decision |
|---|---|
| `100.0%` widens LEFT by two columns, so LEFT cannot fund the bar (both) | Budget each table separately. At 100 columns the reference POOLS bar grows from 16 to 24 cells; at 80 columns the 8-cell fallback stays, and pool name, state and LEFT are kept first. `BAR_CELLS` stays 8 as the fallback, `BAR_MIDDLE_CELLS` becomes 24. |
| Eighth blocks do not fit the half-height child glyphs (ag) | Fractional edge only on parent rows; child rows keep whole cells (`▬`/`╌`, `▏` floor when tiny). |
| The tick can overwrite the fractional edge (ag) | The even-burn tick wins a collision (it carries the pace decision); documented. |
| One uniform colour per bar cell cannot dim the track (ag) | `quota_bar` keeps returning plain text for width math; the rich painter colours spans after padding: fill in the existing pace or reserve colour, tick bright, track dim. |
| Boundary output (cx) | `0.0%` at zero, `<0.1%` for a positive value below 0.1%, `100.0%` at full; the missing-reading marker and `diag --plan` stay as they are. |
| Ambiguous-width glyphs (both) | Plain view stays ASCII (`#`, `.`, `|`, ASCII separators); `--view plain` / `PEERHUB_MONITOR_VIEW=plain` is the documented fix. |
| Guide example without the `peerhub` prefix; placeholders (both) | Guide commands are written in backticks with the prefix; the test parses each backticked command, asserts both seats in the consultation and the 1,600-byte cap; angle-bracket placeholders map to valid dummies. |
| "A reply you did not use" vs the OK% definition (cx) | "mark only unusable replies". |
| Lessons discovery (cx) | The four lessons carry `updated = "0.29.2"`; a test checks they appear in `explain lessons --since 0.29.1`. |
| Reliability denominator and read cost (both) | usable / (usable + failed), open excluded; rendered `98% (1/52 failed)`; reuses `aggregate_profile`; `ask_measurements` gains a `since` filter in SQL so a refresh reads only the window; truncation at a profile boundary with an omitted count. |
| Ranking keys (cx) | Heaviest sessions: provider input tokens, descending, handle as tie-breaker; most-used sessions: uses, descending, handle; three overall. |
| Compact `in` cell at 80 columns (ag) | Fitted independently and dropped first below the width that holds the existing cells. |
| Failed-state links (cx) | Only where the error code resolves through the existing guidance-link mechanism. |
| A4 placement (ag) | Lead rules and the session-start prompt only; not in `guide`. |

## 8. Purpose, added scope and progress

The maintainer, 2026-11-30: 「monitoring(AI/인간용) 목적은 비용 대비 효율을 극대로 하기위한 오케스트레이션이야.」 So the
reliability line serves both readers:

B7. `peerhub diag --plan` (the AI view) gains one bounded line after the load line, from the same helper as B4:
`usable 24h: cx.effort 98% 1.9M in/ok · ag.neon 94% 25k in/ok · ...` (usable rate and input tokens per usable reply per
profile with asks in the window; at most the profiles that fit about 200 bytes, most used first). It lets the
orchestrating AI pick the seat with the best cost per usable reply without reading `profile stats`.

The view restructure for frequent monitor changes is designed separately: [monitor view structure (0.30.0)](../../design/monitor-view-structure-0.30.md).

Progress (resume here after a session break):

| Step | State |
|---|---|
| Design, review (cx.astra 79, the former Argon seat 86), decisions | done (commits a3e239d4, 22432525) |
| A1-A4 guide, parse test, lessons, lead rule | done (b53f7781) |
| B1 bar (24-cell middle stage, eighth-block edge, span colours), B2 one-decimal LEFT, goldens `--all` | done (e35f6665, 2022be1f) |
| B4 usable line in both views, B7 diag --plan line | done (de4168b0) |
| B3 expand: sessions and usage summaries, outcome syntax once | done (de4168b0); expand 371 -> 159 lines on the shared store |
| B3 duplicate QUOTA table, B5 compact `in` cell, B6 failed-state links | moved to the 0.30 view restructure: column changes are cheap on the column-spec engine and expensive in today's string-pinned tests |
| Eyeball, full suite, release review (with part two: cx.astra 74, then 85 after fixes), release | done in 0.29.2 |
