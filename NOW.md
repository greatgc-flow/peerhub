# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md.

Updated: 2026-12-11

## State

- Published [v0.39.0](https://github.com/greatgc-flow/peerhub/releases/tag/v0.39.0) on 2026-12-11 from `119bf5e6`. It ships the monitor redesign on one shared view model (#923), review summaries bound to the reviewed commit with `--expect-sha` (#925), an always-present `decision` key in `diag --plan` JSON (#926), the host upgrade blackout gate (#919), shard provenance that survives failed-job reruns in CI and release verification (#928, #936), skip markers that require an issue or platform reason (#929), re-cutting after a closed preparation PR (#932), and docs (#917, #927).
- The release cut bound lane B from ingests plus a waiver file because `merged-b` rejects a full reread where reviewed equals merged (#891). The 0.39.0 binding waived 16 of 333 rows to #877, which stays open until a cut binds with no waived rows.
- Host venv upgrade gates and the NW live checklist are documented in [release workflow](docs/release-workflow.md#2-tiers).
- Design 08 is implemented except #796 E2/E4 (parked). Plan 10 holds carry resume conditions on each issue.

## Next (ordered)

1. Next release: Q3P rerun of the four 3P cells on 0.38.0 (plan-mode pytest excluded; drafts outside the repo), then an evidence PR for the remaining 3P cells and provider CLI risks.
2. Open follow-ups: #922 (Windows flake), #924 (remaining monitor work), #930 (rescore fixes) and #933 (re-cut resume).
3. Parked with triggers: #843 and #681 (NW live), #812 and #857 (pool mappings after deltas accrue), #676 umbrella, #755 #586 #551 #504 #796.
4. W8 requires W2-W4 and authorized E10 host-pact activation. W9 remains conditional on the named Engram receiver and the G3 consumer/operator trust root. See the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
