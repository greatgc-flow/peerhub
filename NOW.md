# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md.

Updated: 2026-12-09

## State

- Published [v0.35.0](https://github.com/greatgc-flow/peerhub/releases/tag/v0.35.0) on 2026-12-09 from `e66f8708`. It ships the residual W2-W5 work (#793), `peerhub run` (#783), `peerhub result` run-ID lookup and held results (#782), the cc per-ask Bash grant through a `--settings` file (#786) and design 08 packages C-F (#795, #797, #800, #801).
- W0 / RT52 reconciled 13 issues, 18 comments, 68 issue atoms, 14 integration items and 52 RT cases. Independent score 99/100. Frozen candidates #782 `fed42755` and #783 `15219c6c` failed CI. #786 `ee2778c1` passed CI with a read-only Python and GitHub scope conflict. #506 `fefda130` passed CI with five additional review findings.
- W1 corrected cc compound-command guidance without widening grants. Strict ag enforcement is unavailable on this executor. The catalog depends on a qualified runtime interface. Native grant checks are NOT RUN.
- Unreleased since v0.35.0: W2-W4 production integration P1-P6 is merged (#806-#827): bridge queue claim, verified frontier, invocation reservation, run launcher, `peerhub followup`, foreground run work drain, hold-reason explain entries and scoped quota rollups (#823). Remaining: route `peerhub ask` through direct_ask plus wake, owner reconciliation of held legacy rows, and RT14 Windows supervision and default detached launch, which are live-only checks.
- W5 adds shared PACE order, overdue-row visibility, Windows key transport, live trace, actor liveness and scoped retained-page reads. Full viewport and page wiring, diagnostic budgets and native host capture remain open.
- Independent reviewed implementation slices scored 98–100/100 with blocking findings corrected. This range applies only to those slices. Full-roadmap score and qualification remain open.
- Design 08 is implemented except the follow-ups: #799 steps 3 and 5, and `diag --plan` budget inputs and legacy JSON retirement (#796).

## Next (ordered)

1. Start with the [delivery order](docs/design/roadmap-2026-12/04-plan.md#current-delivery-order--8-december-2026) and [RT contracts](docs/design/roadmap-2026-12/06-phase-e.md#residual-implementation-contract--8-december-2026). Finish the W2-W4 remainder above. Open follow-ups: #826 (plan and monitor foreign rows), #822 (ACCOUNTS scope and monitor rollup), #799, #796, #812, #787-#789.
2. W6 update and scratch controls passed locally. The target-host cx child-tempfile repro remains NOT RUN. W7 requires the four outstanding 3P cells after actual readmission, scoped live authorization and matching cohorts. The recorded reset is 10 December 09:23 KST.
3. W8 requires W2–W4 and authorized E10 host-pact activation. W9 remains conditional on the named Engram receiver and the G3 consumer/operator trust root. See the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
4. Keep the implementation PRs in draft until the applicable gates pass. Follow the [release workflow](docs/release-workflow.md) after owner approval, merge and green exact-main CI. Production tag, hosted release dry run and PyPI verification are NOT RUN.
