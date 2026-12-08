# Now

Read this first for current state and next steps; release history is in CHANGELOG.md.
Update at release or session close. Keep this file under 30 lines.

Updated: 2026-12-08

## State

- Latest published release: [v0.34.0](https://github.com/greatgc-flow/peerhub/releases/tag/v0.34.0), target `d20befcf`; audited main is `5b80943f` with later unreleased changes.
- [Residual design](docs/design/roadmap-2026-12/README.md): 13 open issues, 18 comments, four open PRs; 68 issue atoms plus 14 integration/candidate requirements. Branch `docs/residual-pre-tdd-20261208` changes documentation only.
- E5/E6/E7/E8/E9/E15/E16 code/verification is complete as scoped; E10/E17 code exists with operational activation gates. E1/E2 are helper foundations, E3 is a draft and E11 remains design-only.
- PRs #782/#783 have failing inspected candidate CI; #786 is green but has a readonly-Python scope conflict; #506 remains draft with five review findings and a named-receiver gate.

## Next (ordered)

1. Use the [current delivery order](docs/design/roadmap-2026-12/04-plan.md#current-delivery-order--8-december-2026) and [contracts / RT01–RT52](docs/design/roadmap-2026-12/06-phase-e.md#residual-implementation-contract--8-december-2026); refresh remote heads before implementation.
2. Correct cc mode grants and prove ag enforcement; finish E1 production boundary, then reachable E2 queue/revision and E3 result lookup. Monitor follows [design 08](docs/design/roadmap-2026-12/08-monitor-tui.md).
3. Run native/live/benchmark evidence only under its documented activation gates. Four 3P cells remain after actual readmission; recorded reset is 10 Dec 09:23 KST. #676 also depends on newer grant/Windows regressions.
4. Read [analysis and scoring](docs/design/roadmap-2026-12/02-analysis.md#residual-design-scoring) for evidence limits and the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md) for parked work.
