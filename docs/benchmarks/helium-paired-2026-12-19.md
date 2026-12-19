# Gemini Helium paired rounds, 2026-12-19

## Purpose

The [2026-12-19 live check](../model-profiles/live-check-2026-12-19.md#gemini-helium) ran each setting once. Helium
Medium scored top regex 115/115 in 90 s where Hydrogen Medium crashed at 18/115, but one run each does not meet the
paired-round rule of the [effort review benchmark](effort-review-2026-12-02/README.md#method). This run applies that
rule to two questions: can `ag.effort` (Hydrogen Medium) move to Helium Medium, and can `ag.deepthink` (Neon Medium)
move to Helium Medium or Helium High?

## Method

- Tasks: the [regex benchmark](profiles-top-2026-11-10/README.md) (top, 115 cases), the
  [interpreter benchmark](profiles-hard-2026-11-10/README.md) (hard, 100 cases) and the three stage-1 modules of the
  [effort review benchmark](effort-review-2026-12-02/README.md) (`render_budget`, `settings_overlay`,
  `parcel_events`, six seeded defects each). Prompts, graders and keys are unchanged.
- Settings: `gemini-helium-medium`, `gemini-4-hydrogen-medium`, `gemini-4-neon-medium` and `gemini-helium-high`.
  `gemini-4-hydrogen-high` (`ag.hydrogen`) ran the top task in each round to refresh its card.
- Three rounds. Each round ran one fresh read-only `peerhub ask ag --model SLUG --fresh` per setting and task, each in
  its own empty folder outside the repository, three at a time, agy 1.6.1 on the PkgDev host. Within a round the
  settings of one task ran side by side. The setting order rotated between rounds. Round 1's Helium High runs were
  added after round 2 (05:33Z to 05:36Z), when Helium High joined the Neon comparison.
- Rounds ran from 05:14Z to 05:50Z. The JSON reply carries no answering model for agy, so the selection evidence is
  the named `PONG` probes below. Every run returned `delivered` and reported its output tokens.
- Decision rule (from the effort review benchmark, applied to a model switch): the candidate replaces the incumbent
  only if, for every task and round, it passes every case (top, hard) and finds every defect ID (review) that the
  incumbent passed or found in the same round, at lower cost.

Harness: [`run_round.py`](helium-paired-2026-12-19/run_round.py) and
[`grade_runs.py`](helium-paired-2026-12-19/grade_runs.py). Grades with failed case numbers and matched defect IDs:
[`results.jsonl`](helium-paired-2026-12-19/results.jsonl). Replies: [`runs/`](helium-paired-2026-12-19/runs/).

## Results

Each cell is score, wall time and output tokens. Top is out of 115, hard out of 100, review is the 100-point review
score. Every review run found all six defects with no false finding.

| Round | Setting | Top | Hard | `render_budget` | `settings_overlay` | `parcel_events` |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Helium Medium | 115, 72 s, 17.0k | 98, 35 s, 7.8k | 100, 20 s, 3.6k | 100, 24 s, 4.5k | 100, 25 s, 4.1k |
| 1 | Hydrogen Medium | 115, 137 s, 31.7k | 98, 52 s, 11.2k | 100, 40 s, 8.4k | 100, 32 s, 6.1k | 100, 25 s, 3.5k |
| 1 | Neon Medium | 115, 246 s, 39.0k | 100, 129 s, 18.6k | 100, 83 s, 11.8k | 100, 54 s, 7.3k | 100, 57 s, 7.6k |
| 1 | Helium High | 115, 220 s, 62.7k | 100, 82 s, 20.6k | 100, 58 s, 13.1k | 100, 41 s, 8.7k | 100, 50 s, 10.4k |
| 1 | Hydrogen High | 18, 301 s, 71.5k | - | - | - | - |
| 2 | Helium Medium | 115, 78 s, 18.7k | 98, 34 s, 7.4k | 100, 22 s, 4.1k | 100, 28 s, 4.8k | 100, 27 s, 4.7k |
| 2 | Hydrogen Medium | 0, 136 s, 31.0k | 98, 51 s, 10.5k | 100, 34 s, 6.2k | 100, 32 s, 5.7k | 100, 28 s, 3.8k |
| 2 | Neon Medium | 115, 260 s, 37.0k | 100, 119 s, 16.9k | 100, 90 s, 12.1k | 100, 58 s, 7.4k | 100, 63 s, 7.9k |
| 2 | Helium High | 113, 282 s, 74.0k | 100, 94 s, 23.3k | 100, 66 s, 16.4k | 100, 47 s, 9.7k | 100, 46 s, 9.9k |
| 2 | Hydrogen High | 115, 263 s, 60.6k | - | - | - | - |
| 3 | Helium Medium | 115, 77 s, 17.1k | 100, 43 s, 8.3k | 100, 23 s, 4.4k | 100, 25 s, 4.7k | 100, 24 s, 4.3k |
| 3 | Hydrogen Medium | 18, 111 s, 24.9k | 98, 43 s, 9.0k | 100, 55 s, 5.6k | 100, 26 s, 4.7k | 100, 26 s, 4.6k |
| 3 | Neon Medium | 115, 260 s, 37.2k | 100, 107 s, 15.2k | 100, 96 s, 14.0k | 100, 52 s, 6.6k | 100, 64 s, 8.6k |
| 3 | Helium High | 115, 230 s, 59.8k | 100, 74 s, 18.6k | 100, 63 s, 15.5k | 100, 44 s, 9.5k | 100, 44 s, 10.8k |
| 3 | Hydrogen High | 115, 251 s, 56.3k | - | - | - | - |

Failures: every hard 98 missed cases 40 and 41 (`RecursionError` on a 1,000-term sum). Hydrogen Medium's top 0 and
18 and Hydrogen High's top 18 raised `UnboundLocalError` on every or nearly every case. Helium High's top 113 returned
`ERROR` on cases 59 (`([ab])\1`) and 88 (`a{2,}` on `a aaa`).

Means over the three rounds (time, output tokens): Helium Medium 76 s and 17.6k on top, 38 s and 7.8k on hard, 24 s
and 4.4k per review; Hydrogen Medium 128 s and 29.2k, 49 s and 10.2k, 33 s and 5.4k; Neon Medium 255 s and 37.7k,
118 s and 16.9k, 69 s and 9.3k; Helium High 244 s and 65.5k, 83 s and 20.8k, 51 s and 11.5k.

## Decision

| Pair | Round 1 | Round 2 | Round 3 | Rule |
| --- | --- | --- | --- | --- |
| Helium Medium vs Hydrogen Medium (`ag.effort`) | no loss | no loss | no loss | met |
| Helium Medium vs Neon Medium (`ag.deepthink`) | hard 40, 41 lost | hard 40, 41 lost | no loss | not met |
| Helium High vs Neon Medium (`ag.deepthink`) | no loss | top 59, 88 lost | no loss | not met |

- `ag.effort` moves to `gemini-helium-medium` (defaults `2026-12-19.3`). Helium Medium never lost a case or defect
  that Hydrogen Medium found, and it was faster on every task mean. It used fewer output tokens on every task except
  `parcel_events` (4.4k against 4.0k). Hydrogen Medium crashed on the top task in two of three rounds.
- `ag.deepthink` stays `gemini-4-neon-medium`. Neither Helium setting met the rule against it. `ag.effort` (Helium)
  and `ag.deepthink` (Neon) still give a batch two Gemini model families.
- `ag.helium` now pins `gemini-helium-high`, because Helium Medium is `ag.effort` and two profiles of one family may
  not share a binding. It stays opt-in and is not a top tier.
- `ag.hydrogen` (Hydrogen High) scored top 18, 115 and 115 here. With 18/115 on 2026-11-13 and 115/115 in the live
  check, it crashed in two of five runs; its card now says so.

Selection evidence: `tools.model_ping` returned exact `PONG` from `gemini-helium-medium` for `ag.effort` (05:52:00Z)
and from `gemini-helium-high` for `ag.helium` (05:52:09Z), agy 1.6.1
([current live check](../model-profiles/README.md#current-live-check)).

## Quota

agy `/usage` shows no separate Helium group, so the draw was read from the Gemini pools through `peerhub diag --plan`
between rounds. The Gemini weekly balance (`G-7D`) fell from 18.26% to 6.3% and the five-hour balance (`G-5H`) from
70.61% to 26.95% over the 63 runs (1.08M output tokens). The pools are shared with other sessions on the host, so
these drops are an upper bound for this run.

| Check (UTC) | `G-7D` left | `G-5H` left |
| --- | --- | --- |
| 05:14, before round 1 | 18.26% | 70.61% |
| 05:23, after round 1 | 17.32% | 65.69% |
| 05:37, after round 2 and round 1 Helium High | 10.61% | 42.19% |
| 05:45, after round 3 top | 8.4% | 34.56% |
| 05:50, after round 3 | 6.3% | 26.95% |

Limits: recall on the review modules is saturated (every run found 18/18), so the review tasks only guard against a
loss. Three rounds on five tasks is a small sample; the Neon comparison turned on two cases in each failing round.
