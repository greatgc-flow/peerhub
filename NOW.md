# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md.

Updated: 2026-12-08

## State

- Published [v0.34.0](https://github.com/greatgc-flow/peerhub/releases/tag/v0.34.0) targets `d20befcf`. Main `5b80943f` is the audited base. [Draft #791](https://github.com/greatgc-flow/peerhub/pull/791) continues [design #790](https://github.com/greatgc-flow/peerhub/pull/790).
- W0 / RT52 reconciled 13 issues, 18 comments, 68 issue atoms, 14 integration items and 52 RT cases. Independent score 99/100. Frozen candidates #782 `fed42755` and #783 `15219c6c` failed CI. #786 `ee2778c1` passed CI with a read-only Python and GitHub scope conflict. #506 `fefda130` passed CI with five additional review findings.
- W1 corrected cc compound-command guidance without widening grants. Strict ag enforcement is unavailable on this executor. The catalog depends on a qualified runtime interface. Native grant checks are NOT RUN.
- W2 qualification reads scoped lifecycle and restart settlement from durable SQLite records, with bounded inbox pages, waits and explicit ACK. Public CLI, wake integration, the approved launcher and target-host Windows supervision remain open.
- W3 qualification has bounded FIFO batches, idempotent revisions, version-checked cancellation, scoped terminal inspection and an atomic dedicated v1 upgrade. Production bridge transaction/frontier, production import and CLI remain open.
- W4 adds verified prompt/reply/position lookup and durable attempt meters when recorded. Run-ID lookup and held results remain open.
- W5 adds shared PACE order, overdue-row visibility, Windows key transport, actor liveness and scoped retained-page reads. Complete navigation, live trace/page wiring, diag budgets and the native host capture remain open.
- Independent reviewed implementation slices scored 98–100/100 with blocking findings corrected. This range applies only to those slices. Full-roadmap score and qualification remain open.
- Branch `feat/residual-followthrough-20261208` continues #791 at `4b7cf67e`. Linux exit confirmation now rechecks observed process-group absence for up to 100 ms after reap. A controlled local stress probe confirmed 100/100 terminations after the change. Qualification still records uncertain termination when absence is unproved.
- W5's pool cap and viewport fitting now preserve complete families and report hidden pool rows and families. Full viewport navigation, live trace/page wiring and diagnostic budgets remain open. Full Linux and exact follow-through Windows evidence is tracked in the follow-through PR.

## Next (ordered)

1. Start with the [delivery order](docs/design/roadmap-2026-12/04-plan.md#current-delivery-order--8-december-2026) and [RT contracts](docs/design/roadmap-2026-12/06-phase-e.md#residual-implementation-contract--8-december-2026). Finish W1–W4 and [design 08](docs/design/roadmap-2026-12/08-monitor-tui.md) using the corrected candidate seams.
2. W6 update and scratch controls passed locally. The target-host cx child-tempfile repro remains NOT RUN. W7 requires the four outstanding 3P cells after actual readmission, scoped live authorization and matching cohorts. The recorded reset is 10 December 09:23 KST.
3. W8 requires W2–W4 and authorized E10 host-pact activation. W9 remains conditional on the named Engram receiver and the G3 consumer/operator trust root. See the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
4. Keep the implementation PRs in draft until the applicable gates pass. Follow the [release workflow](docs/release-workflow.md) after owner approval, merge and green exact-main CI. Production tag, hosted release dry run and PyPI verification are NOT RUN.
