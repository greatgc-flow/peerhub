# Now

Read this first: current state and next steps. Recent flow is the top of CHANGELOG.md and `git log --oneline -10`.
Update it in the same PR when the state or next steps change. Keep it under 30 lines.

Updated: 2026-11-30

## State

- Released: v0.29.2 (both parts). Part two: the pool bar is the highest-priority monitor column (`POOL_WIDTH_PRIORITY`, static facts drop first); every not-usable ask has one read-time cause and refusals are not failures (`REF`, causes in the usable line); a provider quota refusal gates its pool (`quota_blocked`); no prompt is stored behind an uncertain turn; MECE count in `docs/design/failures-and-priority-0.29.2.md` section 5.9. Part one: current guide, finer bars, one-decimal LEFT, the usable line, a denser expand view. v0.29.1: usable replies without marks. v0.29.0: task classes, outcome marks, the one-command consultation, stream health, the HEAVY resume guard. Open items are classified in `docs/design/remaining-0.29-2026-11-29.md`. Branches: `main` and `feat/activity-export-v1-20261128` (#506, draft until the Engram WP6 receiver exists).

## Next (ordered)

1. [#530](https://github.com/greatgc-flow/peerhub/issues/530) Operator path to close an uncertain `STARTED` turn without a replay (the last cause of stuck streams).
2. Monitor view restructure (0.30.0): view model, column specs on one layout engine, one formatter and theme registry, fact and property tests instead of hand-pinned strings (`docs/design/monitor-view-structure-0.30.md`, draft; review first). Then the deferred view items: one QUOTA table in expand, a compact `in` cell, failed-state links.
3. [#524](https://github.com/greatgc-flow/peerhub/issues/524) cx per-call context: needs a codex event that reports per-call usage; ag ships in 0.29.0.
4. [#504](https://github.com/greatgc-flow/peerhub/issues/504) The agy refusal field still needs a versioned, redacted terminal sample.
5. #515 stage 2 (commands and test results from provider events) waits for a pinned cx `exec --json` sample. #516's denied-command display and an ag command probe wait for a redacted agy transcript sample.
6. [#506](https://github.com/greatgc-flow/peerhub/pull/506) Activity export: fix the five 0.28.3 review defects (reply_to scope, scoped cursor heads, response provenance, explicit `--db`, file-alias lineage) and land only the scope the Engram receiver needs.
7. After two weeks of `--class` data: per-class profile comparison and the pool-cost estimate (peer efficiency, Slice E).
8. Deferred until a trigger: cc telemetry `output_incomplete` (cc dispatched again), #497 item 5 (a monitor `--json` consumer), #488 item 4 (TUI backlog), role-file templates (a second repository uses them), Engram and VerySimpleGuide adopting NOW.md and lane rules (one accurate release).
