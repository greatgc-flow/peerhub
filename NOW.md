# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md.

Updated: 2026-12-10

## State

- Published [v0.38.0](https://github.com/greatgc-flow/peerhub/releases/tag/v0.38.0) on 2026-12-10 from `a00147cd`. It ships plan 10 P2-P5: the ag grant fix for `gh --version` and `rg` searches (#889), account-scoped quota readings with specific PICK blockers (#888, closes #863 #856), residual audit ergonomics (#886, closes #862 #881), the provider CLI surface scan and baseline (#887), the PyPI-lag host upgrade retry (#866, #850), stall evidence (#869 #870, #841 #853), collaboration and adapter docs (#885) and the 12-10 profile refresh (#883).
- The release cut bound lane B from ingests plus a waiver file (68 known defects, tracked in #877) because `merged-b` rejects a full reread where reviewed equals merged (#891).
- Host venv upgrade to 0.38.0 runs only while `diag --plan` shows RUN=0 and never 08:35-09:30Z (NW reset launcher). After it, NW receives a live checklist.
- Design 08 is implemented except #796 E2/E4 (parked). Plan 10 holds carry resume conditions on each issue.

## Next (ordered)

1. Next release: #892 (P1, #877 visual debt) after CI; #891 merged-b cut binding with one independent review; Q3P rerun of the four 3P cells on 0.38.0 (plan-mode pytest excluded; drafts outside the repo) then an evidence PR closing #686 and #875; #884 provider CLI risks.
2. Parked with triggers: #842 store retarget (live consumer first, data-loss review), #843 and #681 (NW live), #812 and #857 (pool mappings after deltas accrue), #676 umbrella, #755 #586 #551 #504 #796.
3. W8 requires W2-W4 and authorized E10 host-pact activation. W9 remains conditional on the named Engram receiver and the G3 consumer/operator trust root. See the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
