# A refused or withheld ask says what happened (#1366, #1381), 2026-12-25

Purpose: a caller who gets no work learns why, which file or folder, and what to do next, from the output it reads.
Limits, checks, exit codes and what is scanned do not change.

## Measured (0.47.18, Windows, one read-only refusal: a file of 8 MiB + 1 byte)

| Output | What the caller gets today |
|---|---|
| `--final-only` | `status` only; no reason, no message |
| `--receipt-only` | `reason` = `delivery_failed`; no message |
| `--json` | the message in `detail.error` only; `guidance` says `diag health` |
| plain, `--quiet` | the message without any path; `next:` says `diag health` |

All four stdout forms parse as JSON where they print JSON. A withheld reply (`workspace_changed`, issue #1381 and its
diagnosis) keeps `error` in `--json`, is filed as `ask_unexpected_failure` and is missing from `--final-only`.

## Root cause

PeerHub knows the reason, but it reaches the caller only through whichever field a renderer happens to read:
the classifier has no entry for these two outcomes (a queued withheld reply reads as `ask_blocked_uncertain`), and `--final-only` and `--receipt-only` drop `error`.

## The carrier

`ask_cmd` fills in `error = {code, message, next}` beside the existing top-level `reason` before rendering.
For an unsuccessful result, it does this when the result already carries an error or its certainty is
`NOT_STARTED`. CLI exceptions and dispatch configuration errors also carry the object. The batch worker
classifier reads `--json` `error`, so adding an error to an incomplete or uncertain reply could change its outcome.

- `code` and `message`: the values the result already has; without one, the stored `detail.error` with
  `code` = `delivery_failed` (the replay path already does this).
- `next`: the same text the stderr line shows after `next:`.
- `reason`: unchanged, except that a baseline refusal now carries its stored evidence reason
  `read_only_baseline_partial` on the fresh result too (read from the stored evidence, so fresh and replay agree).

Renderers, additive only: `--json` gains `error.next` (and `error` where it had none). `--final-only` gains `reason`
(when set) and `error`. `--receipt-only` rows gain `message` (up to 400 characters) and `next` (up to 200 characters).
If the encoded row would exceed 1,000 bytes, keep the longest message prefix that fits with `next`. If fewer than
120 characters would fit, omit `next` and keep the longest message prefix that fits alone. Omit both fields if no
message characters fit. The row's `reason` becomes the reason above.
A successful ask prints exactly today's fields. ASK-RESULT lines keep their form.

## Classification and texts

`recovery_classification` gets two codes, for the fresh, replayed and queued (`pending_earlier_record`) forms:

| Code | When | `next` (first recovery step) |
|---|---|---|
| `ask_read_only_refused` | the error text starts `Read-only baseline refused:` | `Review a copy of the needed files in a folder outside any Git repository (peerhub ask PEER -w COPY --query-file BRIEF.md)` |
| `ask_reply_withheld` | `workspace_changed`, `workspace_check_unavailable` | `Check the changed paths; keep logs and reply files outside -w and every --add-dir, then ask again (peerhub ask PEER -w COPY --query-file BRIEF.md)` |

`ask_reply_withheld` says in its `why`: PeerHub cannot tell who wrote, the peer or another process, and the provider
did run, so quota was used. Neither is an unexpected failure and neither points to `diag health`.

## The refusal names the file or folder

The scanner records, for the cause it adds, the real path it was looking at (not a synthetic label, so a linked
worktree and `--add-dir` inside a checkout name what was truly read): the file for `hash_budget`, `pack_hash_budget`,
`alias_path`, `special_file` and `alternates`; the scanned root for the entry and time limits and `unreadable`.
It is stored in the evidence detail as `at` and ends the first sentence:

    Read-only baseline refused: hash_budget (8 MiB a file, 256 MiB total) at PATH. Review a copy of the needed files
    in a folder outside any Git repository (-w); add more folders with --add-dir. See docs/permissions.md#...

For the total budget PATH is the file at which it was reached. No remaining allowance or byte count is printed.
The advice of `venv_entry_limit` and of the causes that are not about size is unchanged. These are free-length error
lines; no fixed width applies.

A withheld reply keeps its message (`... Changed paths include A, B.`), which names the files.

## Other cases

- Retry, replay, resume: the message and `at` are stored with the record, so a replay says the same.
- A queued refusal takes the same code through `processed_status`.
- A reply omitted as `reply_incomplete` keeps its existing fields and report-only hint when it has no delivery
  error. Batch still classifies an incomplete delivered reply as `UNVERIFIED`.
- Users who do nothing see longer refusal text and the new fields; `guidance.code` changes for these two outcomes.

## Tests first (each fails today unless marked control)

1. For `hash_budget` (one file, total), `entry_limit`, `venv_entry_limit`, `alias_path`: the message holds the path.
2. For each of these and for a withheld reply, in `--json`, `--final-only`, `--receipt-only`: stdout parses as JSON
   and holds the reason, the message and `next`.
3. A read-only ask whose watched folder is written during the run (fake provider): `ask_reply_withheld`, not
   `ask_unexpected_failure`, on the fresh ask, the replay and the queued form.
4. A baseline refusal: `ask_read_only_refused`, no `diag health`.
5. Control: a delivered ask has no `error` in `--final-only` and `--receipt-only`.

## Left out (stays open)

- Why a cx reply was `reply_incomplete` in another session: not reproduced (a one-word ask delivers here with codex
  0.180.0 and 0.47.18); the stored `error` of those records is needed.
- A caller's evidence file that did not parse on a big tree: not reproduced; every JSON form above parses. A parser
  error with `--receipt-only` prints nothing on stdout; that is a separate change.
- Naming which `-w` or `--add-dir` root changed beyond the listed paths; excluding paths from the baseline.
- #1367 is a different cause (a Codex sandbox limit told to the peer) and stays in its own pull request.

## Review

2026-12-25, ag.effort (gemini-helium-medium), read-only: AGREE 94/100, no major. Three minors, taken into the build:
the withheld check comes before the delivered check and inside the queued branch; the evidence-detail comment that
says it is never the result reason is brought up to date; the scanner keeps the current root in scope for
`time_limit` added inside the walk.

Code review, 2026-12-26, a fresh read-only ag.effort ask: AGREE 94/100, no major. Its three minors need no change: the
queued form restores the reason from the cycle status read before it is marked queued; every `ask_cmd` path sets
`next` with `message`; `unreadable` names the scanned root as this design says.
