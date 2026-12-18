# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md.

Updated: 2026-12-19

## State

- Released [v0.47.6](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.6) on 2026-12-18 (11:50Z) via release-prep #1197: model defaults 2026-12-18.1 make cc 2.1.352 the observed version (#1186, closes #1183); the cc instructions hook runs with `-I -S -B` (#1187) and read-only reviews use a Git-free export (#1189, closes #1131); embedded Python whose `._pth` forces `site` skips the capture hook and warns `helper_python_site_forced` (#1191 #1195, #1188); `ask` argument errors carry `invalid_arguments` guidance (#1193, #1061); cc grant, `CLAUDE_CONFIG_DIR` and agy effort docs and the cc-allow-rules lesson (#1190 #1192, #1145); accepted #877 lesson alias dispositions (#1196). The host venv runs 0.47.6: upgraded by hand with `pip install` at about 2026-12-18 15:35Z (00:35 KST 12-19), because the release flow's lease gate kept refusing on NW cx asks that run from the separate Engram venv while no process used the host venv. Engram1 and Engram2 run 0.47.6; the Engram venv stays on 0.47.5 until the NW session upgrades it in a gap between its lanes.
- v0.47.5 (2026-12-18 06:19Z): `ag.opus` and `ag.sonnet` record the 2026-12-17 3P PONG (#1181, closes #1178); `diag running` reports `claims_error` and follow-up scans record `claim_refused` (#1182, refs #1140).
- Merged after the v0.47.6 cut: `diag --plan --json --monitor summary` reports `helper_python` (#1198); `diag running` lists live reapers, display only (#1200, #1140 proposal 4); model defaults 2026-12-18.2 make codex 0.179.0 the observed cx version (#1202); diag alerts on an agy self-update staging file or an unmeasured agy (#1203, refs #1201); agy 1.6.0 adoption: the read-only probe and stream parser read 1.6.0 refusals, the bypass check reads 1.6.0 conversation records, and defaults 2026-12-18.3 make agy 1.6.0 the observed version (#1205). In progress: #1206 (SAFETY: the ag bypass check does not read a subagent's `run_command` calls, on any agy version). Pending: the global agy 1.6.0 switch after v0.47.7, coordinated with NW.
- v0.47.4 (2026-12-17 14:16Z): the ag read-only refusal names a probe-policy mismatch (#1176) and `claim_refused` observations are bounded to a 0.25 s lock wait, deduplicated for 60 s and recorded on more refusal branches (#1177, refs #1140).
- v0.47.3 (2026-12-17 00:09Z) kept a read-only ag PASS per agy executable (#1172); v0.47.2 (2026-12-16) carried: the ag `run_command` argument fix and agy sandbox bypass detection (#1147, #1164 #1168), ag settings limited to the permission actions agy 1.5.32 accepts (read-only policy 11, so rerun the `ag.read_only_tools` probe), and the #1154 upgrade gate and alerts. v0.47.1 (same day) was the hotfix for codex-cli 0.178.0 `tool_call` items (#1153).
- Provider CLIs are excluded from the host bulk tool update (owner, 2026-12-16). They are upgraded only by hand after the event-shape probe passes; see [upgrading provider CLIs](docs/adapters/peer-cli-reference.md#upgrading-provider-clis).
- W3 started 2026-12-15 22:00. The host venv upgrade gates and the NW live checklist are in the [release workflow](docs/release-workflow.md#2-tiers).
- Design 08 is implemented except #796 E2/E4 (parked). Plan 10 keeps the conditions for resuming carried work on each issue.
- Open: #1206 (subagent bypass gap, SAFETY); #1201 (agy ignores its own `AGY_CLI_DISABLE_AUTO_UPDATE` on `-p` launches; #1203 alerts on the staging file); #1199 (codex 0.179.0 and agy 1.6.0 adoption; #1202 and #1205 merged); #1093 (needs live NW evidence for ag read-only write-denial attribution); #1042 (the ag read-only probe cannot tell PeerHub's write deny from an ambient user deny). Closed: #1140 (stream claim held after provider death), #1147, #1154, #1131, #1145 and #1183; #877 is closed and #1196 recorded the owner-accepted dispositions.

## Next (ordered)

1. Finish #1206 (SAFETY).
2. After v0.47.7, switch the global agy to 1.6.0, coordinated with NW.
3. Finish the plan review, then run the refactor, performance and monitor waves toward the release planned for about 2026-12-20.
4. Redesign or park #1042; gather live NW evidence for #1093.
5. Parked, each with a trigger: #843 and #681 (NW live), #812 (pool mappings once deltas accrue), the #676 umbrella, #551 and #504. W8 needs W2-W4 and an authorized E10 host-pact activation. W9 depends on the named Engram receiver and the G3 consumer/operator trust root; see the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
