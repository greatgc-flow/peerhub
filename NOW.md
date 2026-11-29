# Now

Read this first: current state and next steps. Recent flow is the top of CHANGELOG.md and `git log --oneline -10`.
Update it in the same PR when the state or next steps change. Keep it under 30 lines.

Updated: 2026-11-29

## State

- Released: v0.28.3 (2026-11-29): #507 plan-omitted windows stay n/a, #504 items 2-4, quota-first rich monitor, backup ask-owner fix. Branches: `main` only. Parked: #506 activity export (draft) until the Engram WP6 receiver exists.

## Next (ordered)

1. [#504](https://github.com/greatgc-flow/peerhub/issues/504) The agy refusal field still needs a versioned, redacted terminal sample. Two alias-peer cases from the 0.28.3 review remain: a stricter shared cap reported by an alias, and an alias report erasing a measured gate.
2. [#506](https://github.com/greatgc-flow/peerhub/pull/506) Activity export: fix the five 0.28.3 review defects (reply_to scope, scoped cursor heads, response provenance, explicit `--db`, file-alias lineage) and land only the scope the Engram receiver needs.
3. cc telemetry: 90 of 132 recent cc rows are UNKNOWN (`output_incomplete`); look at it only if cc is dispatched again.
4. #497 item 5 (monitor `--json` size and PARTIAL exit) is deferred until a concrete consumer appears.
5. Engram and VerySimpleGuide adopt NOW.md and AGENTS.md lane rules once this file has stayed accurate for one release.
6. #488 item 4 (watch keyboard controls) is deferred: the interactive TUI stays in the STATUS backlog.
