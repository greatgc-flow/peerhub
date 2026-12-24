# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md. Keep this file at most 30 lines (`test_now_handoff_contract`).

Updated: 2026-12-25

## State

- Released [v0.47.17](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.17) on 2026-12-23 via #1348 and release-prep #1350 (PyPI run 51336553235): Git forms and a launch advisory for read-only peers (#997 point 2), no transcript files from the cc quota probe (#1344), searches with a capital O and one rule for warnings (#1342), longer probe limits in the maintainer tools (#1333), observed cc 2.1.357, codex 0.180.0 and agy 1.6.3 (#1346).
- Earlier releases (v0.47.1 to v0.47.16): see [CHANGELOG.md](CHANGELOG.md). v0.47.9 policy 12 needs a new `ag.read_only_tools` PASS per agy executable (PkgDev host: agy 1.6.3 has one).
- Venvs: each host moves from 0.47.16 to 0.47.17 when it has no running ask or open monitor. Host cc 2.1.357, codex 0.180.0; agy replaced itself with 1.6.3 on 2026-12-23.
- The event-shape probe passed for cc 2.1.357, codex 0.180.0 and agy 1.6.3 (2026-12-23), and all cc, cx and ag profiles answered on them; they are the packaged observed versions of 0.47.17. One writable ask on codex 0.180.0 passed. The ag bypass check is measured on 1.6.3. Live checks run in PkgDev, not via NW (owner, 2026-12-20).
- Provider CLIs are excluded from the host bulk tool update (owner, 2026-12-16). For npm CLIs, stage the candidate and run the event-shape probe before upgrading by hand. Update agy in place by hand, then run its read-only tool check followed by the event-shape probe. [Upgrade procedure](docs/adapters/peer-cli-reference.md#upgrading-provider-clis)
- On main for the next version: lessons for shared hosts and delegation, hints for a unique subcommand name, retired profiles are named (#1334, #1335, #1339), a short `update --plan` text (#1349), a guide for moving to one store per project and the last record and a hidden store in `diag health` (#1352, #1353, part of #1341, which stays open for the move on the maintainer's host), `ag --web` says it searches but cannot open a page (#1354), a recorded live check of the exclusive writable folder (#1355), the cc gate refuses a `git mv` through a link (#1356), a reply file that cannot be written names a code (#1357), and `ask cc --writable --read-dir` on Windows with Claude Code 2.1.357 or newer (#1358, #997 point 1; [limits](docs/adapters/cc.md#read-only-input-folder)) with an outside-path warning that names it (#1359).
- Design 08 is implemented except #796 E2/E4 (parked). Plan 10 keeps the conditions for resuming carried work on each issue.
- Open part of #1295: part 1 (cost of resuming a session) is released. #681: `ask --deliver-followups` (opt-in) is in; live checks done for cc (12-23), cx and ag (12-25), one run per peer and mode ([limits](docs/design/followup-delivery-2026-12-22.md#what-is-not-known)).
- Closed as low value or vendor-bound, with the reason and the trigger to reopen on each issue: #1258, #1263, #1259, #1218, #1201, #1042, #1067, #504, PRs #1093 and #1227. #1236 residuals: the owner decided to document them. The Low-integrity host check (#1213) is closed; its measured spike result is on the issue.

## Next (ordered)

1. By 2027-02-03, check reports on the lessons from #1334, #1335 and #1339 and the open parts of #1279, #1289 and #1291. Keep the question open after one report of a collision or missing start gap, and reopen the proposal after two. If no reports arrive, record the effect as unmeasured. Move the maintainer's host to one store per project (see State), not before the end of December. #1285 (temp-directory reaper) waits for the owner's decision.
2. Before a host uses read-only ag, run the `ag.read_only_tools` probe if its agy executable, of whatever version, has no saved, evidence-backed PASS under the current probe policy.
3. Parked, each with a trigger: #843 (NW live), #812 (pool mappings once deltas accrue), the #676 umbrella, #551 and #504. W8 needs W2-W4 and an authorized E10 host-pact activation. W9 depends on the named Engram receiver and the G3 consumer/operator trust root; see the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
