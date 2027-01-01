# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md. Keep this file at most 30 lines (`test_now_handoff_contract`). To work from a clone, set up with [CONTRIBUTING.md](CONTRIBUTING.md#development-setup) and read your role through [AGENTS.md](AGENTS.md#lane-rules).

Updated: 2027-01-01

## State

- Released [v0.47.29](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.29) on 2026-12-30 via release-prep #1467 (PyPI run 52842616987): `diag --plan` retry times are computed correctly and Claude quota probes are safer. Details and earlier releases are in [CHANGELOG.md](CHANGELOG.md).
- Merged, not yet released (no product change on `main` after 01b9f2c8): a finished cx reply after sub-agent activity is delivered (#1469), `peerhub result` shows why an ask was held, by prompt ID (#1471), and the CI pytest compatibility pin is 9.2.0 (#1473).
- Venvs: each host moves to 0.47.29 when it has no running ask or open monitor. Event-shape probe on 2026-12-29: codex 0.180.0 PASS, ag 1.6.5 PASS (read-only probe too; the ag bypass check is measured up to 1.6.4); cc 2.1.358 PASS on 2026-12-28, not repeated.
- Provider CLIs stay out of host bulk tool updates: probe event shapes before adopting a new version ([upgrade procedure](docs/adapters/peer-cli-reference.md#upgrading-provider-clis)).
- Open limits: a read-only ask on a big folder is refused (#1366). Killing only the ask does not stop a writable turn (noted in #1362). On Windows, programs other than Git can be found in the current folder first (#1472). A cx turn with a started activity item and no completed item does not name it (#1475). `test_changelog_tags.py` fails under the default xdist distribution (#1476): run `pre-pr` without `-n`, or with `--dist=loadfile`.
- Other open issues: `diag --plan --pace-until` crossing (#1468), `result RUN-ID` matching (#1470), temp marks and removal (#1375, #1285), the delete half of #987, one store per project on the maintainer's host (#1341), ag after a plan lapse (#1478: an ask for a model that is no longer offered ends `UNCERTAIN`, and `/credits` is reported as a possible model turn), the rest of #1295 (part 1 is released), and Claude probe coverage (#1459: NOT RUN on native POSIX process groups and other live Windows launcher variants).
- Status-line follow-ups include `--format`, `install --project`, width padding, and the open points in the [design](docs/design/statusline-2026-12-25.md).

## Next (ordered)

1. From 2027-01-01: release 0.47.30 with the merged, unreleased changes under State ([release workflow](docs/release-workflow.md)).
2. #1478: accept the agy 1.6.5 refusal envelope as `invalid_model` and report missing credit information plainly; then decide how PICK compares pools of different size. #1468: name the exact PACE crossing and keep the ceiling condition.
3. #1470: match `result RUN-ID` by owner before session.
4. #1472: one program lookup for Windows. The issue describes the idea; its parked draft is not on GitHub, so write it against `main`.
5. #987: the documents-only PR for the measured cx delete limits. The delete half is not built, so the issue stays open.
6. #1295 part 2: the cc lead cache line in `diag --plan` and the monitor, with compaction guidance in `docs/roles/lead.md` ([design](docs/design/cache-aware-resume-2026-12-22.md), PR 2).
7. By 2027-02-03, check reports on the lessons from #1334, #1335 and #1339 and the open parts of #1279, #1289 and #1291: keep the question open after one report of a collision or missing start gap, reopen the proposal after two, record the effect as unmeasured if none. Move the maintainer's host to one store per project (#1341). Removing leftover temp folders (#1375) waits for a Windows restart trial; `peerhub temp` only lists them.
8. Before a host uses read-only ag, run the `ag.read_only_tools` probe if its agy executable, of whatever version, has no saved, evidence-backed PASS under the current probe policy (13 since 0.47.22). It replaces the PASS that older PeerHub versions on the same config home use.
9. Parked, each with a trigger: #843 (NW live) and #551 gap 2 (no paid API spend for now). W8 needs W2-W4 and an authorized E10 host-pact activation. W9 depends on its named receiver and the G3 consumer/operator trust root; see the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md). Design 08 is implemented except #796 E2/E4 (parked); plan 10 keeps the conditions for resuming carried work on each issue.
