# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md. Keep this file at most 30 lines (`test_now_handoff_contract`).

Updated: 2026-12-23

## State

- Released [v0.47.14](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.14) on 2026-12-23 via release-prep #1313 (PyPI run 51138521583): packaged profiles repinned by measured quality and cost, two ag profiles retired (#1300); cx turns accept no approval requests (#1307); every message of a long cx reply is kept; layered model rates and value PICK (#1294, #1296); monitor field catalog and peer feature matrix, both checked against the code.
- Earlier releases (v0.47.1 to v0.47.13): see [CHANGELOG.md](CHANGELOG.md). v0.47.9 policy 12 needs a new `ag.read_only_tools` PASS per agy executable (PkgDev host agy 1.6.1 has one).
- Venvs: PkgDev host on 0.47.14. The other hosts upgrade when they have no running ask. Host cc 2.1.354, codex 0.179.0, agy 1.6.1.
- Before 0.47.14 the event-shape probe passed for cc 2.1.354; cx and ag have the versions that passed before 0.47.13. Live checks run in PkgDev, not via NW (owner, 2026-12-20).
- Provider CLIs are excluded from the host bulk tool update (owner, 2026-12-16). They are upgraded only by hand after the event-shape probe passes; see [upgrading provider CLIs](docs/adapters/peer-cli-reference.md#upgrading-provider-clis).
- Design 08 is implemented except #796 E2/E4 (parked). Plan 10 keeps the conditions for resuming carried work on each issue.
- Merged for 0.47.15: #1298 (read-only baseline on a busy host), #1287 (lessons stamped at the release), #1299 (plan and monitor speed on a long quota history), #1301 (one writable folder for cx on Windows).
- In work: cc usage counted per ask, #1283 (retry time for blocked pools), #1295 (cache-aware resume estimate), #1314 (session sample order), #681 (follow-up delivery, opt-in only; the owner decides on the merge).
- Known defects in 0.47.14: #1308 (after an ask that failed before launch, the next one on its stream runs the older prompt), #1311 (`diag permissions` calls cx safe in the unelevated sandbox), #1314 (the default monitor snapshot samples sessions in name order). #1308 and #1311 are next.
- Closed: #1272, #1268, #1209; closed as low ROI or vendor-bound with reopen triggers (#1288): #1258, #1263, #1259, #1218, #1201, #1042, #1067, #504, PRs #1093 and #1227; #1236 residuals (owner decided: documented); #1199; #1213, #1233, #1237, #1206, #1140, #1147, #1154, #1131, #1145, #1183; #877 is closed and #1196 recorded the owner-accepted dispositions.

## Next (ordered)

1. Fix the two known defects that nobody works on yet (State above).
2. #1278 (one pace ceiling and one effective share in all views), the rest of #1286 (structural checks instead of sentence pins), #1304 (name the delivery folder in the prompt), then #1284 (impact-based test selection). #1285 (temp-directory reaper) waits for the owner's decision.
3. Rerun `ag.read_only_tools` for the remaining agy executables (NW and Engram hosts).
4. Parked, each with a trigger: #843 (NW live), #812 (pool mappings once deltas accrue), the #676 umbrella, #551 and #504. W8 needs W2-W4 and an authorized E10 host-pact activation. W9 depends on the named Engram receiver and the G3 consumer/operator trust root; see the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
