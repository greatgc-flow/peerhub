# Now

Read this first: current state and next steps. Recent flow is the top of CHANGELOG.md and `git log --oneline -10`.
Update it in the same PR when the state or next steps change. Keep it under 30 lines.

Updated: 2026-11-30

## State

- Released: v0.29.1. **0.29.2 is merged on main (PR #529) but NOT released**: its second part is in progress on `feat/priority-and-failures-0.29.2` (`docs/design/failures-and-priority-0.29.2.md`: bar-first monitor priority, failure root causes and fixes); release both together. 0.29.2 first part: current guide with a parse test, downstream lessons, finer bars, one-decimal LEFT, the usable line, a denser expand view, stable link ids. v0.29.1: `profile stats` counts usable replies without marks (OK%, POOL/OK), the receipt asks to mark only unusable replies, and `batch run --to` defaults to class review. v0.29.0: task classes, outcome marks, `--expect-paths`, role files, collaboration routing, the one-command consultation (`batch run --to`), stream health in `diag health --stream`, the HEAVY resume guard, ag per-call context. The sync pilot (#525, 2026-11-30) found no gain over a readiness gate, so `ask --sync` is not built. Open items are classified in `docs/design/remaining-0.29-2026-11-29.md` (blocker: none, evidence, another party, decision). Branches: `main` and `feat/activity-export-v1-20261128` (#506, draft until the Engram WP6 receiver exists).

## Next (ordered)

1. Monitor view restructure (0.30.0): view model, column specs on one layout engine, one formatter and theme registry, fact and property tests instead of hand-pinned strings (`docs/design/monitor-view-structure-0.30.md`, draft; review first). Then the deferred view items: one QUOTA table in expand, a compact `in` cell, failed-state links.
2. [#524](https://github.com/greatgc-flow/peerhub/issues/524) cx per-call context: needs a codex event that reports per-call usage; ag ships in 0.29.0.
3. [#504](https://github.com/greatgc-flow/peerhub/issues/504) The agy refusal field still needs a versioned, redacted terminal sample.
4. #515 stage 2 (commands and test results from provider events) waits for a pinned cx `exec --json` sample. #516's denied-command display and an ag command probe wait for a redacted agy transcript sample.
5. [#506](https://github.com/greatgc-flow/peerhub/pull/506) Activity export: fix the five 0.28.3 review defects (reply_to scope, scoped cursor heads, response provenance, explicit `--db`, file-alias lineage) and land only the scope the Engram receiver needs.
6. After two weeks of `--class` data: per-class profile comparison and the pool-cost estimate (peer efficiency, Slice E).
7. Deferred until a trigger: cc telemetry `output_incomplete` (cc dispatched again), #497 item 5 (a monitor `--json` consumer), #488 item 4 (TUI backlog), role-file templates (a second repository uses them), Engram and VerySimpleGuide adopting NOW.md and lane rules (one accurate release).
