# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md. Keep this file at most 30 lines (`test_now_handoff_contract`).

Updated: 2026-12-23

## State

- Released [v0.47.15](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.15) on 2026-12-23 via release-prep #1327 (PyPI run 51223477362): an ask runs only its own prompt (#1308); cx sandbox mode on Windows (#1311) and one writable folder for cx there (#1301); faster plan and monitor on a long quota history (#1299); newest sessions in the monitor (#1314); retry time for blocked pools (#1283); cc usage counted per ask (#1319).
- Earlier releases (v0.47.1 to v0.47.14): see [CHANGELOG.md](CHANGELOG.md). v0.47.9 policy 12 needs a new `ag.read_only_tools` PASS per agy executable (PkgDev host agy 1.6.1 has one).
- Venvs: PkgDev host on 0.47.15. The other hosts upgrade when they have no running ask. Host cc 2.1.354, codex 0.179.0, agy 1.6.1.
- Before 0.47.14 the event-shape probe passed for cc 2.1.354; cx and ag have the versions that passed before 0.47.13. Live checks run in PkgDev, not via NW (owner, 2026-12-20).
- Provider CLIs are excluded from the host bulk tool update (owner, 2026-12-16). They are upgraded only by hand after the event-shape probe passes; see [upgrading provider CLIs](docs/adapters/peer-cli-reference.md#upgrading-provider-clis).
- Design 08 is implemented except #796 E2/E4 (parked). Plan 10 keeps the conditions for resuming carried work on each issue.
- Merged for 0.47.16: #1278 (one usable share and one action in every quota view), #1286 (shipped texts are checked by structure; one golden per lesson), #1267 and #1328 (unknown IDs, busy stores and refusals say what happened; receipt facts), class statistics read only their class (#1331), the dry run of an ask answers as the ask would (#1325).
- Open part of #1295: part 1 (cost of resuming a session) is released.
- #681: `ask --deliver-followups` (opt-in) is in; live check for cc only, cx and ag are open.
- Known defect in 0.47.15, fixed on main: `update --plan` can call a store that is being written corrupt; run it again (#1328).
- Closed: #1288, #1284 (measured: selecting tests saves about 2 minutes of a 9 minute CI run), #1046, #1272, #1268, #1209; closed as low ROI or vendor-bound with reopen triggers (#1288): #1258, #1263, #1259, #1218, #1201, #1042, #1067, #504, PRs #1093 and #1227; #1236 residuals (owner decided: documented); #1199; #1213, #1233, #1237, #1206, #1140, #1147, #1154, #1131, #1145, #1183; #877 is closed and #1196 recorded the owner-accepted dispositions.

## Next (ordered)

1. Git forms and an advisory for read-only peers (#997 point 2, design scored 93), then probe limits (#1333), lessons (#1334) and the open parts of #1289. #1285 (temp-directory reaper) waits for the owner's decision.
2. Rerun `ag.read_only_tools` for the remaining agy executables (NW and Engram hosts).
3. Parked, each with a trigger: #843 (NW live), #812 (pool mappings once deltas accrue), the #676 umbrella, #551 and #504. W8 needs W2-W4 and an authorized E10 host-pact activation. W9 depends on the named Engram receiver and the G3 consumer/operator trust root; see the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
