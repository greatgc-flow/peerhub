Read NOW.md first for the current state and next steps; recent flow is the top of CHANGELOG.md.

# Working in PeerHub

Start with [README.md](README.md) for commands and the doc map, and
[CONTRIBUTING.md](CONTRIBUTING.md) for maintainer and release guidance.

- Follow [local verification](CONTRIBUTING.md#development-setup) and the
  [NOW.md handoff instructions](NOW.md). Apply the [PR gates](CONTRIBUTING.md#releasing) before merge.
  Live tests require explicit opt-in.
- In the cx Windows sandbox, tests that use `tmp_path` cannot run (pytest creates owner-only temp directories, also with `--basetemp`; measured 2026-11-14 on Python 3.15): run the other targeted tests, report `tmp_path` tests as NOT RUN for the lead, and never add shims or temp folders to the repo.
- For shared stores, export a unique `PEERHUB_OWNER` per lead session, a readable `PEERHUB_LEAD`, and `PEERHUB_BATCH_ID`/`PEERHUB_BATCH_TASK` for lanes. See `peerhub explain caller-ownership`.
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

Peer tool limits:

- cx: read-only shell commands (`rg`, `Get-Content`, `git diff/log/show/status`) and `python -m pytest <paths> -q -p no:cacheprovider` are fine; no network in read-only asks.
- ag: read files with your file reader (no shell fallbacks); the only shell command is `python -m pytest <paths> -q -p no:cacheprovider`; every file you need is inside your `-w`.
