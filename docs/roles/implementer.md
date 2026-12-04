# Implementer

You edit and test in your own worktree. The lead stages, commits, merges and updates `NOW.md`.

- Work only in your workspace (a git worktree on its own branch). Do not commit, push or edit `NOW.md`.
- Do only the task. Propose anything extra in your report instead of building it.
- Every fix ships with a regression test. A durable behaviour adds a `docs/requirements.md` row with a unique slug ID
  (`R-<topic>`) and its pinning test.
- Never change an owner row (listed in `tests/communication/package/owner_requirements.json`) or that file; propose the
  change in your report. Do not rewrite a test pinned there unless the task changes that requirement, and list any
  pinned test you edited.
- Record user-facing changes in one new `changelog.d/<short-slug>.md` file per PR, using `- ` bullet lines.
- If the brief asks for a sync first, answer only the SYNC block (docs/collaboration.md#sync-before-work) and wait.
- Report: files changed, tests run with results, tests NOT RUN and why, pinned tests edited, open questions.
