# Queued follow-ups delivered by the running ask

Status: **IMPLEMENTED** 2026-12-23, merged (#1323) and released (0.47.15); proposed 2026-12-22 and approved at 92/100 with the review's points folded in. Package P3 of `PLAN.md`, issue #681. Tested with the fake runtime, and live on cc (2026-12-23), cx and ag (2026-12-25); the limits of those runs are under "What is not known". Line numbers cite the code before the change.

## Problem

A lead queues a follow-up while a peer works. Nothing sends it when the turn ends.

- Only `run work` delivers, behind `PEERHUB_RUN_WORKER=1` (`run_cmd.py:58`, `:118-137`).
- With the run worker enabled and entries waiting, `ask` signals a wake file (`followup_delivery.py:257-264`, `run_scope.py:17-26`). No process reads it.
- `run work` loses the ask's options. An entry keeps no usable model, write mode or directory (`followup_cmd.py:258`), and the drain passes none (`:436-437`). The turn is read-only, in the default model and the current directory.
- A session is reused only when its binding is equal: profile, model, effort, workspace, write mode, added directories, account, `--web` (`cli_runtime.py:407-420`, `bridge_sessions.py:184-186`). After a writable or non-default ask, `run work` starts a new session. The context that #681 wants to keep is lost.

No timing or quota numbers exist for this.

## Requirements

1. An ask that opts in sends this caller's queued follow-ups for its stream after a successful turn.
2. They use the ask's own options, so the session can be resumed.
3. Without the opt-in, no quota is spent.
4. The first reply is out before the follow-up starts.
5. A follow-up never gets more than the ask's remaining total time.
6. Nothing is sent twice. Nothing is sent after an uncertain turn.
7. The caller sees what happened in one line.

Not in scope: a background worker, steering a running turn, moving entries to a new session, new queue columns.

## Decisions

| # | Decision | Reason | Rejected |
|---|---|---|---|
| D1 | Opt-in flag `peerhub ask --deliver-followups`. | One visible choice per call. No quota if nothing is queued. The lead passes it at launch, before knowing whether anything will be queued. | Env var or config: peers and child processes inherit it silently. A flag on `followup enqueue`: needs a new column, and changes the output of an ask that did not ask. |
| D2 | The same process delivers, with `followup_delivery.deliver_next`. | The claim and no-replay rules already exist. | Detached worker: not qualified on Windows. |
| D3 | The follow-up turn reuses the ask's options (list below). | Same binding, same session. The grant is one the caller just gave. | Options stored per entry: schema change. |
| D4 | Only the ask's own caller and workspace generation, and only its peer. | A caller spends quota on its own queue. | All callers on the stream: one lead would send another's text. |
| D5 | One batch per ask: at most one extra provider turn. A batch holds up to 32 entries and 64 KiB. | Bounded cost. #681 asks for one turn. | Loop until empty: unbounded time and spend. |
| D6 | The follow-up gets the time left of the ask's total. It starts only if at least `min(600 s, total / 2)` is left. | The provider limit stays the one the caller set. A short remainder would cut the turn and leave the stream uncertain. | A fresh full limit: the command could run twice as long as the caller planned. |
| D7 | The ask's exit code never changes because of the follow-up. | The first work succeeded. | Non-zero exit: callers would retry good work. |
| D8 | No JSON field. The flag is refused with machine outputs. | One JSON object cannot be both early and complete. | A second JSON object breaks parsers. Delaying the first risks losing it. |
| D9 | In `followup_delivery._scan`, when the head entry's anchor is the newest turn on (stream, peer), that turn is clean, and the stored frontier is absent or different from it, do not walk from that frontier. Write a new `followup_frontier_base` row (anchor = frontier = newest, with its binding) and compare-and-swap the frontier to it. `_base` reads the newest row (`:103`). | Today the first delivery pins a binding (`:221-226`, `:315-320`). A later ask in another mode, profile, model or effort, or after a turn without lineage, holds `frontier_unrelated`. The entry was queued behind exactly this turn, the same proof that creates a first frontier. | Rebasing for any anchor: sends entries queued before the change. |

**D3 options passed on:** `workspace`, `model`, `effort`, `profile`, `writable`, `exclusive_writable_root` (when set; without it the follow-up could write outside that folder), `add_dirs`, `web`, `task_class`, `usage_phase`, `expect_paths`, `max_bytes`, `silence_timeout_s`, `author`, `launch_gate`, `before_dispatch`, `on_timeout_checkpoint`, `orphan_receipts=True`, `timeout_s` = time left.

Not passed: `fresh`, `session`, `downstream_of`, `request_id`, `probe_quota`, `host_check`, the role text. `allow_heavy` comes from the entry, as today.

### When to make it the default

Queuing is already a deliberate command, so a default is defensible later. All of these should hold first (proposed thresholds, not measured):

- 20 automatic deliveries in real use.
- No double delivery, and no stream left uncertain by a follow-up.
- The JSON output modes have a defined follow-up form.

## Flow

In a new function in `followup_cmd.py`, called by `run_ask` after the first result is printed and before the `DONE` marker (`ask_cmd.py:993` and `:1106`). Flush stdout first. Any exception in the function prints `error` with its name; exit code and marker stay as they were. Printing `FOLLOWUP-RESULT`, in its normal or `error` form, swallows `OSError` and then points stdout at `os.devnull`, so a later flush of a closed pipe (`ask_cmd.py:378`, interpreter exit) cannot change the exit code.

Inputs:

- The stream is `result["stream_id"]`, not `args.stream_id`, which may be omitted.
- The scope is `resolve_scope(db)`, after the ask.
- `stream_generation`, required by `deliver_next` (`followup_delivery.py:333`), is the stream's `created_at` (`followup_cmd._stream_generation`).
- Time left is this call's `--timeout-seconds` if given, else `result["timeout_policy"]["total_seconds"]` (on a replay the stored one, `ask.py:242`), minus the time since `args.ask_started_at`.

Steps:

1. Read the oldest open entry (`pending`, `held`, `claimed`) with its `peer_id`, read-only. None: print nothing and write nothing.
2. `recover_stream` for this scope, stream and that entry's peer. It only touches batches whose owner is gone, and runs before every skip, so such a batch does not stay `claimed`, where it cannot be cancelled.
3. Read again. No open entry (the batch was repaired to `delivered`): print nothing. The head is `held`: print `held` with its reason. Imported open entries are always held (`followup_import.py:216-220`).
4. Its peer is not the ask's peer: `skipped other_peer`. A missing peer counts as another, as in `run work` (`followup_cmd.py:405`).
5. The ask's exit code is not 0: `skipped ask_not_ok`. Send nothing; the next delivery's scan applies the hold rules.
6. The ask was a no-tools review (the test at `ask.py:1511-1513`): `skipped no_tools_brief`. The batch prompt lacks that line and the binding ignores it, so cc would resume the session with more tools (`cc.py:310-311`). The ask's `task_class` is `vote`: `skipped vote`. A vote is independent, and cc and cx may not keep its session (`common.py:331-332`, `cli_runtime.py:309-310`).
7. A `pending` or `claimed` entry's anchor turn does not record the same binding (`_prompt`, `followup_delivery.py:188-192`) as this ask's prompt (`requested_record_id`); a missing binding counts as different: `skipped binding_changed`. A `NO_TURN` anchor passes. Needed because without a verified frontier the walk never reads the anchor's own link (`:141-159`): an entry queued behind a read-only turn would get a later writable grant, and a replay would give its old options to entries queued behind newer turns.
8. No total, or time left below the D6 floor: `skipped time_limit`.
9. `deliver_next` with the D3 options, `ask_fn=ask_module.ask` and `lease_sec=ASK_ADMISSION_SECONDS + WORKER_LEASE_SECONDS` (180 s). `ask` renews the claim with its own lease. Outcome `idle`: print nothing, (this call sent nothing).

Steps 1 and 4 are required: `deliver_next` creates the queue tables even when nothing is queued (`followup_delivery.py:290-291`), and can hold peer B's entries because peer A's turn was uncertain (`:298-301`).

The wrapper counts the batch's rows by `batch_id` before it calls `ask` (for `entries` and the notice). `ms` is the duration of the follow-up call.

The `ask_fn` wrapper keeps the result for the output line. If it has `stream_budget`, print `run_ask`'s warning (`ask_cmd.py:739-744`, `:1039-1040`). The wrapper also writes this notice to stderr in every allowed mode, `--response-out` included. It prints directly, because `run_ask`'s `notice` hides checkpoint notices in the default mode (`ask_cmd.py:727-730`):

```
Delivering 2 queued follow-up(s) on stream s1 (request followup-9f2c...). Keep this ID for recovery.
```

## Output

Flag help:

```
--deliver-followups  After a successful turn, send this caller's queued follow-ups for this stream as one
                     more turn, with the same options and within the same total limit. Spends quota only
                     when something is queued.
```

stdout: today's output, unchanged, then one line when the caller has open entries on the stream. Values are quoted as in `ASK-RESULT`.

```
ASK-RESULT id=rec-1a status=delivered reply=s1@4 profile=cx.effort model=... ms=912000
FOLLOWUP-RESULT status=delivered entries=2 id=rec-7b request=followup-9f2c reply=s1@6 ms=240000 next="peerhub result rec-7b --full"
```

Field order: `status reason entries id request reply breach denied cc_local_settings ag_command_denial ag_sandbox_bypass ag_bypass_check ms next`. Absent values are left out. `next` is `peerhub result ID --full` after a delivered batch, else `peerhub followup list STREAM`. An explicit `--db` is included.

| status | reason | Entries afterwards |
|---|---|---|
| `delivered` | none, or the result status (below) | `delivered` |
| `unsettled` | the turn's status | `held`, never replayed; `pending` if the prompt was never stored (`ask.py:1862-1877`); `delivered` if the queue repaired the batch from its receipt |
| `held` | the stored hold reason | `held` |
| `busy` | `stream_claimed`, `batch_in_flight`, `pending_earlier_record`, `peer_changes`, `frontier_changed` | unchanged |
| `refused` | exception name, for example `QuotaBlockedError`, `StreamHeavyError` | `pending` if the prompt was not stored, else `held`; `delivered` if the queue repaired the batch from its receipt (check `followup list STREAM --all` before queuing the text again) |
| `skipped` | `other_peer`, `ask_not_ok`, `no_tools_brief`, `vote`, `binding_changed`, `time_limit` | `pending`, or `claimed` by a live owner or claim; decided after recovery |
| `error` | exception name | as the queue left them |

A clean turn can still be a failed ask, for example `denied_empty` (`ask.py:296-319`), and the queue settles it (`followup_delivery.py:448-460`). If the captured result has an `error`, or its status is not `delivered` or `recovered_terminal`, the line keeps `status=delivered` and adds `reason=<result status>`.

The follow-up's reply text is not printed. Read it with the `next` command.

**Receipt.** `followup show --json` and `followup list --json` keep their fields. After delivery an entry has `state: "delivered"`, `batch_id` (the request ID is `followup-<batch_id>`), `created_at`, `delivered_at`, `prompt_ref`, `receipt_ref: "bridge:<seq>"` and `locator`. The session handle is not stored in the entry.

**Refusals before any provider call**, both exit 2:

- `ask --deliver-followups cannot be combined with --json, --final-only, --receipt-only, --quiet, --dry-run or --host-check`
- `followup_caller_unidentified`: `no session or owner token; a label is not an identity` (next: `peerhub explain caller-ownership`)

The first is a `parser.error` in `validate_ask_args`: no `ASK-RESULT`, and with `--json` a JSON error object (`app.py:293-296`). The second is checked in `run_ask` before dispatch and reported with `report_ask_error(..., action="peerhub explain caller-ownership", own_code=True)`, which prints `ASK-RESULT` except with `--verbose`. `own_code` is needed: without an exception that function labels the refusal `ask_unexpected_failure`. `STOP:` lines need `PEERHUB_TERMINAL_MARKER=1` and never appear in machine or dry-run modes (`ask_cmd.py:373-379`). Check only `run_caller_id` there. `resolve_scope` also requires `workspace.generation` (`followup_cmd.py:163-166`), which a fresh store may lack before its first ask.

`--quiet` is refused because a line after the reply would look like part of it. `--host-check` is refused because the second turn's writes would not be checked. Without the queue extension the flag fails with the existing `followup_unavailable` (exit 5).

## Errors and edge cases

| Case | Behaviour |
|---|---|
| First turn refused, not started or uncertain | Stays `pending`. A later delivery may hold it (uncertain newest turn, ancestry). |
| The ask itself raises (claim held, quota, policy) | No follow-up step and no line. |
| Reply could not be written (exit 1, clean turn) | `skipped ask_not_ok`. The caller has not seen the reply. |
| Retry of a delivered `--request-id` (replay, exit 0) | Sends, although no turn ran: a retry is how a lead resumes after a kill. |
| Follow-up cut by the time limit, or refused by the provider | `unsettled`. See "Entries that stay held". |
| Another ask or `run work` at the same moment | Same claim: one wins. The loser reports `busy stream_claimed`. |
| Queued during the follow-up | Stays `pending` for the next ask or drain. |
| Queued before this ask stored its turn | Sent after this ask's turn if it passes step 7; else it stays `pending`, to be cancelled or drained. Held `frontier_unrelated` if an earlier delivery left a frontier and the turns from it to the newest one do not all have lineage and one binding. |
| Stateless peer (ca, oa, ga) | The second ask on a stream is refused (`ask.py:82-91`): `refused`, entry stays `pending`. |

**Cancellation.**

- Before the claim: `followup cancel` works. This is the whole first turn.
- After the claim: cancel is refused (`followup_revision_conflict`), as today.
- Ctrl-C or a kill during the follow-up: the first reply is already out. The command's exit code is the kill's, not 0. The next opted-in ask on the stream, also a skipped one, or `run work`, recovers the batch; delivery on the stream waits until the claim ends. Ctrl-C inside `ask` releases it. After a hard kill before `ask` renews it, it ends within 180 s. After the renewal it lasts up to the follow-up's time limit plus `ASK_LEASE_MARGIN_SECONDS` (526 s), counted from the last renewal. Any `ask` in the same store, or `monitor repair`, releases it sooner when it can prove the killed processes gone (`reap_dead_asks`); `run work` does not check this itself. A reserved batch is held, or marked delivered if its turn had settled cleanly. An unreserved one returns to `pending`, or is held if its prompt was stored. Ctrl-C leaves no `DONE` marker (printed only with `PEERHUB_TERMINAL_MARKER=1`): a successful `ASK-RESULT` without it must not be rerun as new work.

**Entries that stay held.** A follow-up that reserved an invocation and did not settle cleanly leaves `held` entries with it, even if the provider then failed to spawn. These entries cannot be cancelled (`followup_queue.py:425-429`) and block this caller's queue on this stream (`:515-521`). Queue further work on a new stream. Uncertain-turn recovery frees the stream, not the queue.

## Existing users

- Without the flag: same output and quota.
- `batch`: unchanged.
- `run work`: with D9 it delivers an entry queued behind the newest turn in cases it held before, with default options (`followup_cmd.py:436-437`), so in a new session unless that turn used the same ones.
- With the flag: an ask may take longer and cost one more turn. Admission can add up to 120 s per turn outside the total limit, so 240 s for the command. Set the tool's own time limit with that in mind.
- `explain queued_worker_unavailable`, `stream_claimed` and `peer_changes` change.

New guidance text:

- Meaning: `The follow-up is durably queued and has not been delivered.`
- Why: `No detached worker runs. An ask with --deliver-followups on the same stream, or a foreground drain, delivers it.`
- Avoid: `Do not resend the prompt with ask while the entry is open; cancel it first.`
- Drain purpose: `Deliver in the foreground once the stream is free, with the default model, read-only, in the current directory`

## Pre-implementation tests

These cases use the fake runtime in `tests/communication/e2e/test_cli_followup.py`. Before implementation, they stopped at the unknown flag.

`ask` refuses `profile`, `add_dirs`, `writable` and `web` with the injected fake (`ask.py:1425-1435`), and the fake's binding ignores options (`fakes/runtime.py:95-98`). So the wrapper records the kwargs of both calls, strips the ones `ask` refuses (also `silence_timeout_s`, and `expect_paths` with `writable`, `ask.py:1442-1443`), and calls `runtime.set_binding()` from them: a dropped option gives a new session. `--web` refuses `--writable` (`ask.py:1424`), so the options test uses two asks, one writable and one web.

| Test | Pins |
|---|---|
| queued during a running ask is delivered | two starts, both lines, entry `delivered` |
| follow-up keeps the ask's options | both calls' full kwargs are equal except `stream_id`, `request_id`, `timeout_s`, `allow_heavy`, `fresh`, `session`, `query_file`, `probe_quota`, `dry_run`, `on_output`, `on_stream_budget`, `notice_alias`, `claim_owner`, `before_append`, `on_invocation`, `on_settled`; same session handle |
| delivery under another binding | deliver once, then a flagged ask under another binding with an entry queued during it: `delivered` |
| one batch per ask | two entries make one turn; one queued during it stays `pending` |
| uncertain first turn | one start, `skipped ask_not_ok`, entry `pending`; a following `run work` holds it `predecessor_uncertain` |
| replay of an old uncertain request | entries queued behind a newer turn stay `pending` |
| claim held by another owner | `busy stream_claimed`, exit 0, entry `pending` |
| first reply is out first | inside the second `ask_fn` call, the `ASK-RESULT` line is flushed, the `--response-out` file exists and the notice is on stderr |
| already-held head | `held` with its reason, no follow-up start |
| other peer's head is left alone | `skipped other_peer`, entry still `pending` |
| no-tools review; vote ask | `skipped no_tools_brief`, `skipped vote`, entry still `pending` |
| queued behind a read-only turn, then a flagged writable ask; queued behind a turn with no recorded binding | `skipped binding_changed`, no follow-up start |
| stdout closed after the first reply | exit code unchanged |
| follow-up claim | on entry to the second `ask_fn` call, the stream claim expires 180 s ahead |
| follow-up turn is `denied_empty` | `delivered`, `reason=denied_empty`, exit 0, entry `delivered` |
| follow-up turn ends uncertain or times out | exit 0, `unsettled`, entries `held` with an invocation, `cancel` refused, `DONE` marker, first `--response-out` file intact |
| short time left | fake clock; `skipped time_limit`; with enough time, `timeout_s` equals the time left |
| empty queue | stdout equals a run without the flag (ignoring IDs and `ms`); no `followups` table |
| refused combinations | each flag and a missing identity: exit 2, the exact text above, zero starts |
| follow-up failure | exit 0, `--response-out` file holds the first reply, `refused` line |
| marker order with `--response-out` | merged output: `ASK-RESULT`, `FOLLOWUP-RESULT`, `DONE` (the marker is on stderr, `terminal_marker.py:12`) |
| queue read raises after a good ask | `error` line, exit 0, `DONE` marker |
| follow-up with a sandbox bypass | the four safety fields are on the line |
| replay of a delivered request | the queued entry is delivered |
| dead owner's batch | recovered, then delivered |

Guard tests that pass today and must keep passing: without the flag, a queued entry stays `pending`; a binding change after a verified frontier still holds (`test_followup_delivery.py:549-560`).

## Documents to update

- `docs/commands.md`: the `ask` flag and "Follow-up queue" (`:127-141`). Say that `run work` uses default options, that a pending entry's `next` still names it (`followup_cmd.py:286`) and following it can deliver ahead of the flagged ask, what "Entries that stay held" and the Ctrl-C rule say, the session-only visibility below, and to enqueue with `--allow-heavy` if the ask needs it (the follow-up takes the entry's consent).
- `peerhub/cli/recovery.py`, then regenerate `docs/guidance-reference.md`.
- `followup_cmd.py`: module docstring and help epilog. `followup_delivery.py`: module docstring (D9).
- Goldens: `help/ask.txt`, `help/followup.txt`, `explain/ask-basics.txt`, and for the shared drain text `explain/queued_worker_unavailable.txt`, `stream_claimed.txt`, `peer_changes.txt`.
- An `EFFECT` entry for the new option (`test_cli_contract.py:890-891`). Regenerate `docs/implementation/command_inventory.json` and update `_INVENTORY_SHA256` (`test_integration_manifest.py:29`, `:168-172`).
- `lessons.toml` `ask-basics`: one sentence on the flag.
- `docs/design/roadmap-2026-12/06-phase-e.md` E2: the foreground path, detached delivery still open.
- `docs/design/README.md`: index this record.
- A `changelog.d/` fragment.

## Order of work

1. Rebase on whatever has merged in `ask_cmd.py` (P4, #1295, #1301).
2. Write the tests. See them fail.
3. Add D9 in `followup_delivery._scan` and the function in `followup_cmd.py`.
4. Add the flag, its checks and the two calls in `ask_cmd.py`.
5. Texts, goldens, documents.
6. Live run on PkgDev, with the owner's quota approval: a writable ask, queue during it, check that the session resumed.
7. Merge only after the owner lifts the #681 hold.

## What is not known

- The owner lifted the hold in #681 for this path on 2026-12-23, after a live run.
- Whether the 600 s floor is right. No follow-up durations are recorded. It is below the 1800 s packaged total for writable effort profiles (`_model_config.py:268-271`); a cut leaves partial writes and entries that cannot be cancelled.
- Live, cc (2026-12-23, `cc.standard`, writable): an entry queued about 2 s after the start of a 39 s ask was sent when it ended, in the same provider session (96% of the input came from cache), and wrote a file with a word that only the first prompt held. One run.
- Live, cx and ag (2026-12-25, Windows, codex-cli 0.180.0 on `cx.standard`, agy 1.6.3 on `ag.sonnet`), one run per peer and mode, one queued entry, tiny prompts:
  - Writable: one entry queued while each ask process was alive was sent once in the same provider session. Each reply gave the first prompt's word, which could also have been read from the store. The receipt and Git status showed only the named file changed, plus an ignored `.pytest_cache` for ag. Writes elsewhere were outside the scan. The 45-second test command's execution was unverified.
  - Read-only: a retry of a finished ask's request ID with the flag sent the entry, with no new first turn; the session was resumed and the file was not changed.
  - Without the flag the entry stayed `pending`. The ag entry was queued during the turn. The cx entry was queued after the turn, not during it, and was still `pending` after 60 s.
  - Not run on cx and ag: several entries in one batch, the time limit, kill or Ctrl-C, a failed or uncertain follow-up. Not run on any peer: `--add-dir`, `--web`.
- Live, cc (2026-12-25, Windows, Claude Code 2.1.357, `cc.standard`, `claude-haiku-5-5`, writable, tiny prompts), one run per case:
  - Three entries queued during one ask were sent once, in order, as one turn in the same session.
  - A follow-up cut by a 180 s total left partial writes, `status=unsettled reason=uncertain`, the entry `held` and the stream blocked. A retry of the ask reported `held` and sent nothing.
  - A hard kill of the ask process alone during the follow-up did not stop the provider: it finished its writes about 3 minutes later, inside the 900 s total. The entry read `claimed`; a retry after the provider had ended held it (`started_unreconciled`) and sent nothing. The reaper's cut of an orphan at the total limit was not run live.
  - Not run: Ctrl-C, and a follow-up that fails by itself (one try with `--max-output-bytes 150000` produced no failure: it was delivered normally, and a retry sent nothing).
- Whether the lead's tool keeps stdout when it kills a long command.
- Whether leads need `--json` with the flag. Recommended: wait for a request.
- Whether `run work` should keep the original options. Recommended: a separate issue, since it needs new queue columns.
- How to release held entries that have an invocation. No code does. Recommended: a separate issue.
- #681 is not fully met: no delivery without a live process, item 5's "the next peerhub call delivers it" holds only for a flagged ask or `run work`, no move to a new session, no session handle in the entry. Entries are visible only to the session that queued them (an owner token counts only without a session, `run_scope.py:29-32`), so a restarted lead with a new session ID does not reach them. Recommended: close it after step 6 and name these.
