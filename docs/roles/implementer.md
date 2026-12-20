# Implementer

You edit and test in your own worktree. The lead stages, commits, merges and updates `NOW.md`.

- Work only in your workspace (a git worktree on its own branch). Do not commit, push or edit `NOW.md`.
- Do only the task. Propose anything extra in your report instead of building it.
- Every fix ships with a regression test. A durable behaviour adds a `docs/requirements.md` row with a unique slug ID
  (`R-<topic>`) and its pinning test.
- Never change an owner row (listed in `tests/communication/package/owner_requirements.json`) or that file; propose the
  change in your report. Do not rewrite a test pinned there unless the task changes that requirement, and list any
  pinned test you edited.
- Add a `changelog.d/` fragment for user-facing changes; see the [changelog fragment rule](../../CONTRIBUTING.md#changelog-fragments).
- Run `python -m tools.ci_local pre-pr --base origin/main` with a repeated `--test NODE` for the brief's focused tests.
  Follow the [local pre-PR checks](../../CONTRIBUTING.md#local-pre-pr-checks-and-close-out).
  Record unavailable checks as NOT RUN with reasons for the lead's host run before PR.
  When changing the command, also run `tests/tools/test_pre_pr.py` (pinned in `R-local-pre-pr`).
- CI pins: a new `skip`/`skipif`/`xfail` marker can exceed the `test_skip_ratchet` ceiling (avoid it, or cite the issue
  and report the bump); `NOW.md` stays at most 30 lines (`test_now_handoff_contract`).
- Check the issue's latest comments and merged PRs before starting; the `NOW.md` backlog can be stale.
- Follow the [sync procedure](../collaboration.md#sync-before-work) when the brief requests it.
- Follow [peer output](../collaboration.md#peer-output) for the handoff. Include files changed,
  test results, tests NOT RUN and why, pinned tests edited, and open questions.

### Hand-back

Send one final hand-back, never interim ones. Use these four plain-text lines with a final LF. Escape embedded newlines as `\n` and carriage returns as `\r`.
After escaping, the value limits in UTF-8 bytes are 96 for status, 840 for verification, 600 for next_action and
240 for evidence_ref. The entire hand-back fits in 2,000 UTF-8 bytes. Put any overflow in a scoped record and
keep its full locator in evidence_ref. Include test commands, exit codes, counts and NOT RUN nodes with reasons
in verification. Include changed paths, pin changes, blockers and the next action in the hand-back or its evidence.

For `evidence_ref`, use `peerhub monitor open PROMPT_ID --json` to read your retained prompt from the selected store.

<!-- hand-back template -->

```text
status: {status}
verification: {verification}
next_action: {next_action}
evidence_ref: {evidence_ref}
```
