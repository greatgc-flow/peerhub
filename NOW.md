# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md.

Updated: 2026-12-10

## State

- Published [v0.38.0](https://github.com/greatgc-flow/peerhub/releases/tag/v0.38.0) on 2026-12-10 from `a00147cd`. It ships plan 10 P2-P5: the ag grant fix for `gh --version` and `rg` searches (#889), account-scoped quota readings with specific PICK blockers (#888, closes #863 #856), residual audit ergonomics (#886, closes #862 #881), the provider CLI surface scan and baseline (#887), the PyPI-lag host upgrade retry (#866, #850), stall evidence (#869 #870, #841 #853), collaboration and adapter docs (#885) and the 12-10 profile refresh (#883).
- The release cut bound lane B from ingests plus a waiver file because `merged-b` rejects a full reread where reviewed equals merged (#891). Waivers are tracked in #877 and retire at the next cut whose binding has no waived rows.
- Host venv upgrade gates and the NW live checklist are documented in [release workflow](docs/release-workflow.md#2-tiers).
- Since v0.38.0, #917, #918, #919, #920 and #923 have merged. Open follow-ups: #921, #922 and #924.
- Design 08 is implemented except #796 E2/E4 (parked). Plan 10 holds carry resume conditions on each issue.

## Next (ordered)

1. Next release: Q3P rerun of the four 3P cells on 0.38.0 (plan-mode pytest excluded; drafts outside the repo), then an evidence PR for the remaining 3P cells and provider CLI risks.
2. Open follow-ups: #921 (rerun provenance), #922 (Windows flake) and #924 (remaining workflow work).
3. Parked with triggers: #843 and #681 (NW live), #812 and #857 (pool mappings after deltas accrue), #676 umbrella, #755 #586 #551 #504 #796.
4. W8 requires W2-W4 and authorized E10 host-pact activation. W9 remains conditional on the named Engram receiver and the G3 consumer/operator trust root. See the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
