# PeerHub Development Status

> See [NOW.md](../NOW.md) for active work and [CHANGELOG](../CHANGELOG.md) for release history. This page records the source version and deferred work.

## Current source: v0.30.6

## Remaining work

The [issue resolution note](history/design/issue-resolution-2026-10-18.md) records deferred top-level `peerhub readiness` (#145), lazy imports, the queue/provider timing split, and arbitrary-model monitor/readiness integration (#194). Reopen deferred [review trade-offs](history/design/audit-0.26.0-regressions.md) (#424) when a trigger or user report appears.

### Deferred backlog (start triggers)

| Item | Start trigger / decision |
|---|---|
| Interactive TUI for monitor | Owner asks after the visual refresh settles. |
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

## Known deferred defects (triage #241, 2026-10-20)

Valid-but-deliberately-unimplemented findings; each is closed `not planned` with label `deferred`. Library-only components (A2A, MCP, ExtensionHost, Work/Skills, Search, Approval, durable plans) have no CLI wiring. **Gate:** #225, #234 and #238 must be fixed before any A2A/Skills/ExtensionHost wiring merges; #231 is the first to promote if large probe output is reported.

| Issue | Revisit trigger / reason |
|---|---|
| #202 | L: Router ignores cost sensitivity; revisit when an actual consumer requires defined cost semantics. |
| #203 | L: zero-quota candidate demonstrably wins, but Router never dispatches; revisit before automated routing adoption. |
| #206 | C: known AG error flags are rejected; revisit only with a supported, sanitized flat-status failure fixture. |
| #207 | Closed-loop balancing is unimplemented product scope; revisit only on an explicit routing requirement. |
| #208 | C: watch/snapshot already work; revisit interactive TUI only after a demonstrated operator workflow need. |
| #209 | Universal ledger/benchmark expansion is disproportionate; revisit after a concrete escaped regression exposes a missing gate. |
| #211 | C: fresh catch-up retains all redirect pins before trimming; revisit on measured memory/latency trouble in realistic streams. |
| #212 | L: late EOF bypasses deadline recheck; revisit before A2A deployment or support for affected response wrappers. |
| #213 | L: budget omission and conservative byte accounting are intentional; revisit when a consumer requires pin-coverage reporting. |
| #214 | L: runtime temp output is unbounded until completion; revisit before adopting ProcessRuntimeAdapter for unattended commands. |
| #216 | L: host transition has a real stale-state race; revisit before concurrent ExtensionHost use. |
| #217 | L: MCP duplicates result data, but compatibility is intentional surface area and token impact unproved; revisit with measured client overhead. |
| #218 | L: sanitizer demonstrably drops prefix wildcard; revisit when shipped Search has an actual user or CLI integration. |
| #219 | L: scores collapse but SQL ranking survives; revisit when a consumer uses numeric relevance. |
| #220 | L: metadata search fetches all lexical hits; revisit on an adopted search workload showing material memory cost. |
| #221 | C: ask guard scans history under write lock; revisit on measured latency/contention rather than add binding projections speculatively. |
| #222 | L: replay and N+1 reads exist; revisit with substantial Work/Skill usage and measured bottlenecks. |
| #223 | L: source iterator eagerly loads stream IDs; pinned snapshot is intentional; revisit on large exports or WAL pressure. |
| #224 | L: re-index falsely adopts changed content, but execution integrity still rejects drift; revisit when SkillCatalog is adopted. |
| #225 | L: reducer accepts initial ACTIVE state; revisit before Skills authorization consumes externally authored/imported records. |
| #226 | C/L: constructor reinstalls triggers, but CLI readers bypass it; revisit on measured ask/refresh lock overhead. |
| #227 | L: rebuild mixes snapshots under concurrent writes; current restore requires quiescence; revisit before supporting online rebuild. |
| #228 | L: YAML/fallback meanings diverge; revisit before portable Skills manifests become a supported user workflow. |
| #231 | C: probe buffers lack byte caps, but a cross-provider streaming rewrite lacks demonstrated need; revisit on measured excessive output/RSS. |
| #233 | L: malformed proof raises AttributeError, but verification still stops before replacement; revisit on supported backup-import use. |
| #234 | L: A2A owner check is outside append transaction; revisit before concurrent durable A2A deployment. |
| #235 | L: A2A/plan journals repeatedly replay history; revisit with adopted workloads demonstrating coordination latency. |
| #236 | L: observations grow indefinitely; revisit before long-lived A2A monitoring is deployed. |
| #237 | L: approval can cross TTL, but consumption checks expiry atomically; revisit when stale approval state affects a real operator flow. |
| #238 | L: concurrent same-status evidence can be falsely acknowledged; revisit before multi-writer durable A2A use. |
| #243 | Monitor UX v2 design spec: no demonstrated reading problem (existing monitor covers most of it). Revisit when the owner supplies a recurring confusion or a disliked capture; then one S-sized follow-up with visual signoff (SOURCE/SIGNAL columns, attention strip). |

#248 indexes the follow-up scope. #260 records triggers for the evidence chain, semantic outcomes versus delivery, and remaining P1/P2 findings. Revisit evidence, credit, and quota work with #258 and #215 when the owner approves a consumer and an evidence contract. Revisit pricing research (#259) when a concrete pricing decision is needed.
