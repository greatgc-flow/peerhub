Read NOW.md first for the current state and next steps; recent flow is the top of CHANGELOG.md.

# Working in PeerHub

Use [CONTRIBUTING.md](CONTRIBUTING.md) for [local pre-PR checks](CONTRIBUTING.md#local-pre-pr-checks-and-close-out),
[setup](CONTRIBUTING.md#development-setup) and [PR gates](CONTRIBUTING.md#releasing) only when your task needs them.
Live tests require explicit opt-in.
New to the CLI? Start with [README.md](README.md).

- Before using a shared store, follow `peerhub explain caller-ownership`.
- Use LF for new and edited text; preserve the frozen CSV exceptions in
  `.gitattributes`.
- After any edit under `docs/m1_spec`, run
  `python docs/m1_spec/tools/seal_package.py` and include the regenerated seal.
- Register new M2/M3 extension modules in the appropriate module lists in
  `tests/continuity/test_m2_m3_exit_gates.py`. Register module classification and
  permitted imports in `tests/communication/architecture/test_arch_extension_graph.py`;
  keep both gates consistent with the extension boundaries.

## Lane rules (every AI lane reads these; prompts carry only the task)

Keep secrets, credentials and personal data out of files, commits, issues and replies.

Your role file (the brief names it; read only that one):

- implementer (writable worktree): [docs/roles/implementer.md](docs/roles/implementer.md)
- reviewer (read-only review, vote, consult, fact-finding): [docs/roles/reviewer.md](docs/roles/reviewer.md)

- lead/orchestrator (no role file): [sync before work](docs/collaboration.md#sync-before-work), [reviews and votes](docs/collaboration.md#reviews-and-votes), [PR gates](CONTRIBUTING.md#releasing). Before dispatch, check the issue's comments and merged PRs; keep `NOW.md` at most 30 lines (CI pin).

- Read-only asks (reviews, votes, fact-finding) take `-w` on a Git-free export of the files under review, never a linked worktree or live checkout; see [read-only reviews](docs/permissions.md#read-only-reviews-of-a-checkout).

- Use your own stream name per lane (for example `peer:cx:laneXX-task`), never the shared `peer:cx:chat`: a stranded earlier ask there blocks new asks (`ask_blocked_uncertain`).
- Orchestrators and subagents send one final report, not interim hand-backs.

Peer tool limits:

- cx: follow the [Windows sandbox workflow](docs/adapters/cx.md#windows-sandbox-workflow); report `tmp_path` tests as NOT RUN and never add test shims or temp folders to the repo. Read workspace files and run the read/test commands authorized for this ask. Use `git status` and the named `python -m pytest` node within the workspace. Run `python -m pyright` only when granted. Use web tools only with the [web grant](docs/permissions.md#web-access) and report any unavailable operation.
- ag: edit files and use the file reader in authorized roots, including trusted `--add-dir` roots. ag cannot run shell commands (pytest, git) unless the brief grants them; a denied command ends as `ask_denied_empty`. Brief ag for edits only and run tests via cx or the lead.
- cc: read only inside `-w` and the ask's `--add-dir` roots; `gh` read works as granted in [docs/permissions.md](docs/permissions.md#capability-policy-one-for-every-peer).
