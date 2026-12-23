# Design Documents Index

[Development status](../STATUS.md) tracks the current queue and the triggers for reopening deferred work.

## Current decisions and contracts

- **Active** — [December residual design](roadmap-2026-12/README.md) is the current entry for all open issues/PRs, source/document differences, contracts, red-first tests and independent scoring at main `5b80943f`. Earlier phase snapshots remain dated evidence. [Monitor TUI design 08](roadmap-2026-12/08-monitor-tui.md) owns the detailed current monitor work.

- **Active** — [Structural checks in place of sentence pins](structural-text-checks-2026-12-23.md) lets lesson and guide text be reworded without test edits while commands, links, `explain` targets and safety wording stay checked (#1286).
- **Active** — [Queued follow-ups delivered by the running ask](followup-delivery-2026-12-22.md) records the opt-in `ask --deliver-followups` path, its rules and what is still unproven (#681).
- **Draft** — [An ask runs only its own prompt](prelaunch-failure-record-2026-12-23.md) closes a never-started prompt left on a stream in place of running it for the next ask (#1308).
- **Active** — [Read-only baseline on a busy host](baseline-time-limit-2026-12-22.md) names the cause of a refused baseline, speeds up the walk and gives busy hosts more time (#1298).
- **Active** — [One exclusive writable folder for an ask](exclusive-writable-root-2026-12-22.md) limits a cx ask to one folder and reports whether a peer enforces it (#1301).
- **Active** — [Quota views state one truth](quota-views-one-truth-2026-12-23.md) lists what is left of the quota-view defects, shows the usable share in the plan, lets the plan row decide the summary action, corrects the `diag quota` cap rule and declines a wait command (#1278, #1279 item 1).
- **Active** — [Retry time for blocked pools](retry-time-for-blocked-pools-2026-12-22.md) gives `diag --plan` the earliest time PICK would choose a profile when nothing is pickable (#1283).
- **Active** — [Monitor pace health and caller ownership](monitor-pace-health-2026-11-23.md) records the quota column grammar and ownership rules used by the [monitor guide](../monitor.md) and `peerhub explain caller-ownership`.
- **Active** — [Inbound A2A server](a2a-inbound-server.md) records the deferred proposal and the conditions for implementation referenced by the [remote ask guide](../remote-ask.md).
- **Active** — [Cache-aware resume estimate and lead nudge](cache-aware-resume-2026-12-22.md) replaces the fixed input-token `resume_costly` warning with a price estimate; the lead line is a second pull request.
- **Deferred** — Per-peer prompt-cache TTL has [start triggers](../STATUS.md#deferred-backlog-start-triggers) and an [archived measurement plan](../history/design/backlog-cache-ttl-2026-11-20.md).
- **Active** — [0.29.0 remaining work](remaining-0.29-2026-11-29.md) classifies every open item by its blocker (none, evidence, another party, decision) and details what 0.29.0 builds: the one-command consultation, the stream health verdict, the HEAVY guard and ag per-call context.
- **Active** — [Peer efficiency](peer-efficiency-2026-11-29.md) audits token and quota use across peers and orders the improvement slices (guidance, measurement, guards, sync); slices A-C ship in 0.29.0.
- **Active** — [Failures and monitor priority (0.29.2, second part)](failures-and-priority-0.29.2.md) classifies every non-usable ask by root cause (quota at runtime, denied tool, never delivered, prespawn, lost caller or process, provider error) and plans the fixes and the bar-first column priority; ships with 0.29.2.
- **Active** — [Plan reads and quota history](plan-quota-history-2026-12-22.md) removes the growth of `diag --plan` with stored quota history (#1299).
- **Draft** — [Monitor view structure (0.30.0)](monitor-view-structure-0.30.md) proposes a view model, column specs on one layout engine, one formatter and theme registry, and fact and property tests instead of hand-pinned strings, so frequent monitor changes touch one declaration.
- **Active** — [cc usage counts one ask](cc-usage-per-ask-2026-12-22.md) corrects the cc usage scope, reads stored receipts by one rule without rewriting the store, and adds a scope check to the event-shape probe.
- **Active** — [Retained session contract](../implementation/RETAINED_SESSIONS.md) covers the registry, retention, replay, and the `--session` and `--fresh` selectors.

## Historical records

- **Historical** — The [0.30.4 release plan](../history/design/release-path-0.30.4-tdd.md) and [December development-cycle audit](../history/design/dev-cycle-2026-12-05.md) record the design and measurements behind the [release workflow](../release-workflow.md).
- **Historical** — The [sync design](../history/design/sync-before-work-2026-11-29.md) and [pilot protocol](../history/design/sync-pilot.md) record the comparison with an existing readiness gate. The [collaboration playbook](../collaboration.md#sync-before-work) gives the current procedure.
- **Historical** — The [0.29.2 feedback and monitor plan](../history/design/loop-and-monitor-0.29.2.md) and [December loop review](../history/design/loop-review-2026-12-03.md) record shipped changes, measurements and proposals. See the [feedback guide](../feedback-loop.md) and [monitor guide](../monitor.md) for current procedures.
- **Historical** — Release plans for [0.24.0](../history/design/plan-0.24.0-2026-11-08.md), [0.24.1](../history/design/plan-0.24.1-2026-11-08.md), [0.24.4](../history/design/plan-0.24.4-2026-11-09.md), [0.24.5–0.24.6](../history/design/plan-0.24.5-2026-11-10.md), [0.25.0](../history/design/plan-0.25.0-2026-11-20.md), and [0.26.0](../history/design/plan-0.26.0-2026-11-21.md).
- **Historical** — The [pre-TDD renewal](../history/design/peerhub-pre-tdd-renewal-2026-10-14.md), [deepthink debate ledger](../history/design/peerhub-deepthink-debate-2026-10-14.md), [CLI and monitoring addendum](../history/design/peerhub-cli-monitoring-inspection-2026-10-14.md), and [session reuse analysis](../history/design/analysis-session-reuse-as-is-2026-10-13.md) record the October architecture review.
- **Historical** — The [monitor peers view](../history/design/monitor-peers-view-2026-10-16.md) records the original layout and deferred proposals for [expanded details](../history/design/monitor-expand-details-2026-10-16.md), [lineage](../history/design/monitor-e2e-lineage-2026-10-16.md), [live evidence](../history/design/live-evidence-archive-2026-10-16.md), and [schema v2](../history/design/db-schema-v2-2026-10-16.md).
- **Historical** — The [blocked streams plan](../history/design/plan-stuck-streams-2026-10-12.md), [quota forecast plan](../history/design/plan-quota-forecast-2026-10-12.md), and [October issue resolution note](../history/design/issue-resolution-2026-10-18.md) record shipped slices and deferred proposals. See the [backlog](../STATUS.md#deferred-backlog-start-triggers) for current triggers.
- **Historical** — The [peer CLI audit](../history/design/peer-cli-option-audit-2026-10-15.md), [model pools and guide design](../history/design/pools-guide-2026-10-17.md), and [profile consolidation proposal](../history/design/profile-ssot-2026-10-29.md) record earlier adapter and model work.
- **Historical** — The [consensus activation draft](../history/design/CONSENSUS-ACTIVATION-RUNBOOK.md) and [REL-005 pytest oracle](../history/design/rel005-pytest-oracle-2026-10-16.md) record earlier operational proposals.
- **Historical** — The [2026-11-22 scoring record](../history/design/scoring-2026-11-22/README.md) preserves the rubric, protocol, scores, and peer replies.
- **Historical** — The monitor pace-health [debate rounds](../history/design/monitor-pace-health-2026-11-23/rounds/) and [scoring rounds](../history/design/monitor-pace-health-2026-11-23/scoring/) preserve the evidence behind the decision record.
- **Historical** — The [design archive](../history/design/) also holds earlier audits and shipped monitor designs. The [archival ledger](../history/ledger-2026-10-17.md) records original commits, hashes, and Git retrieval commands for the design files, reviews, and production call map removed from the tree.
