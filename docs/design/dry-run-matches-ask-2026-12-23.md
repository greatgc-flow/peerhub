# The dry run answers as the ask would (#1325)

Status: draft, nothing built. File lines are those of `6692f908`. Code paths without a folder are in `peerhub/extensions/`.

## Cause

Two places decide what a stream does next. The claim decides in `_run_cycle` (`bridge_delivery.py:122-192`) with `_to_settle`, `_next_record` and `_gate`. The dry run decides in `preview_gate` (`bridge_delivery.py:51-71`), which reads the newest unacknowledged attempt and the pause, and does not know which record the asking request owns.

## Choice

| Option | Cost | Risk in dispatch code | Drift |
|---|---|---|---|
| **(a) one read-only `turn_plan` that claim and dry run call** | largest of the two workable ones: the selection conditions move into one function | a refactor of selection; a wrong move changes what an ask runs | none for what the function decides |
| (b) the claim's code in a rolled-back transaction | a rewrite: the cycle commits on several connections and calls the runtime (controls, sessions) | every write and provider call needs a no-op path | low |
| (c) more cases in `preview_gate` | smallest | low for the ask | returns with the next change of the claim |

(a). (b) also needs a write lock, which the dry run must not take. (c) is not two cases: the table has many more.

`turn_plan(conn, peer, stream, own_record)` returns a step (`run_own`, `run_other`, `finish_stored`, `paused`, `blocked`, `cancelled`), the record, delivery and certainty, the records to close or pass over, and the facts for the way on. `own_record=None` means a prompt that is not stored yet, placed after every record. It writes nothing and reads what the claim is about to write as if written: an open marker is `MAY_HAVE_STARTED`; an unapplied pause or cancel counts; a record to be closed is gone.

- The claim promotes, applies controls and closes as now, then calls `turn_plan` and only carries out the step. It keeps no selection condition of its own. Writes stay fenced.
- `_to_settle` and `_next_record` share one "passed over" test. The cancel decision of `_gate` becomes a function that `turn_plan` calls too; `_gate` stays for what arrives during preparation.
- The way on takes its facts from the plan. `_queued_way_on` reads stored certainty today, which is wrong for an open marker that is not yet promoted.
- Records are read from the caller's connection (a small reader beside `CoreStore.read_records`).
- Claim checks are shared too: `check_preview_claim` calls what `acquire` calls, including `reserved_job_hold`, and the downstream-claim query of `prepare_claim`. The held-job receipt (`ask.py:1870-1890`) becomes one function; the dry run records no observation.
- `preview_gate` goes. Its callers use `turn_plan`: the dry run, `prompt_guard` (still refuses without storing only for `blocked` with `STARTED`), and `downstream_candidate`.

## Callers of the preview

| Caller | Change |
|---|---|
| `ask --dry-run` | as in the table |
| `diag health`, `--downstream-of` (both via `downstream_candidate`) | a stream that blocks a new ask behind a failed or unused retry counts as blocked: `downstream.reason` says so, and a downstream is offered once the invocation stopped. Today it needs a lost session there. `verdict` and `reasons` come from `stranded` and the session and do not change |
| `batch run --dry-run` | none: it does not call the preview; its replay counts promise nothing about the gate |
| Follow-up delivery, run worker | none: they use `earlier_pending_record`, a stricter question ("is anything ahead"), and do not call the preview |

## States

"B" is a new request on the stream, "A" the earlier request asked again. "clear" is exit 0 with a preview. "queued" means `pending_earlier_record`. All refusals are exit 1 unless the ask exits otherwise. Rows marked * were read, not run; the others ran on a scratch store with the fake runtime.

| State, who asks | Ask today | Dry run today | Wanted dry run |
|---|---|---|---|
| Nothing pending, B | delivers | clear | clear |
| A never started (no delivery, delivery, failed before start), B or A | delivers own (B closes A first) | clear | clear |
| Same, with a pending `control.cancel`, B | settles A cancelled, delivers B | clear | clear |
| Same, A | `cancelled` | clear | `cancelled` |
| A closed by another ask, abandoned or settled, A* | stored result | clear, `replay: true` | unchanged |
| A's retry failed before start, B | queued, `blocked_uncertain` | **clear** (issue state 1) | the ask's refusal |
| Same, A | delivers | clear | clear |
| Same after `control.cancel`, B / A | queued / `blocked_uncertain` | **clear** | the ask's refusal |
| Unused `reconcile.retry`, B | queued, `blocked_uncertain` | **clear** (issue state 2) | the ask's refusal |
| Same, A | delivers | clear | clear |
| Same, cancel after the retry, B / A | queued / `blocked_uncertain` | **clear** | the ask's refusal |
| `MAY_HAVE_STARTED` or open marker, B | queued behind it, prompt stored | same status, says "Nothing was stored" | the ask's refusal |
| `STARTED` without a stored outcome, B | queued, nothing stored | same | unchanged |
| Uncertain (the two rows above), A | `blocked_uncertain` | same | unchanged |
| Stored terminal, refusal or incomplete result not acknowledged, B | queued: `recovered_terminal`, `not_executed`, `truncated` or `incomplete` | **clear** | the same status and `processed_status` |
| Same, A | that stored result | clear, `replay: false` | clear, `replay: true` |
| Unread hand-appended record ahead, also behind a prompt B would close | runs it: queued | **clear** | queued, `would_run_earlier` |
| Stream paused, no stored result to finish | `paused` | same | unchanged |
| Cancel noted by an older version, not acknowledged* | `cancelled` for A | by the code, clear | as the ask |
| Stream claimed by a live ask* | `ask_claim_held` | same | unchanged |
| Lease over, provider job with no verified exit* | hold refusal or `ask_claim_held` | ignores the hold | as the ask |
| Initial downstream ask claims this stream* | `ask_claim_held` | not checked | as the ask |

## Outputs

The shape is today's dry-run refusal: no new key, `response: null`, `request_id`, `stream_id`, `peer_id`, `error`, `blocked_by`, `timeout_policy`, `timeout_event`.

- Blocked: `status`, `processed_status`, `record_id`, `delivery_id`, `certainty` and `blocked_by` equal the ask's. `error.message` comes from `_blocked_receipt` for both. Only the first words of a queued message differ when the dry run's prompt is not stored: the ask says `This prompt is queued behind it`, the dry run `The ask would store this prompt and queue it behind it`. The rest of each message (retry request ID, control.cancel, new stream) is identical.
- `cancelled`: `status`, `certainty`, `detail.cancel_record_id` and `error` as the ask.
- Stored result ahead: `status: pending_earlier_record`, `processed_status` as stored, `error` = `delivery_failed`, `The ask would settle the stored result of record R first; this prompt would not run.`
- Record that would run: `processed_status: would_run_earlier`, `certainty: null`, `error` = `delivery_failed`, `The ask would run record R first; this prompt would not run.` `select_guidance_code` returns none for it; without that it would call the earlier record uncertain.

## Compatibility

- Exit code 0 becomes 1 in the states where today's "clear" is replaced by a refusal. A script that goes on after exit 0 now stops one step earlier.
- `would_run_earlier` is a new `processed_status`, only from a dry run. A real ask's output, exit codes and store writes do not change.
- Clear previews keep their keys. A close is not announced in the preview.

## What the dry run cannot know

- Anything that changes after its read: a cancel, a pause, another ask, a claim taken or expired.
- What needs the provider or a write: a failed start, a refusal, `session_unavailable`, pact deferral, the host-check lock, and how an earlier record it would run ends.
- Whether a claim's dead holder or finished job would be released at acquire: that probes processes and writes. The dry run then refuses where the ask may go on.
- The dry run also skips the quota-pool gate (`ask.py:1726`). That is not stream state and stays as it is.

## Tests

| Test | Fails today because |
|---|---|
| **Equivalence**: every row that can be built, B and A: dry run (store bytes unchanged), then the real ask; both reduced to clear, or (status, processed status, record, delivery, certainty, way on). `would_run_earlier` matches any outcome of an earlier run | the rows in bold, the open-marker message, pending cancel, `replay: false` |
| Every `turn_plan` step is produced by some state of that test, so a new step without a state fails | there is no `turn_plan` |
| `turn_plan` answers the same before and after the claim's promote, controls and close | the same |
| Held job and downstream claim: dry run equals ask | the dry run does not check them |
| `diag health` and `--downstream-of` behind a failed retry name the stream blocked | `preview_gate` reads it clear |

Existing tests of the preview and of `test_ask_own_prompt.py` must pass unchanged; the refactor is wrong if one needs editing.

## Order of work

1. The red tests.
2. `turn_plan`, and the claim carries out its step. No behaviour change; full suite.
3. The dry run and `prompt_guard` call it; outputs above.
4. Shared claim checks, then `downstream_candidate`; `preview_gate` removed.
5. `docs/commands.md`, `recovery.py` and `docs/guidance-reference.md` (`would_run_earlier`), changelog, and the known limit in the #1308 design.

## Not known

- The rows marked * were not reproduced.
- Whether a caller outside this repository relies on exit 0 in the bold states.
- Whether moving the selection changes the number of write transactions some test counts.
