# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md. Keep this file at most 30 lines (`test_now_handoff_contract`).

Updated: 2026-12-20

## State

- Released [v0.47.12](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.12) on 2026-12-20 via release-prep #1270 (PyPI run 50600319299): ag stdin liveness on Windows (#1057, #1256); cancel-after-probe keeps workspace changes across a claim takeover (#1065, #1257); cx resume roots narrowed to `--add-dir` when a project layer is present or indeterminate (#1254, #1264; #1253, #1259); probe receipts keep path identities across takeover (#1260, #1265); monitor SYSTEM line above POOLS (#1266); `peerhub explain` entries and sandbox help (#1269); collaboration rules (#1262).
- Earlier releases (v0.47.1 to v0.47.11): see [CHANGELOG.md](CHANGELOG.md). v0.47.11 (2026-12-19, #1252): agy stamps `last_check.timestamp` on launch (#1240, refs #1201); locked-store asks fail as `storage_busy` (exit 4) (#1246); cx Windows probe timeout scales with load (#1247, #1249); monitor quota reprobe backoff (#1245, #1248); orphan reaper gets 30 s to start (#1241, #1243); resumed writable cx keeps `writable_roots` (#1250, #1251). v0.47.9 policy 12 needs a new `ag.read_only_tools` PASS per agy executable (PkgDev host agy 1.6.1 has one).
- Venvs: Engram, Engram1, Engram2 and the PkgDev host were on 0.47.11; 0.47.12 upgrades are in progress (host waits for lease-active asks). Host cc 2.1.352; the 2.1.353 swap waits for the lead session to exit.
- Pre-release live probes ran on the PkgDev host: event-shape cx/ag/cc PASS, `ag.read_only_tools` PASS for agy 1.6.1; #1199 closed. Live checks now run in PkgDev, not via NW (owner, 2026-12-20).
- Provider CLIs are excluded from the host bulk tool update (owner, 2026-12-16). They are upgraded only by hand after the event-shape probe passes; see [upgrading provider CLIs](docs/adapters/peer-cli-reference.md#upgrading-provider-clis).
- Design 08 is implemented except #796 E2/E4 (parked). Plan 10 keeps the conditions for resuming carried work on each issue.
- Open: #1258 (keyed HMAC for persisted probe path ids); #1259 (item 2 and `_toml_literal` residuals after #1254/#1264); #1263 (oa/ga paid-API measurements await owner); #1267 (CLI review items; top: `diag --plan` PICK names deprecated `cx.deepthink`); #1268 (monitor SYSTEM line off-by-one when pools fit exactly); #1209 (still open; its body lists items 1-4, while v0.47.9 and v0.47.10 record items 1 and 3-5 landed, item 2 unconfirmed); #1212 (fingerprint can merge case-distinct executables); #1162 (agy `search_web` has no permission action); #1201 (agy ignores its own `AGY_CLI_DISABLE_AUTO_UPDATE` on `-p` launches; #1203 alerts on the staging file); #1042 (the ag read-only probe cannot tell PeerHub's write deny from an ambient user deny), with PR #1093 for its live NW evidence.
- Closed: #1236 residuals (owner decided: documented); #1199; #1213, #1233, #1237, #1206, #1140, #1147, #1154, #1131, #1145, #1183; #877 is closed and #1196 recorded the owner-accepted dispositions.

## Next (ordered)

1. Rerun `ag.read_only_tools` for the remaining agy executables (NW and Engram hosts; PkgDev host passed): policy 12 shipped in v0.47.9.
2. Finish the 0.47.12 venv upgrades (the host resumes by itself after lease-active asks); swap the global cc to 2.1.353 once the lead session exits; coordinate the global agy with NW.
3. Finish the plan review, then run the refactor, performance and monitor waves.
4. Redesign or park #1042; gather live NW evidence for #1093.
5. Parked, each with a trigger: #843 and #681 (NW live), #812 (pool mappings once deltas accrue), the #676 umbrella, #551 and #504. W8 needs W2-W4 and an authorized E10 host-pact activation. W9 depends on the named Engram receiver and the G3 consumer/operator trust root; see the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
