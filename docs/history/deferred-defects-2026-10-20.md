# Deferred defects from #241 (2026-10-20)

The triage closed these findings as `not planned` with the `deferred` label. See the [CLI wiring gate](../../CONTRIBUTING.md#code-and-tests) for the current maintainer policy. Promote #231 first if large probe output is reported.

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
