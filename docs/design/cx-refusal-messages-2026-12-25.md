# Git Bash inside a cx ask on Windows (#1367), 2026-12-25

Purpose: a cx peer whose Git Bash does not start knows the next step without a failed turn being the only answer.
Guidance only: no sandbox setting, check or exit code changes.

## Measured

With Codex's `[windows] sandbox = "unelevated"`, cmd, Windows PowerShell and pwsh start and Git Bash does not
(Win32 error 5), read-only and writable alike. With `elevated` all start. `--exclusive-writable-root` always uses
`unelevated` (codex-cli 0.180.0, Windows 11).

## Text

The mode can come from the user's Codex config, a project config or an override. Reading one file would be a guess,
so the text is conditional. One sentence joins the cx TOOLS line beside its "On Windows" sentence:

    On Windows, Git Bash may fail to start inside this ask (Win32 error 5); then use PowerShell.

The TOOLS line is plain prompt text, so no width applies and no `--json` field changes. No probe, config read or
platform branch. Existing users see one more sentence in cx prompts.

## Test first

The cx TOOLS line holds the sentence (fails without the new sentence, passes with it). Control: the cc and ag lines do not.

## Documents

`docs/adapters/cx.md` records the measurement; `docs/requirements.md` and `changelog.d/` follow their rules.

## Moved to the next version

Two design reviews (72, then 77) left a major finding in each of these, so neither is in this change. Open points:

- #1366 (refusal names root, measured value and next step): a linked worktree scans a separate Git and common
  directory under synthetic labels, and `--add-dir` inside a checkout expands to the checkout, so the breach must
  carry its real scan location; a queued refusal (`pending_earlier_record`, `failed_not_started`) has its own
  guidance branch; the byte operands are the remaining hash allowance.
- #1381 (watched-folder change shown with its folder): the folder must be captured from the raw snapshot label and
  persisted with ag probe rows, not derived from the redacted, capped display paths.

## Review

2026-12-25, this cut-down design: ag.effort (gemini-helium-medium), read-only: AGREE 95/100, no major.
