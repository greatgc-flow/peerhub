# Now

Read this first: current state and next steps. Recent flow is the top of CHANGELOG.md and `git log --oneline -10`.
Update it only at release or session close. Keep it under 30 lines.

Updated: 2026-12-07

## State

- Latest release is [v0.30.7](https://github.com/greatgc-flow/peerhub/releases/tag/v0.30.7). See the [changelog](CHANGELOG.md) for release history.
- Roadmap 2026-12 Phase C ([execution plan](docs/design/roadmap-2026-12/05-execution-plan.md)): the critical chain B13 → B14 → B20a/b → I00 is merged (#702, #706, #708, #709), with B00/B31, B01b, B02, B03a, B06a, B07, B08, B09, B18, B27 and B30. Follow-ups: #703, #707, #710.
- `feat/activity-export-v1-20261128` (#506) stays in draft until the Engram WP6 receiver exists.

## Next (ordered)

1. Before the next release: live model/effort measurement (`refresh-model-profiles`), only after the owner confirms CLI updates. Qualify the B03a scratch fixture on a real cx grant (`PEERHUB_TEST_SCRATCH`).
1. [#623](https://github.com/greatgc-flow/peerhub/issues/623) MECE docs and sources, no hardcoding: docs audit done (six docs-only slices); code audit pending. Follow-ups: #620 release items; ag instruction measurement after quota recovery (#605).
2. Rehearse Spike B in the probe repository before the first production fast-path cut. Measure against the [release-path targets](docs/design/release-path-0.30.5.md). Resume #551 stage 2, the low/medium/high effort grid (owner ledger rows 23 and 27), and the `ag.opus` PONG check when quota is available.
3. [#557](https://github.com/greatgc-flow/peerhub/issues/557) Monitor view restructure (0.31.0): `docs/design/monitor-view-structure-0.30.md` (draft; review first), the deferred view items and the monitor items of #553/#544. Then [#552](https://github.com/greatgc-flow/peerhub/issues/552) busy-lane follow-ups (0.31.x; changelog fragments first).
4. [#524](https://github.com/greatgc-flow/peerhub/issues/524) cx per-call context: needs a codex event that reports per-call usage; ag ships in 0.29.0.
5. [#504](https://github.com/greatgc-flow/peerhub/issues/504): 0.30.5 recognizes direct `result.error` as terminal quota evidence. Validate the observed `error_message` step before considering any extension to the classifier.
6. #515 stage 2 (commands and test results from provider events) waits for a pinned cx `exec --json` sample. #516's denied-command display and an ag command probe wait for a redacted agy transcript sample.
7. [#506](https://github.com/greatgc-flow/peerhub/pull/506) Activity export: fix the five 0.28.3 review defects (reply_to scope, scoped cursor heads, response provenance, explicit `--db`, file-alias lineage) and land only the scope the Engram receiver needs.
8. After two weeks of `--class` data: per-class profile comparison and the pool-cost estimate (peer efficiency, Slice E).
9. Deferred until a trigger: cc telemetry `output_incomplete` (cc dispatched again), #497 item 5 (a monitor `--json` consumer), #488 item 4 (TUI backlog), role-file templates (a second repository uses them), Engram and VerySimpleGuide adopting NOW.md and lane rules (one accurate release).
