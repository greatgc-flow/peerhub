# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md. Keep this file at most 30 lines (`test_now_handoff_contract`).

Updated: 2026-12-30

## State

- Released [v0.47.28](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.28) on 2026-12-30 via release-prep #1458 (PyPI run 52705293239). The [status line](docs/statusline.md) shows quota without an open monitor, and the isolated Claude quota probe skips project start hooks (#1457). Earlier releases are in [CHANGELOG.md](CHANGELOG.md).
- Venvs: each host moves to 0.47.28 when it has no running ask or open monitor. Event-shape probe on 2026-12-29: codex 0.180.0 PASS, ag 1.6.5 PASS (read-only probe too; the ag bypass check is measured up to 1.6.4); cc 2.1.358 PASS on 2026-12-28, not repeated.
- Provider CLIs are excluded from the host bulk tool update (owner, 2026-12-16). Probe event shapes before adopting a new version: [upgrade procedure](docs/adapters/peer-cli-reference.md#upgrading-provider-clis).
- Open limits: a big folder is still refused (#1366). Killing only the ask does not stop a writable turn (#1362).
- Open issues: temp marks and removal (#1375, #1285), the delete half of #987, one store per project on the maintainer's host (#1341), the rest of #1295 (part 1 is released), and #1459 for Claude probe coverage still NOT RUN on native POSIX process groups and other live Windows launcher variants.
- Status-line follow-ups include `--format`, `install --project`, width padding, and the open points in the [design](docs/design/statusline-2026-12-25.md).

## Next (ordered)

1. #987: the documents-only PR for the measured cx delete limits. The delete half is not built, so the issue stays open.
2. #1295 part 2: the cc lead cache line in `diag --plan` and the monitor, with compaction guidance in `docs/roles/lead.md` ([design](docs/design/cache-aware-resume-2026-12-22.md), PR 2).
3. By 2027-02-03, check reports on the lessons from #1334, #1335 and #1339 and the open parts of #1279, #1289 and #1291. Keep the question open after one report of a collision or missing start gap, and reopen the proposal after two. If no reports arrive, record the effect as unmeasured. Move the maintainer's host to one store per project (#1341), not before the end of December. Removing leftover temp folders (#1375) waits for a Windows restart trial; `peerhub temp` only lists them.
4. Before a host uses read-only ag, run the `ag.read_only_tools` probe if its agy executable, of whatever version, has no saved, evidence-backed PASS under the current probe policy (13 since 0.47.22). It replaces the PASS that older PeerHub versions on the same config home use.
5. Parked, each with a trigger: #843 (NW live) and #551 gap 2 (no paid API spend for now). W8 needs W2-W4 and an authorized E10 host-pact activation. W9 depends on the named Engram receiver and the G3 consumer/operator trust root; see the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md). Design 08 is implemented except #796 E2/E4 (parked); plan 10 keeps the conditions for resuming carried work on each issue.
