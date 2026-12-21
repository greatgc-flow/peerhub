# PeerHub Development Status

> See [NOW.md](../NOW.md) for active work and [CHANGELOG](../CHANGELOG.md) for release history. This page records the source version and deferred work.

## Current source: v0.47.13

The 8 December audit freezes main at `5b80943f66844eff85669a9a6c61ae82ceccd303`, after the v0.34.0 release target `d20befcf5c1f4718b3aa73c2975365fcfdb9716a`. Source version, published release, candidate PR and installed-host version are separate facts. See the [current residual intake](design/roadmap-2026-12/01-requirements.md#current-residual-intake--8-december-2026), [source/document gaps](design/roadmap-2026-12/02-analysis.md#current-source-and-document-gaps--8-december-2026) and [implementation/TDD contract](design/roadmap-2026-12/06-phase-e.md#residual-implementation-contract--8-december-2026).

## Remaining work

The [issue resolution note](history/design/issue-resolution-2026-10-18.md) records deferred top-level `peerhub readiness` (#145), lazy imports, the queue/provider timing split, and arbitrary-model monitor/readiness integration (#194). Reopen deferred [review trade-offs](history/design/audit-0.26.0-regressions.md) (#424) when a trigger or user report appears.

### M2/M3 library feature freeze

New feature work is frozen in the 27 modules below. They are outside the
transitive import closure of `ask`, `batch`, `diag`, and `monitor_read_model`,
including deferred imports. The five reached M2 modules stay active
(`accounts`, `batch`, `billing`, `billing_secret`, and `chain_storage`).

Existing consumers, public imports, compatibility, stored formats, tests,
and release checks remain supported. Reopen a frozen module only to address
a named consumer's failing acceptance case, fulfill a compatibility
obligation, or fix a security or correctness defect. Speculative features
and module deletion have no release slot. Issue #681 is the named consumer activating only the follow-up queue production path under E2; the `peerhub followup` and `peerhub run work` commands now reach it (W3 P6), while it stays outside the four-root ask/batch/diag/monitor closure below. Other frozen modules remain governed by the triggers below.

<!-- frozen-modules:start -->
- `a2a`
- `a2a_http`
- `a2a_journal`
- `approval`
- `artifact`
- `authoritative`
- `backup`
- `boundary`
- `eval`
- `followup_import`
- `followup_queue`
- `host`
- `manifest`
- `mcp`
- `memory`
- `orchestration`
- `orchestration_deadline`
- `orchestration_journal`
- `orchestration_model`
- `routing`
- `runtime_port`
- `search`
- `skill_models`
- `skill_projection`
- `skill_source`
- `skills`
- `sqlite_tx`
- `work`
<!-- frozen-modules:end -->

### Deferred backlog (start triggers)

| Item | Start trigger / decision |
|---|---|
| Monitor TUI follow-on (activated) | The owner request is present: [design 08](design/roadmap-2026-12/08-monitor-tui.md) now owns A–H implementation and acceptance. This is active scope, not a future generic TUI trigger. |
| Store schema v2 slices | A feature needs a non-additive schema change; current schema is v4. |
| DB lineage/provenance | Cross-store comparison becomes a recurring need. |
| `peerhub diag peers` capability probe | [Peer limits](adapters/peer-cli-reference.md#sandbox-and-event-limits) drifts too often. |
| `peerhub diag readiness --probe`: paid active probe + before/after benchmark (#145 part 2) | NOT implemented on purpose: diag stays read-only; the manual [smoke recipe](../CONTRIBUTING.md#installed-cli-profile-smoke) is enough. Revisit if the all-profile ping recurs often. |
| View monitor quota on a phone (Telegram bot, #313) | Owner decision plus a BotFather token; keep it outside the peerhub package unless a real need appears. |
| Stuck-streams PRs 4-6 and automated timeout settlement ([plan](history/design/plan-stuck-streams-2026-10-12.md)) | PRs 1-3 shipped in v0.16.0; the rest is deferred until the abandonment and recovery contracts are reviewed (renewal design) and an owner asks. |
| Monitor extensions: `monitor-expand-details`, `monitor-e2e-lineage`, `live-evidence-archive`, full `db-schema-v2` DDL ([design](history/design/monitor-peers-view-2026-10-16.md)) | Deferred; start when a demonstrated operator need appears, or with the store schema v2 trigger above. |
| cx/ag/cc response `final` field separating narration from the final answer (#164 part B) | NOT implemented on purpose: v0.20.0 keeps the aggregate cx response unless explicit phase metadata marks commentary; a final-only response could drop answer content. Revisit with a concrete mismatch case and a schema decision. |
| LATER L1-L10 of the 2026-11-14 survey | Triggers are recorded in #366. |
| Per-peer prompt-cache TTL (#415) | Pilot an opt-in for cc when at least 20% of same-stream gaps are over 5 and up to 60 minutes, cache-read/write tokens are at least 2:1, and cc PACE is below both cx and ag. Revisit cx when telemetry shows expiry misses and the installed CLI documents a supported setting. Revisit ag when the CLI documents a TTL setting and reports reliable counters. Revisit API peers individually when credentials and measured expiry misses are available. Use the [archived measurement plan](history/design/backlog-cache-ttl-2026-11-20.md) to confirm savings before enabling an opt-in for any peer. |

See [operational lessons](lessons.md) and [maintainer notes](../CONTRIBUTING.md#development-notes).

## Known deferred defects

See the [2026-10-20 triage and revisit triggers](history/deferred-defects-2026-10-20.md).
The [CLI wiring gate](../CONTRIBUTING.md#code-and-tests) applies before starting that work.
