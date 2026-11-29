# Now

Read this first: current state and next steps. Recent flow is the top of CHANGELOG.md and `git log --oneline -10`.
Update it in the same PR when the state or next steps change. Keep it under 30 lines.

Updated: 2026-11-29

## State

- Released: v0.29.0 (2026-11-29): task classes, outcome marks, `--expect-paths`, role files, collaboration routing, the one-command consultation (`batch run --to`), stream health in `diag health --stream`, the HEAVY resume guard, ag per-call context. Open items are classified in `docs/design/remaining-0.29-2026-11-29.md` (blocker: none, evidence, another party, decision). Branches: `main` and `feat/activity-export-v1-20261128` (#506, draft until the Engram WP6 receiver exists).

## Next (ordered)

1. [#525](https://github.com/greatgc-flow/peerhub/issues/525) Sync matched pilot in the downstream project, after its current work and a quota reset (guide: `docs/sync-pilot.md`); `ask --sync` (P2) only if it passes.
2. [#524](https://github.com/greatgc-flow/peerhub/issues/524) cx per-call context: needs a codex event that reports per-call usage; ag ships in 0.29.0.
3. [#504](https://github.com/greatgc-flow/peerhub/issues/504) The agy refusal field still needs a versioned, redacted terminal sample.
4. #515 stage 2 (commands and test results from provider events) waits for a pinned cx `exec --json` sample. #516's denied-command display and an ag command probe wait for a redacted agy transcript sample.
5. [#506](https://github.com/greatgc-flow/peerhub/pull/506) Activity export: fix the five 0.28.3 review defects (reply_to scope, scoped cursor heads, response provenance, explicit `--db`, file-alias lineage) and land only the scope the Engram receiver needs.
6. After two weeks of `--class` data: per-class profile comparison and the pool-cost estimate (peer efficiency, Slice E).
7. Deferred until a trigger: cc telemetry `output_incomplete` (cc dispatched again), #497 item 5 (a monitor `--json` consumer), #488 item 4 (TUI backlog), role-file templates (a second repository uses them), Engram and VerySimpleGuide adopting NOW.md and lane rules (one accurate release).
