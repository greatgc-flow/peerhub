Leads read NOW.md first for current state and next steps. Recent flow is at the top of CHANGELOG.md. Implementer and reviewer peers skip NOW.md unless the brief names it.

# Working in PeerHub

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup and PR gates, and [README.md](README.md) for CLI setup. Live tests require explicit opt-in.

- Before using a shared store, follow `peerhub explain caller-ownership`.
- Use LF for edits and preserve the frozen CSV exceptions in `.gitattributes`.
- After any edit under `docs/m1_spec`, run
  `python docs/m1_spec/tools/seal_package.py` and include the regenerated seal.
- Register new M2/M3 extension modules in `tests/continuity/test_m2_m3_exit_gates.py` and their classification and
  imports in `tests/communication/architecture/test_arch_extension_graph.py`. Keep the gates consistent.

## Lane rules

Keep secrets, credentials and personal data out of files, commits, issues and replies.

Read only your role file. Peer briefs name the role.

- implementer (writable worktree): [docs/roles/implementer.md](docs/roles/implementer.md)
- reviewer (read-only): [docs/roles/reviewer.md](docs/roles/reviewer.md)
- lead/orchestrator: [docs/roles/lead.md](docs/roles/lead.md)

- Point read-only asks at a [Git-free export](docs/permissions.md#read-only-reviews-of-a-checkout) via `-w`.
- Writable cc uses `--setting-sources user`. Read-only cc excludes user, project and local settings (`--setting-sources=` or restricted mode). When enabled, `cc.disable_claude_mds` suppresses `CLAUDE.md` on cc turns. Read-only ag uses `inheritCustomizations: false`. Supply batch `role_file`, or name the role in the brief and include its file in the export or worktree.

- Give each lane its own stream (e.g. `peer:cx:laneXX-task`). A stranded ask on `peer:cx:chat` blocks its reuse (`ask_blocked_uncertain`).
- Orchestrators and subagents send one final hand-back.

Peer tool limits:

- cx: follow the [Windows sandbox workflow](docs/adapters/cx.md#windows-sandbox-workflow). In a writable lane with an eligible `PEERHUB_TEST_SCRATCH` grant, pytest selects and cleans its own base directory. Without an eligible grant, run `tmp_path` tests with `--basetemp` in a disposable child of the granted writable folder and remove the child afterward. Report only nodes still blocked by scratch access or placement as NOT RUN for that reason. Keep test shims out of the repo. Use authorized workspace reads, `git status` and named `python -m pytest` nodes. Skip `gh`: the default sandbox has [no usable network](docs/permissions.md#cx-codex) for it. Run `python -m pyright` and use [web tools](docs/permissions.md#web-access) only with their grants. Report unavailable operations.
- ag: read granted roots and edit when writable. PeerHub grants `rg`, Git display and `python -I -B -m pytest`, plus `python -I -B -m pyright` and relative Python scripts when writable. Skip `gh`. Follow edit-only guidance when the brief calls for it.
- cc: read only inside `-w` and the ask's `--add-dir` roots; `gh` read works as granted in [docs/permissions.md](docs/permissions.md#capability-policy-one-for-every-peer).
