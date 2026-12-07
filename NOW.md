# Now

Read this first: current state and next steps. Recent flow is the top of CHANGELOG.md and `git log --oneline -10`.
Update it only at release or session close. Keep it under 30 lines.

Updated: 2026-12-07

## State

- Latest release is [v0.33.0](https://github.com/greatgc-flow/peerhub/releases/tag/v0.33.0) (2026-12-07, PR #742): read-only `--web` grant for cx, cc and ag, and a narrow command grant for writable ag asks. See the [changelog](CHANGELOG.md) for release history.
- Roadmap 2026-12 Phase D ([execution plan](docs/design/roadmap-2026-12/05-execution-plan.md)) is complete: D1 (#727), D2 (#732), D3 (#729), D4 (#728), D5→D8 (#730, #705 closed), D7 (workspace-env #46), D9a (#733), D10 (#734), D11 (#731), and #726 (#736); ledger rows 110–115 recorded.
- `feat/activity-export-v1-20261128` (#506) stays in draft until the Engram WP6 receiver exists.

## Next (ordered)

1. Roadmap Phase E ([design](docs/design/roadmap-2026-12/06-phase-e.md), owner decisions in workspace ledger rows 119-122): start E5 (#629), E1 qualification and E8; then E2 (#681) and E3; E4 (#686, then close #676) after `3P-7D` resets on 10 Dec 09:23 KST.
2. Verify-and-close: E6 (#620) and E7 (#571) check safeguards already on main.
3. Deferred work and triggers: see the [parked register](docs/design/roadmap-2026-12/appendix-conditional.md) and [status register](docs/STATUS.md) (including [#506](https://github.com/greatgc-flow/peerhub/pull/506) activity export, profile/PONG checks under B12, and sample-gated items).
