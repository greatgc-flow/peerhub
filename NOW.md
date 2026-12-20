# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md. Keep this file at most 30 lines (`test_now_handoff_contract`).

Updated: 2026-12-20

## State

- Released [v0.47.11](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.11) on 2026-12-19 (19:56Z) via release-prep #1252: every agy launch first stamps agy's `last_check.timestamp`, so its background updater no longer spawns (#1240, refs #1201); an ask on a locked shared store fails as `storage_busy` (exit 4) instead of `ask_unexpected_failure` (#1246); the cx Windows workspace probe timeout scales with load and retries once (#1247, #1249); monitor quota refresh waits 60, 120 then 210 s before reprobing a peer whose newest probes only failed (#1245, #1248); the orphan deadline reaper gets 30 s to start (#1241, #1243); a resumed writable cx ask keeps the Codex config's `writable_roots` (#1250, #1251).
- Earlier releases (v0.47.1 to v0.47.10): see [CHANGELOG.md](CHANGELOG.md); v0.47.9 policy 12 needs a new `ag.read_only_tools` PASS per agy executable (PkgDev host agy 1.6.1 has one).
- Provider CLIs are excluded from the host bulk tool update (owner, 2026-12-16). They are upgraded only by hand after the event-shape probe passes; see [upgrading provider CLIs](docs/adapters/peer-cli-reference.md#upgrading-provider-clis).
- W3 started 2026-12-15 22:00. The host venv upgrade gates and the NW live checklist are in the [release workflow](docs/release-workflow.md#2-tiers).
- Design 08 is implemented except #796 E2/E4 (parked). Plan 10 keeps the conditions for resuming carried work on each issue.
- Open: #1209 (bypass check follow-ups, items 1-4 remain after item 5 landed); #1212 (fingerprint can merge case-distinct executables); #1162 (agy `search_web` has no permission action); #1201 (agy ignores its own `AGY_CLI_DISABLE_AUTO_UPDATE` on `-p` launches; #1203 alerts on the staging file); #1199 (codex 0.179.0 and agy 1.6.x adoption; #1217 merged); #1236 residuals (the issue is closed; awaiting an owner decision: a concurrent config writer during `diag running` progress diff, and `core.worktree`); #1253 (PR #1254); #1042 (the ag read-only probe cannot tell PeerHub's write deny from an ambient user deny), with PR #1093 for its live NW evidence. Closed: #1213, #1233, #1237, #1206, #1140, #1147, #1154, #1131, #1145 and #1183; #877 is closed and #1196 recorded the owner-accepted dispositions.

## Next (ordered)

1. Rerun the `ag.read_only_tools` probe for each agy executable (NW and Engram hosts): policy 12 shipped in v0.47.9.
2. Upgrade the host venv to 0.47.11 and NW to 0.47.11; swap the global cc to 2.1.353 once the lead session exits; coordinate the global agy with NW.
3. Owner decisions: the #1236 residuals.
4. Finish the plan review, then run the refactor, performance and monitor waves.
5. Redesign or park #1042; gather live NW evidence for #1093.
6. Parked, each with a trigger: #843 and #681 (NW live), #812 (pool mappings once deltas accrue), the #676 umbrella, #551 and #504. W8 needs W2-W4 and an authorized E10 host-pact activation. W9 depends on the named Engram receiver and the G3 consumer/operator trust root; see the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
