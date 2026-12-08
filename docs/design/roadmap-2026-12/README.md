# PeerHub roadmap — current residual design

## Start here — 8 December 2026

This branch reviews all remaining PeerHub work at main `5b80943f66844eff85669a9a6c61ae82ceccd303`: **13 open issues, 18 comments, four open PRs**, active design obligations and deferred triggers. Latest published release is **v0.34.0**; later main code and candidate-only features are identified separately. This is a documentation/design delivery, not implementation or issue closure.

| Need | Canonical entry |
|---|---|
| Complete scope and exceptions | [Current intake: 68 issue atoms + 14 integration/candidate items](01-requirements.md#current-residual-intake--8-december-2026) |
| Source versus docs / PRs / release | [Current gap analysis, evidence and scoring](02-analysis.md#current-source-and-document-gaps--8-december-2026) |
| Build-ready contracts and test cases | [Current package status](06-phase-e.md#current-package-status--8-december-2026), [transaction/grant contracts and RT01–RT52](06-phase-e.md#residual-implementation-contract--8-december-2026) |
| Monitor detail | [Design 08: existing 50-case TDD plan](08-monitor-tui.md) |
| Order, owners and gates | [Current delivery plan](04-plan.md#current-delivery-order--8-december-2026) |
| Conditional work | [Reconciled parked register](appendix-conditional.md) and [library/deferred status](../../STATUS.md) |
| Resume work | [NOW](../../../NOW.md) |

Read these current sections first and follow older sections only when a cited contract requires them. Do not load the entire historic 516-row catalog for an ordinary slice. Product requirements remain in `docs/requirements.md`; proposed intake/test IDs become regression pins only in their implementation change. This avoids a second product registry.

The critical gaps are an enforceable runtime grant boundary, actual worker/queue/bridge integration, scoped result lookup, monitor navigation/liveness, and clearly gated empirical evidence. Five later #506 findings and #786's read-only Python conflict are explicit landing gates. The [score](02-analysis.md#residual-design-scoring) measures completeness of this design; it does not certify the current product as 90% complete.

## Historical baseline and Phase B–D record

The following overview preserves the 6–7 December source identities, counts and decisions. Its old active counts, status labels and schedules are not current.

PeerHub aims to let equally capable peers collaborate efficiently and return work the lead can verify. The [outcome measures](02-analysis.md#north-star-baseline) track both delivery cost and whether the work arrived intact. Resolve line anchors with `git show a2641ecd:PATH`. The design branch is at `269ef612`. The two trees differ in 104 files, including docs/adapters/cc.md, AGENTS.md and peerhub/cli/app.py (git diff --shortstat). Earlier measurements name their own revision.

This set pairs the phase A baseline at `a2641ecd` with the phase B design for the 26-ticket snapshot and the owner's 6 December peer tool parity requirement. This revision includes the 0.30.7 release preparation (#683), documentation consolidation (#682), bounded cx reply capture (#675) and onboarding (#674). The issue export predates those merges. Measurements from the older store snapshot retain their dates and cutoffs. Planned contracts and proposed test names describe future work.

One characterization package consumes four in-flight captures. Their inline characterizations were captured against `42e14649` on `lane/b23` (2ce38fc3), `lane/b24` (2b562e50), `lane/b25` (68d81e67) and `lane/b29` (fef6153b). The package owner reruns each module on `a2641ecd` before feature integration, including the B29 pin of the missing durable hold (`test_missing_job_leaves_no_durable_hold`, which B07 flips; hosted CI rejects xfail). #682 and #683 postdate the captures.

**Phase D revision · 7 December 2026 (r13).** At v0.31.0 (`93cc9113`), each document has a Phase D section, revised after PR #721 (#686 / D9b), PR #724 (#722 `cc` cells), rounds 8–12 reviews and the r11 owner-directed scope cut. They cover the [intake of 47 open items](01-requirements.md#phase-d-intake--7-december-2026), [scoring](02-analysis.md#phase-d-scoring), [packages](03-design.md#phase-d-packages), the [schedule and cost](05-execution-plan.md#phase-d-execution-plan) and [round 23 decisions](04-plan.md#decision-log--round-23).

**Phase D status (2026-12-07): complete.** All funded Phase D packages merged on 2026-12-07 and shipped in v0.32.0 (PR #735): D1 (#727), D2 (#732), D3 (#729), D4 (#728), D5→D8 (#730, #705 closed), D7 (workspace-env #46), D9a (#733), D10 (#734), D11 (#731), and #726 (#736); ledger rows 110–115 recorded.

## Reading order

1. [Requirements](01-requirements.md) assigns each existing contract ID to one capability and pairs it with a concrete test or an explicit evidence gap.
2. [Analysis](02-analysis.md) follows a request through the package, runs the shared-store acceptance baseline, measures library reachability, and identifies where the documentation and implementation diverge.
   The [package funding table](02-analysis.md#package-funding-decisions) gives the expected outcome, effort and activation decision for each package.
3. [Design](03-design.md) records current state transitions, then gives each planned requirement a lane, a decision and named acceptance tests.
4. [Plan](04-plan.md) orders those lanes, reserves shared files and identifies the decisions that need owner input.
5. [Active lane contracts](05-contracts.md) contain the installed-binding observations, current control results, operator recovery protocol, capture fixtures and receipt bytes. The [conditional register](appendix-conditional.md) lists the evidence needed to open deferred work; the active lanes do not implement speculative schemas.
6. [Phase E design](06-phase-e.md) covers lead dispatch, queued follow-ups, local verification and release close-out.
7. [Monitor TUI and AI diag view](08-monitor-tui.md) defines one PACE pool order, scrolling and folding for every row, session liveness, the Windows key path and the `diag --plan` token budgets after 0.34.0.

## Relationship to canonical sources

| Source | Authority and use |
|---|---|
| [Requirements registry](../../requirements.md) | Maintains regression pins for durable product behavior. Numbered owner IDs and topic-slug IDs retain their identity here. The catalog summarizes each row and points back to its complete conditions. |
| [Documentation index](../../index.md) | Navigates user procedures, configuration, frozen contracts, catalogs and verification evidence. The [M1](../../m1_spec/06_GUIDES/TEST_SET/requirements.json), [M2](../../m2/requirements.m2.json) and [M3](../../m3/requirements.m3.json) requirement IDs are preserved individually, including library-only functionality. |
| [NOW](../../../NOW.md) and [changelog](../../../CHANGELOG.md) | NOW is the operating handoff. The changelog identifies releases. Fragments and checked-in code establish what subsequently reached main. |
| [Status register](../../STATUS.md) and local issue snapshot | Supply evidence of limitations and deferred use. An external harness request, draft or held measurement has no bearing on a locally implemented guarantee unless it changes the observed contract. |

## Status and evidence

| Status | Meaning at `a2641ecd` |
|---|---|
| implemented | The current implementation and a collected regression support the stated scope. For library APIs the scope ends at the API. |
| partial | An identified case falls outside the current implementation or evidence. The source column names the exception. A listed test covers the implemented subset or exposes the boundary. |
| missing | The named, sourced behavior has no implementation on the relevant surface and no positive regression pin. |
| planned | The tranche funds the named phase B work. An in-flight or held label gives its scheduling constraint. |
| in flight | A lane branch already contains characterization work for this package. Its owner verifies the capture on the integration base. |
| parked | Funding is zero until the package’s stated trigger is met and the owner allocates a window. |
| conditional | Only the specified evidence and approval can activate this design. The base package can ship independently. |

`ASIS-` identifies additional requirements observed in code, tests or an open request. Original IDs sometimes describe different layers of the same operation (e.g. Core CAS and Bridge acknowledgement). Counts refer to distinct source contracts. Full paths and test function names are relative to the repository root. A resolving pin is evidence of regression coverage, not a test execution result. Collection, measurements and limitations are recorded in the [analysis](02-analysis.md).
