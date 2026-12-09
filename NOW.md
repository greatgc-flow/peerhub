# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md.

Updated: 2026-12-10

## State

- Residual plan [09](docs/design/roadmap-2026-12/09-residual-plan.md): F0a, F0b and the hermetic capture are merged (#859 #860 #861). F1/P0 captured 332 cases on `3952fe10`; three native TTY frames (monitor adaptive/rich/scroll) are pending. A1 (817 fields, 4 batches), A2 (196 fields, 3 batches) and B1a/B1b1/B1b2 (325 cases, 12 batches) were read by cx and ingested: A has no defects; B flags 106 case defects for the B2 repair writer. Packet defects are #862. Gate C first tranche re-verified cx on codex 0.175.0 (#864); the ag 1.5.27 and cc cells wait for quota.
- Published [v0.37.0](https://github.com/greatgc-flow/peerhub/releases/tag/v0.37.0) on 2026-12-09 from `f55e10b9`. It routes `peerhub ask` and followup enqueue through direct_ask with a run-worker wake (#847), adds grant guidance with the exact allowed git/rg forms and documents grant residuals (#838), states granted web tools on `--web` turns (#759), folds retained sessions in bounded `--expand` (#779) and denies Windows device names in ag check arguments (#815).
- Published [v0.36.0](https://github.com/greatgc-flow/peerhub/releases/tag/v0.36.0) on 2026-12-09 from `053b83f6`. It ships W2-W4 production integration P1-P6 (#806-#827), scoped quota rollups and foreign-account row filtering (#823, #826, #822), orphan competitor bounds for per-ask deltas (#812), monitor document layouts replacing the line ladder (#799), `diag --plan` pact caps (#796 E1/E3/E5) and ag/cc read-only grant hardening (#787-#789, #831, #832).
- W0 / RT52 reconciled 13 issues, 18 comments, 68 issue atoms, 14 integration items and 52 RT cases. Independent score 99/100. Frozen candidates #782 `fed42755` and #783 `15219c6c` failed CI. #786 `ee2778c1` passed CI with a read-only Python and GitHub scope conflict. #506 `fefda130` passed CI with five additional review findings.
- W1 corrected cc compound-command guidance without widening grants. Strict ag enforcement is unavailable on this executor. The catalog depends on a qualified runtime interface. Native grant checks are NOT RUN.
- W2-W4 P1-P6 shipped in v0.36.0; ask routing via direct_ask plus wake in v0.37.0. Remaining: owner reconciliation of held legacy rows, and RT14 Windows supervision and default detached launch, which are live-only checks.
- W5 adds shared PACE order, overdue-row visibility, Windows key transport, live trace, actor liveness and scoped retained-page reads. Full viewport and page wiring, diagnostic budgets and native host capture remain open.
- Independent reviewed implementation slices scored 98–100/100 with blocking findings corrected. This range applies only to those slices. Full-roadmap score and qualification remain open.
- Design 08 is implemented except #796 E2 (offline latest-version source) and E4 (legacy plan JSON key retirement, breaking), deferred past v0.36.0.

## Next (ordered)

1. Residual plan 09: M/P5 merge of the A ledgers, B2 repair of the B1 defects with IB3 and B3 cross-family review, native frames, then A5-A7, G and PUB per §6 and §8. Gate C needs ag 1.5.27 and the cc cells. Then the [delivery order](docs/design/roadmap-2026-12/04-plan.md#current-delivery-order--8-december-2026) and [RT contracts](docs/design/roadmap-2026-12/06-phase-e.md#residual-implementation-contract--8-december-2026). Finish the W2-W4 remainder above. Open follow-ups: NW live checks (Claude Code Grep/Glob link following, auto-approved plain git diff, cx sandbox WinError 5), #841 #842 #843 field requests, #850 release PyPI-lag retry, #796 E2/E4, #812 mapping verification once per-ask deltas accrue.
2. W6 update and scratch controls passed locally. The target-host cx child-tempfile repro remains NOT RUN. W7 requires the four outstanding 3P cells after actual readmission, scoped live authorization and matching cohorts. The recorded reset is 10 December 09:23 KST.
3. W8 requires W2–W4 and authorized E10 host-pact activation. W9 remains conditional on the named Engram receiver and the G3 consumer/operator trust root. See the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
4. Keep the implementation PRs in draft until the applicable gates pass. Follow the [release workflow](docs/release-workflow.md) after owner approval, merge and green exact-main CI. Production tag, hosted release dry run and PyPI verification are NOT RUN.
