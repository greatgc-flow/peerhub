# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md.

Updated: 2026-12-19

## State

- Released [v0.47.9](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.9) on 2026-12-19 (10:57Z) via release-prep #1230: the ag bypass check remembers delegation across asks and reads it from its shape (#1209 items 3-4), an ag usage limit after tool steps settles as `incomplete` and gates its pool (#1226), `ag.effort` on Gemini Helium Medium, the policy-12 read-only agy agent (#1209 item 1, #1162) and executable fingerprint v2 (#1212).
- v0.47.8(https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.8) on 2026-12-19 (05:14Z) via release-prep #1219: agy 1.6.1 support and defaults 2026-12-19.2 making it the observed agy version, the opt-in `ag.helium` profile, and the bypass check counting agy's `swarm` tool as a delegation (#1217); synchronous provider probes run in a kill-on-close Job Object on Windows, so a self-updater no longer outlives a quota probe (#1216, refs #1201); cc 2.1.353 observed (defaults 2026-12-19.1, #1214); CLI version and ag transport caches keyed by file ID (#1211, #1204). The host venv still runs 0.47.6. The global cc swap to 2.1.353 waits for the current sessions to end. agy 1.6.1 self-updated on the host on 2026-12-19 (the owner keeps the latest agy).
- v0.47.7 (2026-12-19 03:11Z) via release-prep #1210: agy 1.6.0 support (#1205), the subagent fail-closed bypass check (`ag_subagent_unverified`, #1208), diag agy self-update alerts (#1203), `diag running` reapers (#1200), codex 0.179.0 observed (#1202).
- v0.47.6 (2026-12-18 11:50Z) via release-prep #1197: cc 2.1.352 observed (#1186), cc hook `-I -S -B` (#1187), Git-free read-only review export (#1189), `helper_python_site_forced` (#1191 #1195), `invalid_arguments` guidance (#1193). The host venv was upgraded to it by hand at 2026-12-18 15:10Z because the release flow's lease gate kept refusing on NW cx asks from the separate Engram venv.
- v0.47.5 (2026-12-18 06:19Z): `ag.opus` and `ag.sonnet` record the 2026-12-17 3P PONG (#1181, closes #1178); `diag running` reports `claims_error` and follow-up scans record `claim_refused` (#1182, refs #1140).
- Landed after v0.47.9: agy 1.6.1 lapsed quota windows and partial-refresh backoff (#1220, refs #1201) and the Low-integrity launch path for host checks (#1231, part 1 of #1213); part 2 (#1232, allowlist, gates and `--host-check`) is in review. Every agy executable needs a new `ag.read_only_tools` PASS for policy 12 (shipped in v0.47.9); the PkgDev host agy 1.6.1 already has one.
- v0.47.4 (2026-12-17 14:16Z): the ag read-only refusal names a probe-policy mismatch (#1176) and `claim_refused` observations are bounded to a 0.25 s lock wait, deduplicated for 60 s and recorded on more refusal branches (#1177, refs #1140).
- v0.47.3 (2026-12-17 00:09Z) kept a read-only ag PASS per agy executable (#1172); v0.47.2 (2026-12-16) carried: the ag `run_command` argument fix and agy sandbox bypass detection (#1147, #1164 #1168), ag settings limited to the permission actions agy 1.5.32 accepts (read-only policy 11, so rerun the `ag.read_only_tools` probe), and the #1154 upgrade gate and alerts. v0.47.1 (same day) was the hotfix for codex-cli 0.178.0 `tool_call` items (#1153).
- Provider CLIs are excluded from the host bulk tool update (owner, 2026-12-16). They are upgraded only by hand after the event-shape probe passes; see [upgrading provider CLIs](docs/adapters/peer-cli-reference.md#upgrading-provider-clis).
- W3 started 2026-12-15 22:00. The host venv upgrade gates and the NW live checklist are in the [release workflow](docs/release-workflow.md#2-tiers).
- Design 08 is implemented except #796 E2/E4 (parked). Plan 10 keeps the conditions for resuming carried work on each issue.
- Open: #1209 (bypass check follow-ups after the subagent fail-closed); #1212 (fingerprint can merge case-distinct executables); #1162 (agy `search_web` has no permission action); #1201 (agy ignores its own `AGY_CLI_DISABLE_AUTO_UPDATE` on `-p` launches; #1203 alerts on the staging file); #1199 (codex 0.179.0 and agy 1.6.x adoption; #1217 merged); #1213 (host-brokered test runs for cx writable asks; part 1 #1231 merged, part 2 #1232 in review); #1233 (PeerHub's own Git calls start bare `git`); #1042 (the ag read-only probe cannot tell PeerHub's write deny from an ambient user deny), with PR #1093 for its live NW evidence. Closed: #1206, #1140, #1147, #1154, #1131, #1145 and #1183; #877 is closed and #1196 recorded the owner-accepted dispositions.

## Next (ordered)

1. Rerun the `ag.read_only_tools` probe for each agy executable (NW and Engram hosts): policy 12 shipped in v0.47.9.
2. Upgrade the host venv to 0.47.9; swap the global cc to 2.1.353 once the current sessions end; coordinate the global agy with NW.
3. Finish the plan review, then run the refactor, performance and monitor waves toward the release planned for about 2026-12-20.
4. Redesign or park #1042; gather live NW evidence for #1093.
5. Parked, each with a trigger: #843 and #681 (NW live), #812 (pool mappings once deltas accrue), the #676 umbrella, #551 and #504. W8 needs W2-W4 and an authorized E10 host-pact activation. W9 depends on the named Engram receiver and the G3 consumer/operator trust root; see the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
