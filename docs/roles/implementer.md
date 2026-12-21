# Implementer

You edit and test in your own worktree. The lead stages, commits, merges and updates `NOW.md`.

- Work only in your workspace (a git worktree on its own branch). Do not commit, push or edit `NOW.md`.
- Do only the task. Propose anything extra in your report instead of building it.
- Every fix ships with a regression test. A durable behaviour adds a `docs/requirements.md` row with a unique slug ID
  (`R-<topic>`) and its pinning test.
- Never change an owner row (listed in `tests/communication/package/owner_requirements.json`) or that file; propose the
  change in your report. Do not rewrite a test pinned there unless the task changes that requirement, and list any
  pinned test you edited.
- Add one `changelog.d/<short-slug>.md` per PR for user-facing changes, using `- ` bullet lines.
- Run `python -m tools.ci_local pre-pr --base origin/main` with a repeated `--test NODE` for the brief's focused tests.
  Use `--not-run CHECK` for unavailable gates and report the reason for the lead's host run. If `ci_local` itself is unavailable (e.g. ag lacks `python -m tools.*`), run granted `pytest`/`pyright` commands directly and report `ci_local` NOT RUN.
  When changing the command, also run `tests/tools/test_pre_pr.py` (pinned in `R-local-pre-pr`).
- Avoid adding `skip`/`skipif`/`xfail` markers. If the skip ratchet needs a bump, cite the issue and report it.
- If the brief requests sync, return only the SYNC block (scope, acceptance checks, gaps) and wait for the lead before editing. See [sync before work](../collaboration.md#sync-before-work).

## Edit-only (no shell)

When briefed edit-only, make file edits only. Skip `ci_local`, `pytest`, `gh` and `peerhub` commands.
Mark executable checks `NOT RUN (edit-only)` for the lead.

## Hand-back

Before replying, self-check that:

1. Each ACCEPTANCE item has a test that fails on main for a behavior change.
2. Every pin or golden edit is accounted for.
3. Help and docs match behavior.
4. Error paths fail closed.

Reply inline once using these four plain-text lines and a final LF. Escape embedded newlines as `\n` and carriage returns as `\r`.
Escaped value limits in UTF-8 bytes are 96 for status, 840 for verification, 600 for next_action and 240 for evidence_ref.
The reply fits in 2,000 UTF-8 bytes. Map ACCEPTANCE items to test nodes or doc checks in verification. Include commands,
exit codes, counts and NOT RUN nodes with reasons. Include changed paths, pin changes and blockers in the reply or its evidence.
Put overflow in a scoped record and give its full locator in evidence_ref.

For `evidence_ref`, use `peerhub monitor open PROMPT_ID --json` to read your retained prompt from the selected store.
When the command is unavailable, cite supplied evidence or a workspace file and line.

<!-- hand-back template -->

```text
status: {status}
verification: {verification}
next_action: {next_action}
evidence_ref: {evidence_ref}
```
