# Now

Read this first: current state and next steps. Recent flow is the top of CHANGELOG.md and `git log --oneline -10`.
Update it only at release or session close. Keep it under 30 lines.

Updated: 2026-12-03

## State

- v0.30.5 (in preparation) combines the Tier 3 release-path bootstrap, eight Windows shards with candidate reuse, staged publish, bounded receipts and context warnings, runtime fixes, and profile defaults `2026-12-03.1` with eight promoted PONGs. See the [combined changelog](CHANGELOG.md#0305---2026-12-03).
- [Released v0.30.4](https://github.com/greatgc-flow/peerhub/releases/tag/v0.30.4): per-class timeout policy with receipts and downstream stream names (#536; orphan deadline deferred), ag denials on delivered replies (#537), upward config discovery (#533), publish only from first-parent `main`. Release-path design and TDD plan with step 0 probes in #562 (fast-forward PASS; six shards about 8.5 min, so eight proposed).
- [Released v0.30.3](https://github.com/greatgc-flow/peerhub/releases/tag/v0.30.3): named CLI launch options (8 live probes PASS), the profile path (structured `model_ping` evidence with pending-quota #554, overlay `profile_refresh` plan/apply/rollback, generated binding tables), quota-only monitor reads and Windows-only Python 3.14/3.15 support (#542 split; #541 tracks restoration), draft lookup by release ID (#556), the release workflow doc and the loop review (`docs/design/loop-review-2026-12-03.md`).
- [Released v0.30.2](https://github.com/greatgc-flow/peerhub/releases/tag/v0.30.2): #533 #536 #539 #543 #544 #545 #546 #547 #550, recorded-error fixes, CLI self-update off and per-launch switches, agy 1.5.22, version-probe cache, the profile checklist (`profile check`, `--offline`), seats by stage with top tiers as opt-in escalation (no separate final check), owner profile bindings (defaults `2026-12-02.6`; `ag.opus` PONG pending on 3P quota), the effort-review benchmark and the monitor hang fix. #553 holds the deferred CLI-review items, #554 the model_ping error display.
- Released [v0.30.1](https://github.com/greatgc-flow/peerhub/releases/tag/v0.30.1): numeric precision and safe lead context cap (#535), and refreshed CLI profiles, explicit unknown catalog evidence and generation-marker diagnostics (#538). The [publish workflow](https://github.com/greatgc-flow/peerhub/actions/runs/46627837818), clean PyPI install and wheel-to-tag check passed. The Windows matrix passed on rerun (#539).
- Released: v0.30.0: owner dispatch policy (`[dispatch] exclude_peers` in `models.toml`, enforced by `ask` and `batch run`), `diag --plan` as a decision view (no ranking; cards; stale withheld), neutral and shorter guidance, the usage and feedback loop (`docs/feedback-loop.md`), `monitor abandon` for stranded STARTED turns (#530), safe release-lock takeover (#532). v0.29.2 part two: bar-first monitor priority, failure causes, quota refusal gate; part one: current guide, finer bars, one-decimal LEFT, the usable line, a denser expand view. v0.29.1: usable replies without marks. v0.29.0: task classes, outcome marks, the one-command consultation, stream health, the HEAVY resume guard. Open items are classified in `docs/design/remaining-0.29-2026-11-29.md`. Branches: `main` and `feat/activity-export-v1-20261128` (#506, draft until the Engram WP6 receiver exists).

## Next (ordered)

1. Finish the 0.30.5 cut using the [release checklist](CONTRIBUTING.md#releasing).
2. After 0.30.5, rehearse Spike B in the probe repository before the first production fast-path cut. Measure against the [release-path targets](docs/design/release-path-0.30.5.md). Resume #551 stage 2 and the low/medium/high effort grid when quota is available (owner ledger rows 23 and 27).
3. [#557](https://github.com/greatgc-flow/peerhub/issues/557) Monitor view restructure (0.31.0): `docs/design/monitor-view-structure-0.30.md` (draft; review first), the deferred view items and the monitor items of #553/#544. Then [#552](https://github.com/greatgc-flow/peerhub/issues/552) busy-lane follow-ups (0.31.x; changelog fragments first).
4. [#524](https://github.com/greatgc-flow/peerhub/issues/524) cx per-call context: needs a codex event that reports per-call usage; ag ships in 0.29.0.
5. [#504](https://github.com/greatgc-flow/peerhub/issues/504): 0.30.5 recognizes direct `result.error` as terminal quota evidence. Validate the observed `error_message` step before considering any extension to the classifier.
6. #515 stage 2 (commands and test results from provider events) waits for a pinned cx `exec --json` sample. #516's denied-command display and an ag command probe wait for a redacted agy transcript sample.
7. [#506](https://github.com/greatgc-flow/peerhub/pull/506) Activity export: fix the five 0.28.3 review defects (reply_to scope, scoped cursor heads, response provenance, explicit `--db`, file-alias lineage) and land only the scope the Engram receiver needs.
8. After two weeks of `--class` data: per-class profile comparison and the pool-cost estimate (peer efficiency, Slice E).
9. Deferred until a trigger: cc telemetry `output_incomplete` (cc dispatched again), #497 item 5 (a monitor `--json` consumer), #488 item 4 (TUI backlog), role-file templates (a second repository uses them), Engram and VerySimpleGuide adopting NOW.md and lane rules (one accurate release).
