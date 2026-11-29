# Now

Read this first: current state and next steps. Recent flow is the top of CHANGELOG.md and `git log --oneline -10`.
Update it in the same PR when the state or next steps change. Keep it under 30 lines.

Updated: 2026-11-29

## State

- Released: v0.28.5 (2026-11-29): #520 `diag permissions --json` fixes and the post-upgrade self-check in `update --plan`; v0.28.4 the same day (#512-#518). Branches: `main` and `feat/activity-export-v1-20261128` (#506, draft until the Engram WP6 receiver exists).

- In progress: branch `feat/peer-efficiency-0.29` (0.29.0, not yet released): design records `docs/design/peer-efficiency-2026-11-29.md` and `sync-before-work-2026-11-29.md`; built and tested: `ask --class`, batch row `class`, `profile stats --class`, receipt `mark:` line and `outcome_command`, `ask --expect-paths` (`scope_breach`), retry of an ask with the same options replays (add_dirs fix), role files `docs/roles/`, lane rules common section, collaboration routing/sync/handoff, ag.effort card, lessons regenerated.

## Next (ordered)

0. Finish 0.29.0 on that branch: requirements rows (R-ask-class, R-stats-class, R-outcome-hint, R-expect-paths, R-ask-option-replay, R-role-files, R-efficiency-table, R-sync-template-doc, R-ag-effort-card), CHANGELOG, `docs/commands.md`, `docs/batch.md`, `docs/config-hierarchy.md`, CLI inventory and effect proofs, issues for the deferred stream health, `batch --to`, per-call context (cx exec JSON has turn totals only) and sync P2/pilot; full suite and pyright; one inline-diff review each from cx and ag (quota is low; ROI first); release.
1. [#504](https://github.com/greatgc-flow/peerhub/issues/504) The agy refusal field still needs a versioned, redacted terminal sample.
2. #515 stage 2 (commands and test results from provider events) waits for a pinned cx `exec --json` sample. #516's denied-command display and an ag command probe wait for a redacted agy transcript sample.
3. [#506](https://github.com/greatgc-flow/peerhub/pull/506) Activity export: fix the five 0.28.3 review defects (reply_to scope, scoped cursor heads, response provenance, explicit `--db`, file-alias lineage) and land only the scope the Engram receiver needs.
4. cc telemetry: 90 of 132 recent cc rows are UNKNOWN (`output_incomplete`); look at it only if cc is dispatched again.
5. #497 item 5 (monitor `--json` size and PARTIAL exit) is deferred until a concrete consumer appears.
6. Engram and VerySimpleGuide adopt NOW.md and AGENTS.md lane rules once this file has stayed accurate for one release.
7. #488 item 4 (watch keyboard controls) is deferred: the interactive TUI stays in the STATUS backlog.
