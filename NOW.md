# Now

Read this first: current state and next steps. Recent flow is the top of CHANGELOG.md and `git log --oneline -10`.
Update it only at release or session close. Keep it under 30 lines.

Updated: 2026-12-07

## State

- Latest release is [v0.32.1](https://github.com/greatgc-flow/peerhub/releases/tag/v0.32.1) (2026-12-07, PR #739; ships the ag instruction evidence missing from v0.32.0). See the [changelog](CHANGELOG.md) for release history.
- Roadmap 2026-12 Phase D ([execution plan](docs/design/roadmap-2026-12/05-execution-plan.md)) is complete: D1 (#727), D2 (#732), D3 (#729), D4 (#728), D5→D8 (#730, #705 closed), D7 (workspace-env #46), D9a (#733), D10 (#734), D11 (#731), and #726 (#736); ledger rows 110–115 recorded.
- `feat/activity-export-v1-20261128` (#506) stays in draft until the Engram WP6 receiver exists.

## Next (ordered)

1. [#676](https://github.com/greatgc-flow/peerhub/issues/676) remaining tool-parity cells: [#686](https://github.com/greatgc-flow/peerhub/issues/686) 3P cells (waiting for `3P-7D`, reset 10 Dec 09:23 KST) and an agy allow rule so writable `ag` asks can run read/test commands.
2. Owner-gated items: [#571](https://github.com/greatgc-flow/peerhub/issues/571) (B16 CI wall-clock remediation) and [#681](https://github.com/greatgc-flow/peerhub/issues/681) (B33 follow-up queue).
3. Deferred work and triggers: see the [parked register](docs/design/roadmap-2026-12/appendix-conditional.md) and [status register](docs/STATUS.md) (including [#506](https://github.com/greatgc-flow/peerhub/pull/506) activity export, profile/PONG checks under B12, and sample-gated items).
