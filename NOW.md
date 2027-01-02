# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md. Keep this file at most 30 lines (`test_now_handoff_contract`). To work from a clone, set up with [CONTRIBUTING.md](CONTRIBUTING.md#development-setup) and read your role through [AGENTS.md](AGENTS.md#lane-rules).

Updated: 2027-01-02

## State

- [v0.47.31](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.31) keeps asks and monitor frames moving during a slow quota reading, stores why a reading failed, shares one retry rule (#1482, #1483), shows exact retry times (#1468) and the lead cache cue (#1295), names the cause of more ask errors (#1438, #1475) and binds the release sign-off to one candidate (#1476). See [CHANGELOG.md](CHANGELOG.md).
- Upgrade each venv when it has no running ask or open monitor. Keep provider CLIs out of bulk updates and [probe event shapes before adopting a version](docs/adapters/peer-cli-reference.md#upgrading-provider-clis).
- Open after 0.47.31: scratch checks of the Claude probe (#1484), native POSIX and other Windows launchers (#1459), and the PICK and profile questions of #1478.
- Open limits: large read-only folders (#1366), stopping a writable turn by stopping only the ask (#1362) and Windows program lookup (#1472).
- Status-line follow-ups include `--format`, `install --project`, width padding, and the open points in the [design](docs/design/statusline-2026-12-25.md).

## Next (ordered)

1. #1485: prepare the version in the last change PR, as 0.47.31 did, so that the Windows shards run once. Then decide what remains of the design.
2. #1478: decide how PICK compares pools of different sizes, and check which ag profiles the account can use.
3. #1470: match `result RUN-ID` by owner before session.
4. #1472: use one program lookup for Windows. Write it against `main`.
5. #987: the cx delete limits are documented. The delete work remains open.
6. By 2027-02-03, check reports on #1334, #1335, #1339 and the open parts of #1279, #1289 and #1291. Keep the question open after one reported collision or missing start gap, reopen the proposal after two, and record the effect as unmeasured if none.
7. Move to one store per project (#1341). Resolve temp marks and removal (#1375, #1285) after the Windows restart trial. `peerhub temp` currently lists candidates.
8. Before using read-only ag, run `ag.read_only_tools` if that agy executable has no evidence-backed PASS under the current probe policy.
9. Parked: #843 needs NW live, #551 gap 2 needs paid API spend, W8 needs W2-W4 and authorized E10 activation, and W9 needs its receiver and the G3 trust root. Design 08 is implemented except #796 E2/E4. See the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
