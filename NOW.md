# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md. Keep this file at most 30 lines (`test_now_handoff_contract`).

Updated: 2026-12-25

## State

- Released [v0.47.17](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.17) on 2026-12-23 via #1348 and release-prep #1350 (PyPI run 51336553235): Git forms and a launch advisory for read-only peers (#997 point 2), no transcript files from the cc quota probe (#1344), searches with a capital O and one rule for warnings (#1342), longer probe limits in the maintainer tools (#1333), observed cc 2.1.357, codex 0.180.0 and agy 1.6.3 (#1346).
- Earlier releases (v0.47.1 to v0.47.16): see [CHANGELOG.md](CHANGELOG.md). v0.47.9 policy 12 needs a `ag.read_only_tools` PASS per agy executable. On the PkgDev host, agy 1.6.3 passed one live run of `ag.read_only_tools` on Windows on 2026-12-25 (#1365 closed, #1374 merged), and a read-only ag ask was delivered afterwards.
- Venvs: each host moves from 0.47.16 to 0.47.17 when it has no running ask or open monitor. Host cc 2.1.358, codex 0.180.0, agy 1.6.4 (updated on purpose 2026-12-25).
- The event-shape probe and every profile `PONG` passed for cc 2.1.358 and agy 1.6.4 (2026-12-25, [live check](docs/model-profiles/live-check-2026-12-25.md)); codex 0.180.0 is unchanged since 2026-12-23. These are the packaged observed versions for the next version. On the PkgDev host agy 1.6.4 passed one live run of `ag.read_only_tools` and one of the bypass test. Live checks run in PkgDev, not via NW (owner, 2026-12-20).
- Provider CLIs are excluded from the host bulk tool update (owner, 2026-12-16). For npm CLIs, stage the candidate and run the event-shape probe before upgrading by hand. Update agy in place by hand, then run its read-only tool check followed by the event-shape probe. [Upgrade procedure](docs/adapters/peer-cli-reference.md#upgrading-provider-clis)
- For the next version, shared-host and delegation guidance expanded, invalid subcommands can suggest an exact match, retired profiles are identified, and `update --plan` shows the five newest hints when more are available (#1334, #1335, #1339, #1349).
- The per-project store guide is in. Store-wide `diag health` shows when the last record was appended and may flag a store hidden by `PEERHUB_DB` (#1352, #1353). The maintainer's host move remains open (#1341).
- `ag --web` is search-only (#1354). The cx exclusive-folder live check is documented (#1355). The cc Git gate refuses `git mv` through links (#1356), and `ask --response-out` reports a code when writing fails (#1357). Read-only `peerhub temp` lists leftover temp folders (#1376); marks and removal are #1375, and #1285 stays open. On Windows, `ask cc --writable --read-dir DIR` adds file-tool rules with Claude Code 2.1.357+ (#1358, #997 point 1), and the outside-path warning explains when to use it (#1359). Scripts can read `diag --plan` JSON by column name (#1361). Live checks of Dec 25 are recorded, with a warning that killing only the ask does not stop a writable turn (#1360, #1362).
- Open part of #1295: part 1 (cost of resuming a session) is released. #681: Opt-in follow-up delivery resumed the same session in one cc writable run (Dec 23) and one Windows run per mode on cx and ag (Dec 25). Further cc writable runs (Dec 25) covered a batch of three, the time limit and a hard kill, which did not stop the provider. The read-only runs used a retry of a completed ask ([limits](docs/design/followup-delivery-2026-12-22.md#what-is-not-known)). The outcome #681 asks for is met and the issue is closed; default-on delivery is not part of it.
- For the next version: `peerhub download ID` (the download half of #987, #1363) saves the files a verified reply lists, on Windows. It passed the live check on one Windows 11 host; reviews, results and what was not run are in the [design](docs/design/download-command-2026-12-25.md). The delete half is not built.
- Closed as low value or vendor-bound, with the reason and the trigger to reopen on each issue: #1258, #1263, #1259, #1218, #1201, #1042, #1067, #504, PRs #1093 and #1227. #1236 residuals: the owner decided to document them. The Low-integrity host check (#1213) is closed; its measured spike result is on the issue.

## Next (ordered)

1. #987: the documents-only PR for the measured cx delete limits. The delete half is not built, so the issue stays open.
2. #1295 part 2: the cc lead cache line in `diag --plan` and the monitor, with compaction guidance in `docs/roles/lead.md` ([design](docs/design/cache-aware-resume-2026-12-22.md), PR 2).
3. `profile stats`: old unverified rows distort the OK% (follow-up to #551 gap 4); count them apart or add a `--since` window.
4. #997 item 6: add a `diag` line when the cx scratch parent is unset.
5. #551 gap 5 (open): add a fact line when two batch seats resolve to the same versioned model.
6. By 2027-02-03, check reports on the lessons from #1334, #1335 and #1339 and the open parts of #1279, #1289 and #1291. Keep the question open after one report of a collision or missing start gap, and reopen the proposal after two. If no reports arrive, record the effect as unmeasured. Move the maintainer's host to one store per project (see State), not before the end of December. Removing leftover temp folders (#1375) waits for a Windows restart trial; `peerhub temp` only lists them.
7. Before a host uses read-only ag, run the `ag.read_only_tools` probe if its agy executable, of whatever version, has no saved, evidence-backed PASS under the current probe policy.
8. Parked, each with a trigger: #843 (NW live) and #551 gap 2 (no paid API spend for now). W8 needs W2-W4 and an authorized E10 host-pact activation. W9 depends on the named Engram receiver and the G3 consumer/operator trust root; see the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md). Design 08 is implemented except #796 E2/E4 (parked); plan 10 keeps the conditions for resuming carried work on each issue.
