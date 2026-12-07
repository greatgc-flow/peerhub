# Delivery decisions · 6 December 2026

The owner funded 18 packages for 17.25–31 engineering lane-days. The [execution plan](05-execution-plan.md) is the operating document for lane briefs, ownership, batch gates, review, verification, quota and handoff. Deferred work has one trigger per entry in the [parked register](appendix-conditional.md).

## Critical path

Use the [forward/backward pass and resource-constrained schedule](05-execution-plan.md#schedule-and-resource-proof) for predecessors, float, merge order and completion forecast. B13 and B14 shipped in v0.31.0. The 8 December hold now gates execution of #605, #620 and #629 only ([Phase D](05-execution-plan.md#phase-d-execution-plan)).

## Owner decisions

| Open question | Default |
|---|---|
| Does an audit consumer require authenticated G3 evidence under #591? | Keep G3 observational and leave #591 open pending a named consumer. |
| Which additional installed seats may incur live qualification cost? | Use existing offline controls until the owner authorizes the binding and grant. |

## Decision log · round 21

- Owner decision, 2026-12-06. Execute Plan U with all implementation authored on X. Defer live qualification probes to [#686](https://github.com/greatgc-flow/peerhub/issues/686), removing their two starts and the B01a/probe slot.
- Drop lead-turn token cost, status-read matching, wake classification, automated restructure_trigger, parallelism scoring and pool-overlap classification. Manual review may reopen restructuring after two corroborated post-fix failures in 100 comparable asks.
- Drop token-payback scenarios and crossover estimates. No measured saving supports the conversion. Acceptance and the fresh/resume comparison are observe-only.
- Drop writer-window labels and the separate B26 predicate-cleanup project. Production moves require a recorded boundary cost.
- Close #588 item 1 for the current launcher. Keep the batch guide, terminal markers and scoped show. The parked register holds the independent-observer trigger.
- Consolidate B00/B31, B01a/B04 and the four characterization captures. Reduce B07 health reporting to one count. Keep B14 ref creation and the validator assertion. Park #620’s expected_before suggestion until a caller outside main-push needs the exception. The reduced package touches ref creation and validator assertions.
- Preserve the owner’s 8 December holds on #605, #620 and #629. All other deferred work has a single entry in the [parked register](appendix-conditional.md).

## Decision log · round 22

This is the Phase D revision of 7 December 2026, at `93cc9113` (v0.31.0), revised as r2 after the round 1 independent review (cc.fable, 59/100) and owner ledger rows 108–109. It is laid out in the [intake](01-requirements.md#phase-d-intake--7-december-2026), [scores](02-analysis.md#phase-d-scoring), [packages](03-design.md#phase-d-packages) and [schedule](05-execution-plan.md#phase-d-execution-plan).

- **Funding.** D0–D5, D7, D8, D9a and D10 are funded: 22.5 likely service hours, 2.8 lane-days (PERT 3.1).
  - Critical path: M1 → D9a, 7.75 h.
  - Likely finish: Tue 8 Dec 12:45 KST in RAM band A; Wed 9 Dec 11:30 serialized.
- **Dispositions.** 11 included, 3 owner-gated, 22 close-candidates and 10 parked.
  - Holds are schedule constraints only (row 109): #605 is D9a, and #620 items 1 and 5 plus #629 item 3 are D10. All of these execute from M1.
  - #620 item 4 is excluded by its score (2.7), not by the hold.

**Owner decisions.** The recommended option comes first. The lead applies the default without a reply, except where a fired trigger needs the owner's answer.

| Question | Default (recommended) | Alternative |
|---|---|---|
| Close the 22 close-candidates with evidence comments? | Yes, as D0 | Hold them for a second evidence review. |
| Live G cost for #686 (D9b): 2 starts, finishing the #691 ag cells (round 21 question, G grants only) | Authorize. It scores 13.4 under row 102. | Keep #686 open until the owner names the binding and grant. |
| #681 follow-up queue build, 2–6 lane-days, score 0.86 | Park it as B33. The design text stays in 03-design. | Fund the build now. |
| The B16 remediation trigger fired (#571: 1,023 s, and PR runs at 1,253, 1,189 and 966 s) | **Owner answer required.** The recommendation is to re-arm the trigger at two eligible overruns in one 20-run sample, since remediation scores 2.4. The register keeps the original trigger until then. | Fund remediation, 0.5–1 lane-day. |
| #591 authenticated G3 evidence | Keep the round 21 default and park it as B32. | Fund a signed capture now. |
| WE-#31 envsync entries for the second workspace | Offer them to that workspace's lead at the next pact contact (row 107). | Add them in this workspace now. |

**r2 changes** (round 1 required fixes):

| Fix | Change |
|---|---|
| 1 Held issues | #605 is now D9a and #620/#629 are D10, each with requirement rows, scores, analysis and design. M1 gates execution only. Line 7 no longer holds B13/B14. |
| 2 D1 → D4 | Dropped, since `release_flow.py` never calls `find_candidate_run`. The real edges are D1 → D10 (shared files) and D4 → D10 (release tape). The path and PERT were recomputed. |
| 3 Resource path | Leveled ES/EF/TF columns added. D5 starts at hour 0, D8 follows its verdict, D7 runs before D2, and the three-writer cap is derived from RAM. |
| 4 Memory hold | Bands A/B/C, a recovery rule, a wait-estimate rule and a serialized forecast added. |
| 5 Evidence | Registry citations by row ID. #585 is moot (PR #581 closed unmerged). WE-#31 is parked. WE-#24 is E1/E2/E3. #571 is partial. #562 cites all three findings. Node IDs are tied to the `dda02e70` release CI. |
| 6 #676 / #686 | #676 stays open as the umbrella. #686 is owner-gated D9b, scored under row 102. A new G disposition was added. |
| 7 Scoring | All 46 items have a score or a reason. V and R have anchors, and C = min(Ce, Cf). E has a floor. The funding line is now 3.0. |
| 8 D7 scope | Stale skip, the 150K/180K fallbacks, the handoff path and the envsync order added. |
| 9 Reservations | Test files, `docs/requirements.md`, `changelog.d`, D9a/D9b/D10 files and the C fallback budget added. |
| 10 Cost | Starts itemized by unit, the observed Phase C debit, reset times, row 108 rounds and G-7D debit added. |
| 11 Plan score | Parallelism dropped. Kickoff and owner-gate criteria added, with −1 per gap. The score is now 77. |
| 12 NOW.md | A reconciliation table was added to the intake, and five deferred entries were added to the register. |
| 13 B16 | The original trigger was restored, and the decision was moved to the owner. |
| Exclusions | The D6a ask and the parallelism criterion were dropped. The WE-#24 re-measurement is E3. #620 item 4 is excluded by score. |
