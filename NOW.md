# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md. Keep this file at most 30 lines (`test_now_handoff_contract`). To work from a clone, set up with [CONTRIBUTING.md](CONTRIBUTING.md#development-setup) and read your role through [AGENTS.md](AGENTS.md#lane-rules).

Updated: 2027-01-02

## State

- [v0.47.32](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.32) binds detached run receipts to their reserved invocation and submitted prompt (#1470), checks Windows Codex workspaces through the system command interpreter (#1472), and applies one deadline to Claude account discovery and auth attempts while retaining scratch and blocking launcher reuse if exit is unconfirmed (#1484, #1459). See [CHANGELOG.md](CHANGELOG.md).
- Upgrade each venv when it has no running ask or open monitor. Keep provider CLIs out of bulk updates and [probe event shapes before adopting a version](docs/adapters/peer-cli-reference.md#upgrading-provider-clis).
- #1470 still needs owner precedence, attempt attribution and supersession diagnosis. #1472 still needs general Windows program lookup and fixture Git hardening. #1484 still needs scratch allocation, identity and removal checks. #1459 still needs native POSIX and additional Windows launcher qualification.
- Open limits: large read-only folders (#1366) and stopping a writable turn by stopping only the ask (#1362).
- Status-line follow-ups include `--format`, `install --project`, width padding, and the open points in the [design](docs/design/statusline-2026-12-25.md).

## Next (ordered)

1. Resolve detached-run owner precedence, attempt attribution and supersession diagnosis.
2. Add general Windows program lookup and harden fixture Git.
3. Finish Claude scratch allocation, identity and removal checks, then qualify native POSIX and additional Windows launchers.
4. #1485: Prepare versions in change PRs and reuse verified same-tree CI evidence when eligible.
5. #1478: decide how PICK compares pools of different sizes, and check which ag profiles the account can use.
6. #987: the cx delete limits are documented. The delete work remains open.
7. By 2027-02-03, check reports on #1334, #1335, #1339 and the open parts of #1279, #1289 and #1291. Keep the question open after one reported collision or missing start gap, reopen the proposal after two, and record the effect as unmeasured if none.
8. Move to one store per project (#1341). Resolve temp marks and removal (#1375, #1285) after the Windows restart trial. `peerhub temp` currently lists candidates.
9. Before using read-only ag, run `ag.read_only_tools` if that agy executable has no evidence-backed PASS under the current probe policy.
10. Parked: #843 needs NW live, #551 gap 2 needs paid API spend, W8 needs W2-W4 and authorized E10 activation, and W9 needs its receiver and the G3 trust root. Design 08 is implemented except #796 E2/E4. See the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
