# Now

Read this first for current state and next steps. Release history is in CHANGELOG.md. Keep this file at most 30 lines (`test_now_handoff_contract`). To work from a clone, set up with [CONTRIBUTING.md](CONTRIBUTING.md#development-setup) and read your role through [AGENTS.md](AGENTS.md#lane-rules).

Updated: 2027-01-01

## State

- [v0.47.30](https://github.com/greatgc-flow/peerhub/releases/tag/v0.47.30) delivers complete cx replies after sub-agent activity (#1469), shows the stored cause of a held ask for caller-checked result lookups (#1471), and gives the Claude quota probe an isolated system-temp fallback when it cannot use the caller's temp (#1480). See [CHANGELOG.md](CHANGELOG.md).
- Upgrade each venv when it has no running ask or open monitor. Keep provider CLIs out of bulk updates and [probe event shapes before adopting a version](docs/adapters/peer-cli-reference.md#upgrading-provider-clis).
- Claude quota timeouts (`claude_usage_timeout`) come and go, cause unknown: store the failure phase (#1482), one retry rule for all callers (#1483), scratch checks (#1484). Native POSIX process groups, other live Windows launcher variants, and one deadline across both auth attempts remain open (#1459).
- Open limits: large read-only folders (#1366), stopping a writable turn by stopping only the ask (#1362), Windows program lookup (#1472), unnamed cx activity when only a start event was seen (#1475), and changelog tests under default xdist scheduling (#1476). Run `pre-pr` without xdist or with `--dist=loadfile`.
- Status-line follow-ups include `--format`, `install --project`, width padding, and the open points in the [design](docs/design/statusline-2026-12-25.md).

## Next (ordered)

1. #1482, then #1483: a failed cc reading stays in `diag --plan` until a cc ask or `peerhub observation refresh --peers cc`. #1485: run the Windows shards once per release.
2. #1478: accept the ag refusal envelope as `invalid_model`, report missing credit information plainly, and decide how PICK compares pools of different sizes. #1468: name the exact PACE crossing and keep the ceiling condition.
3. #1470: match `result RUN-ID` by owner before session.
4. #1472: use one program lookup for Windows. Write it against `main`.
5. #987: document the measured cx delete limits. The delete work remains open.
6. #1295 part 2: show the cc lead cache line in `diag --plan` and the monitor, with compaction guidance in `docs/roles/lead.md` ([design](docs/design/cache-aware-resume-2026-12-22.md)).
7. By 2027-02-03, check reports on #1334, #1335, #1339 and the open parts of #1279, #1289 and #1291. Keep the question open after one reported collision or missing start gap, reopen the proposal after two, and record the effect as unmeasured if none.
8. Move to one store per project (#1341). Resolve temp marks and removal (#1375, #1285) after the Windows restart trial. `peerhub temp` currently lists candidates.
9. Before using read-only ag, run `ag.read_only_tools` if that agy executable has no evidence-backed PASS under the current probe policy.
10. Parked: #843 needs NW live, #551 gap 2 needs paid API spend, W8 needs W2-W4 and authorized E10 activation, and W9 needs its receiver and the G3 trust root. Design 08 is implemented except #796 E2/E4. See the [conditional register](docs/design/roadmap-2026-12/appendix-conditional.md).
