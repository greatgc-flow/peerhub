# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md. Keep this file at most 30 lines (`test_now_handoff_contract`).

Updated: 2026-12-21

## State

- Released [v0.47.13](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.13) on 2026-12-21 via release-prep #1280 (PyPI run 50708692180): release host upgrade ignores lease-active asks from other installations (#1272, #1275; verified live: 6-7 foreign asks ignored); `diag --plan` PICK names canonical profiles, compact `diag --json` (`--all` for the full stream list), shared pool state with monitor, stale latest hidden (#1267, #1273); Windows codex home and dangling config links narrow cx resume roots (#1259, #1274); monitor SYSTEM yields to pools at an exact fit (#1268, #1276); ask help, store-overlap recovery and result recipe (#1267, #1277).
- Earlier releases (v0.47.1 to v0.47.12): see [CHANGELOG.md](CHANGELOG.md). v0.47.12 (2026-12-20, #1270): ag stdin liveness (#1256), cx resume roots (#1254, #1264), monitor SYSTEM line (#1266), explain entries (#1269). v0.47.11 (2026-12-19, #1252): agy stamps `last_check.timestamp` on launch (#1240, refs #1201); locked-store asks fail as `storage_busy` (exit 4) (#1246); cx Windows probe timeout scales with load (#1247, #1249); monitor quota reprobe backoff (#1245, #1248); orphan reaper gets 30 s to start (#1241, #1243); resumed writable cx keeps `writable_roots` (#1250, #1251). v0.47.9 policy 12 needs a new `ag.read_only_tools` PASS per agy executable (PkgDev host agy 1.6.1 has one).
- Venvs: PkgDev host on 0.47.13 (also 32 non-PeerHub packages upgraded; pymupdf held at 1.x). Engram1/Engram2 upgrade to 0.47.13 when idle; NW's Engram venv upgrades at its own zero-ask point. Host cc 2.1.353.
- Pre-release live probes ran on the PkgDev host: event-shape cx/ag/cc PASS, `ag.read_only_tools` PASS for agy 1.6.1; #1199 closed. Live checks now run in PkgDev, not via NW (owner, 2026-12-20).
- Provider CLIs are excluded from the host bulk tool update (owner, 2026-12-16). They are upgraded only by hand after the event-shape probe passes; see [upgrading provider CLIs](docs/adapters/peer-cli-reference.md#upgrading-provider-clis).
- Design 08 is implemented except #796 E2/E4 (parked). Plan 10 keeps the conditions for resuming carried work on each issue.
- Open: #1278 (quota views mislead pool choice: PICK ignores caller pace ceilings, nested pool share, aged readings, reset-credit label; next release); #1258 (keyed HMAC for persisted probe path ids); #1259 (item 1 system markers, `_toml_literal`); #1267 (remaining CLI review items 6, 8-13); #1263 (oa/ga paid-API measurements await owner); #1212 (fingerprint can merge case-distinct executables); #1162 (agy `search_web` has no permission action); #1201 (agy ignores `AGY_CLI_DISABLE_AUTO_UPDATE` on `-p` launches; #1203 alerts on the staging file); #1042 (ag read-only probe cannot tell PeerHub's write deny from an ambient deny), with PR #1093 for its live NW evidence.
- Closed: #1272, #1268, #1209; #1236 residuals (owner decided: documented); #1199; #1213, #1233, #1237, #1206, #1140, #1147, #1154, #1131, #1145, #1183; #877 is closed and #1196 recorded the owner-accepted dispositions.

## Next (ordered)

1. Rerun `ag.read_only_tools` for the remaining agy executables (NW and Engram hosts; PkgDev host passed): policy 12 shipped in v0.47.9.
2. Fix #1278 (pace ceiling for PICK/USABLE, effective share first, aged-row refresh hint, reset-credit label); coordinate the global agy with NW.
3. Finish the plan review, then run the refactor, performance and monitor waves.
4. Redesign or park #1042; gather live NW evidence for #1093.
5. Parked, each with a trigger: #843 and #681 (NW live), #812 (pool mappings once deltas accrue), the #676 umbrella, #551 and #504. W8 needs W2-W4 and an authorized E10 host-pact activation. W9 depends on the named Engram receiver and the G3 consumer/operator trust root; see the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
