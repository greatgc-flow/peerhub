# Now

Read this first: current state and next steps. Recent flow is the top of CHANGELOG.md and `git log --oneline -10`.
Update it in the same PR when the state or next steps change. Keep it under 30 lines.

Updated: 2026-12-02

## State

- [Released v0.30.2](https://github.com/greatgc-flow/peerhub/releases/tag/v0.30.2): #533 #536 #539 #543 #544 #545 #546 #547 #550, recorded-error fixes, CLI self-update off and per-launch switches, agy 1.5.22, version-probe cache, the profile checklist (`profile check`, `--offline`), seats by stage with top tiers as opt-in escalation (no separate final check), owner profile bindings (defaults `2026-12-02.6`; `ag.opus` PONG pending on 3P quota), the effort-review benchmark and the monitor hang fix. #553 holds the deferred CLI-review items, #554 the model_ping error display.
- Released [v0.30.1](https://github.com/greatgc-flow/peerhub/releases/tag/v0.30.1): numeric precision and safe lead context cap (#535), and refreshed CLI profiles, explicit unknown catalog evidence and generation-marker diagnostics (#538). The [publish workflow](https://github.com/greatgc-flow/peerhub/actions/runs/46627837818), clean PyPI install and wheel-to-tag check passed. The Windows matrix passed on rerun (#539).
- Released: v0.30.0: owner dispatch policy (`[dispatch] exclude_peers` in `models.toml`, enforced by `ask` and `batch run`), `diag --plan` as a decision view (no ranking; cards; stale withheld), neutral and shorter guidance, the usage and feedback loop (`docs/feedback-loop.md`), `monitor abandon` for stranded STARTED turns (#530), safe release-lock takeover (#532). v0.29.2 part two: bar-first monitor priority, failure causes, quota refusal gate; part one: current guide, finer bars, one-decimal LEFT, the usable line, a denser expand view. v0.29.1: usable replies without marks. v0.29.0: task classes, outcome marks, the one-command consultation, stream health, the HEAVY resume guard. Open items are classified in `docs/design/remaining-0.29-2026-11-29.md`. Branches: `main` and `feat/activity-export-v1-20261128` (#506, draft until the Engram WP6 receiver exists).

## Next (ordered)

1. [#533](https://github.com/greatgc-flow/peerhub/issues/533): plan peer aliases, abandon liveness, per-ask Git cost and the REL-005 flake. [#536](https://github.com/greatgc-flow/peerhub/issues/536): refusal settlement and timeout policy. [#537](https://github.com/greatgc-flow/peerhub/issues/537): task-scoped ag build/test permission design. [#539](https://github.com/greatgc-flow/peerhub/issues/539): synchronize stdin reads in fake CLI tests.
2. Monitor view restructure (0.31.0): view model, column specs on one layout engine, one formatter and theme registry, fact and property tests instead of hand-pinned strings (`docs/design/monitor-view-structure-0.30.md`, draft; review first). Then the deferred view items: one QUOTA table in expand, a compact `in` cell, failed-state links.
3. [#524](https://github.com/greatgc-flow/peerhub/issues/524) cx per-call context: needs a codex event that reports per-call usage; ag ships in 0.29.0.
4. [#504](https://github.com/greatgc-flow/peerhub/issues/504): agy 1.5.20 evidence confirms `result.error` for the sampled quota refusal. Validate the observed `error_message` step before narrowing the classifier.
5. #515 stage 2 (commands and test results from provider events) waits for a pinned cx `exec --json` sample. #516's denied-command display and an ag command probe wait for a redacted agy transcript sample.
6. [#506](https://github.com/greatgc-flow/peerhub/pull/506) Activity export: fix the five 0.28.3 review defects (reply_to scope, scoped cursor heads, response provenance, explicit `--db`, file-alias lineage) and land only the scope the Engram receiver needs.
7. After two weeks of `--class` data: per-class profile comparison and the pool-cost estimate (peer efficiency, Slice E).
8. Deferred until a trigger: cc telemetry `output_incomplete` (cc dispatched again), #497 item 5 (a monitor `--json` consumer), #488 item 4 (TUI backlog), role-file templates (a second repository uses them), Engram and VerySimpleGuide adopting NOW.md and lane rules (one accurate release).
