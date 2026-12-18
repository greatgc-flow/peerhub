# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md.

Updated: 2026-12-18

## State

- Released [v0.47.5](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.5) on 2026-12-18 (06:19Z): `ag.opus` and `ag.sonnet` record the 2026-12-17 3P PONG (model defaults 2026-12-17.1) with whole-float probe-policy display and a `READ_ONLY_PROBE_KEEP` guard (#1181, closes #1178); `diag running` reports `claims_error` and a follow-up scan that finds the stream claimed records `claim_refused` (#1182, refs #1140). The host venv runs 0.47.5 (upgraded 2026-12-18 06:29Z). cc 2.1.352 is installed but not yet the packaged observed version (#1183).
- v0.47.4 (2026-12-17 14:16Z): the ag read-only refusal names a probe-policy mismatch (#1176) and `claim_refused` observations are bounded to a 0.25 s lock wait, deduplicated for 60 s and recorded on more refusal branches (#1177, refs #1140).
- v0.47.3 (2026-12-17 00:09Z) kept a read-only ag PASS per agy executable (#1172); v0.47.2 (2026-12-16) carried: the ag `run_command` argument fix and agy sandbox bypass detection (#1147, #1164 #1168), ag settings limited to the permission actions agy 1.5.32 accepts (read-only policy 11, so rerun the `ag.read_only_tools` probe), and the #1154 upgrade gate and alerts. v0.47.1 (same day) was the hotfix for codex-cli 0.178.0 `tool_call` items (#1153).
- Merged since v0.47.0 (#1147-#1163): the cx `tool_call` fix (#1153) with the v0.47.1 cut (#1157); read-only baseline retry and lease budget (#1151 #1161); `claim_refused` records and claim holders in `diag running` (#1150); read-only cc `python -I -B` scripts (#1149); ag read-only binding from measured agy permission actions (#1163); and the #1154 prevention set: the `tools.event_shape_probe` upgrade gate (#1156), per-family drift and reply_complete spike alerts (#1158) and `unknown_event_types` (#1159). Docs: #1148 #1155 #1160.
- Provider CLIs are excluded from the host bulk tool update (owner, 2026-12-16). They are upgraded only by hand after the event-shape probe passes; see [upgrading provider CLIs](docs/adapters/peer-cli-reference.md#upgrading-provider-clis).
- W3 started 2026-12-15 22:00. The host venv upgrade gates and the NW live checklist are in the [release workflow](docs/release-workflow.md#2-tiers).
- Design 08 is implemented except #796 E2/E4 (parked). Plan 10 keeps the conditions for resuming carried work on each issue.
- Open: #1154 (deferred non-blocking EDGEs, listed on the issue); #1147 (ag `--sandbox` bypass: detection merged in #1164, follow-ups open); #1131 (the ask reaper imports peerhub from the caller's cwd and writes `__pycache__` into read-only workspaces); #1140 (a live but slow ask wrapper keeps the stream claim after the provider dies; proposals 2 and 4 remain after #1177); #1093 (needs live NW evidence for ag read-only write-denial attribution); #1145 (v0.47.0 pre-release review follow-ups); #1183 (cc 2.1.352 event-shape probe, then observed-version bump and cli-surface baseline).

## Next (ordered)

1. Finish the plan review, then run the refactor, performance and monitor waves toward the release planned for about 2026-12-20.
2. Gather live NW evidence for #1093.
3. Keep #877 open until a cut binds with no waived rows.
4. Parked, each with a trigger: #843 and #681 (NW live), #812 (pool mappings once deltas accrue), the #676 umbrella, #551 and #504. W8 needs W2-W4 and an authorized E10 host-pact activation. W9 depends on the named Engram receiver and the G3 consumer/operator trust root; see the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
