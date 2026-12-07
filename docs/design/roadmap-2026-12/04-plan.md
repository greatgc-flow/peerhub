# Delivery decisions · 6 December 2026

The owner funded 18 packages for 17.25–31 engineering lane-days. The [execution plan](05-execution-plan.md) is the operating document for lane briefs, ownership, batch gates, review, verification, quota and handoff. Deferred work has one trigger per entry in the [parked register](appendix-conditional.md).

## Critical path

Use the [forward/backward pass and resource-constrained schedule](05-execution-plan.md#schedule-and-resource-proof) for predecessors, float, merge order and completion forecast. B13 and B14 remain held until 8 December.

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

The Phase D revision, 7 December 2026, at `93cc9113` (v0.31.0). It covers the [intake](01-requirements.md#phase-d-intake--7-december-2026), [scores](02-analysis.md#phase-d-scoring), [packages](03-design.md#phase-d-packages) and [schedule](05-execution-plan.md#phase-d-execution-plan).

- **Funding.** D0–D7 are funded for 16.25 likely service hours (2.0 lane-days; PERT 2.27). The critical path is D1 → D4, 5.5 h. The likely finish is 10:30 KST on 8 December.
- **Exclusions.** Rules E1–E6 apply.
  - 27 items are close-candidates: 19 in PeerHub and 8 in workspace-env.
  - 11 are parked, each with one trigger in the [parked register](appendix-conditional.md).
  - #681's build scores 0.86, below the 2.0 funding line. Only the D6a design is funded.
- **Holds.** The owner's 8 December holds stand. #620 and #629 close only after M1. #605 moves only through D9.

**Open owner decisions.** The recommended option is listed first. Without a reply, the lead takes the default.

| Question | Default (recommended) | Alternative |
|---|---|---|
| Close the 27 close-candidates with evidence comments? | Yes. D0 now, D0b after M1 and D3. | Keep them open until a second review of the evidence. |
| Spend live G quota on #686 and #605 (D9)? This answers the round 21 question for the G grants only. | Authorize D9 from M1. At most 5 G starts per rolling 5 h, and the 3P cells stay unattempted. | Keep both parked until the owner names the binding and grant. |
| #681 follow-up queue | D6a design only; park the build as B33. | Fund the build now, 2–6 lane-days. |
| B16 remediation: one 1,023 s overrun in 18 eligible runs met its trigger once | Do not fund. Re-arm the trigger as two eligible overruns in one 20-run sample. | Fund remediation, 0.5–1 lane-day. |
| #591 authenticated G3 evidence | Keep the round 21 default and park it as B32. | Fund signed capture now. |
