# Now

Read this first: current state and next steps. Recent flow is the top of CHANGELOG.md and `git log --oneline -10`.
Update it in the same PR when the state or next steps change. Keep it under 30 lines.

Updated: 2026-11-29

## State

- Released: v0.28.4 (2026-11-29): #515 writable asks report workspace changes, #512 read-only ag in plan mode, #514 peer env markers, #513 image lesson, #504 inconclusive probes and alias pools. Branches: `main` and `feat/activity-export-v1-20261128` (#506, draft until the Engram WP6 receiver exists).

## Next (ordered)

1. [#504](https://github.com/greatgc-flow/peerhub/issues/504) The agy refusal field still needs a versioned, redacted terminal sample.
2. #515 stage 2 (commands and test results from provider events) waits for a pinned cx `exec --json` sample.
3. [#506](https://github.com/greatgc-flow/peerhub/pull/506) Activity export: fix the five 0.28.3 review defects (reply_to scope, scoped cursor heads, response provenance, explicit `--db`, file-alias lineage) and land only the scope the Engram receiver needs.
4. cc telemetry: 90 of 132 recent cc rows are UNKNOWN (`output_incomplete`); look at it only if cc is dispatched again.
5. #497 item 5 (monitor `--json` size and PARTIAL exit) is deferred until a concrete consumer appears.
6. Engram and VerySimpleGuide adopt NOW.md and AGENTS.md lane rules once this file has stayed accurate for one release.
7. #488 item 4 (watch keyboard controls) is deferred: the interactive TUI stays in the STATUS backlog.
