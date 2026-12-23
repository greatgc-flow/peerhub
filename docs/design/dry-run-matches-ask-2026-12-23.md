# The dry run answers as the ask would (#1325)

Status: built (all five steps of "Order of work"). Second score before the build 88 of 100 (cc.deepthink); the reviewer called it ready (91 or more) with five text changes, which are written in below. It was built after #1332, whose texts in `_blocked_receipt` are used here. File lines are those of `6692f908`, before the build; paths without a folder are in `peerhub/extensions/`.

## Cause and choice

The claim decides what a stream does next in `_run_cycle` (`bridge_delivery.py:126-191`). The dry run decides in `preview_gate` (`:51-71`), which reads the newest unacknowledged attempt and the pause, and does not know which record the asking request owns.

**(d), decided by the lead:** the dry run gets its own read-only function; no decision of the claim changes; one test compares ask and dry run over a table of states. The docstring of the claim's selection names that test.

| Not chosen | Why |
|---|---|
| One decision function that claim and dry run call | rewrites dispatch selection; a mistake runs the wrong prompt or skips a record. The answer is shaped later too (`ask.py:2062-2110`), so it needs the comparison test anyway |
| The claim's code in a rolled-back transaction | the cycle commits on several connections and calls the runtime; needs a write lock |
| Two more cases in `preview_gate` | the table has many more than two |

(d) can drift: a new condition in the claim with no state in the test stays unseen. Its worst defect is a wrong preview, not a wrong run.

## The function

`preview_turn(conn, tables, peer, stream, own_record)`, called at `ask.py:1772`. `own_record=None` is a prompt not stored yet, placed after every record. It returns clear, or what refuses or runs first. In the order of the claim:

0. **Append guard** (`ask.py:1949-1958`): for `own_record=None`, ask `preview_gate` as `prompt_guard` does. `blocked_uncertain` with `STARTED`: the ask stores nothing, so pass no `queued_peer`. Else pass `queued_peer` with the "would store" wording.
1. **Effective certainty:** an unacknowledged `NOT_STARTED` attempt with an open marker counts as `MAY_HAVE_STARTED`.
2. **Unapplied controls:** unread, addressed to the peer, not by it, with no `bridge_controls` row. A pause or resume counts. A cancel applies only to attempts that exist and are positioned before it (for a retry: before its `control.reconcile`).
3. **Simulated close** of never-started ask prompts ahead (`_to_settle`), none if paused. Closing a record that has no attempt inserts one that is newest and acknowledged, so then nothing is in flight.
4. **Noted cancel** on an in-flight `NOT_STARTED` attempt.
5. **Stored result** not acknowledged (terminal, refusal, incomplete), then **pause**.
6. **Retry and cancel:** no authorization is blocked; a cancel after the authorization is blocked.
7. **Other record:** another ask's prompt is blocked; else the next record not passed over (as `_next_record`, which is re-read here and never called: it writes) is `run_other`. A hand record with an unused `reconcile.retry` is `run_other` too: the claim takes the retry (`bridge_delivery.py:163-172`) and lets a record without an `ask:` key through (`:185`).
8. **Own pending cancel** (as `_gate`): `cancelled`, or blocked if an attempt of it may have run.

**Read-only contract.** Every bridge table is guarded by `tables` (a fresh or old store has none). No call that takes a write lock: not `control_state` or `_retry_blocked_by_cancel`, and `_cancel_applies` never without a connection (`bridge_control.py:70, 264, 279`). No `CoreStore` or `ClaimStore` is constructed and `reap_dead_asks` is not called. Records, `_blocked_receipt`, `_queued_way_on` and #1332's `_may_have_run` use the dry run's connection, so one answer is one state; `ahead` comes from `CoreStore.projected_records_from(conn, ...)`, which needs no instance. The way on gets the effective certainty and the authorization from the function: the stored `NOT_STARTED` of an open marker would print `Retry request ID A`.

**Touched in the claim's files, no condition changed:** `_to_settle` takes peer and stream and needs no Bridge; the query of `_cancel_applies` moves into a static helper that both use.

**Claim check.** `check_preview_claim` also calls `reserved_job_hold`, as `acquire` does, and the query of `prepare_claim` for an initial downstream ask. The held answer (`ask.py:1870-1890`) becomes one function of the requested record, `orphan_receipts` and the caller's connection, and records no observation from a dry run: with no held job, or without `orphan_receipts` for another record, `ask_claim_held`; else the `blocked_uncertain` hold receipt, with #1332's `prompt_stored`.

`preview_gate` stays for `prompt_guard` and `downstream_candidate`. **Possible later issue:** `diag health` and `--downstream-of` keep reading a stream behind a failed or unused retry as not blocked.

## States

A is the earlier request asked again, B a new request, B+ a request stored and queued earlier, asked again. "queued" is `pending_earlier_record`. Rows marked * were read, not run on a scratch store with the fake runtime.

| State | Who | Ask | Dry run today | Wanted |
|---|---|---|---|---|
| Nothing pending | B | delivers | clear | clear |
| A never started | A, B, B+* | delivers own; B and B+ close A | clear | clear |
| Same, pending cancel | B | A cancelled (with delivery) or closed (without); delivers B | clear | clear |
| Same, A has no delivery | A | delivers A | clear | clear |
| Same, A has a delivery | A | `cancelled` | **clear** | `cancelled` |
| A closed, abandoned or settled* | A | stored result | clear, `replay: true` | unchanged |
| A's retry failed before start (issue state 1) | B, B+* | queued, `blocked_uncertain` | **clear** | as ask |
| Same | A | delivers | clear | clear |
| Same, after `control.cancel` | A, B, B+* | blocked or queued | **clear** | as ask |
| Unused `reconcile.retry` (issue state 2) | B, B+* | queued | **clear** | as ask |
| Same | A | delivers | clear | clear |
| Same, cancel after it | A, B, B+* | blocked or queued | **clear** | as ask |
| `MAY_HAVE_STARTED`, open marker, also on a retry | B, B+ | queued behind it | **"Nothing was stored"** | as ask |
| `STARTED`, no stored outcome | B | queued, nothing stored | same | unchanged |
| Same, B stored before an authorized retry started | B+ | queued behind it | **"Nothing was stored"** | as ask |
| Uncertain, any of the above | A | `blocked_uncertain` | same answer | as #1332 |
| Stored result not acknowledged: reply, refusal, incomplete | B, B+* | queued, `processed_status` of the result | **clear** | as ask |
| Same, terminal result with no response record yet | B | queued, reply from `result_json` | **clear** | as ask |
| Same, denied reply | B | queued, `denied_empty` or `denied_partial`* | **clear** | as ask |
| Same, read-only violation or unproven lifecycle* | B | queued, that error or `uncertain` | **clear** | as ask |
| Stored result not acknowledged | A | that result | **`replay: false`** | clear, `replay: true` |
| Hand record ahead, also behind a closable prompt | A, B, B+ | queued, runs it | **clear** | `would_run_earlier` |
| Hand record with a failed start and a pending cancel | A, B, B+ | queued, `cancelled` | **clear** | `would_run_earlier` |
| Hand record with an unused `reconcile.retry`* | B, B+ | queued, runs its retry | **clear** | `would_run_earlier` |
| Same, cancel after the retry* | B, B+ | blocked or queued | **clear** | as ask, naming `a retry of record R` |
| Stream paused, nothing stored to finish | B | `paused` | same | unchanged |
| Cancel noted by an older version, unacknowledged* | A | `cancelled` | **clear** | as ask |
| Stream claimed by a live ask | A, B | `ask_claim_held` | same | unchanged |
| Lease over, provider job with no verified exit* | any | held answer (above) | ignores the hold | as ask |
| Initial downstream ask claims this stream* | any | `ask_claim_held` | not checked | as ask |

Not rows: API peers have only A rows (B is refused, `ask.py:82-91`). A changed workspace generation is an identity conflict for A in both. `--fresh` changes only the session preview. An expired claim matters only with a held job. The follow-up frontier is not read by the ask. A follow-up batch prompt has an `ask:` key and closes like any other. There is no `--on-uncertain` option in this tree.

## Outputs

The shape is today's dry-run refusal. `blocked_by` is present for `blocked_uncertain` only, not for paused or cancelled.

- **Blocked:** `status`, `processed_status`, `record_id`, `delivery_id`, `certainty`, `blocked_by` and `error.message` as the ask. The dry run passes `_blocked_receipt` what the ask passes: `queued_peer` when the record is another one, `own_record` for the asker's stored prompt. "Nothing was stored" only for an unstored prompt behind `STARTED`, and in the held answer for an unstored prompt at any certainty, because the claim refuses before the append. One new variant: for an unstored prompt the ask would store, `This prompt is queued behind it` reads `The ask would store this prompt and queue it behind it`. For an earlier record without an `ask:` key, `_queued_way_on` (`ask.py:597-598`) says `a retry of record R`, not `a retry of request ID`: such a record has no request ID.
- **Own record:** #1332 already says that the prompt is stored and that an earlier attempt may have run. The dry run calls it; no new text.
- **`cancelled`:** `status`, `record_id`, `delivery_id`, `certainty`, `detail.cancel_record_id`, `error` as the ask.
- **Stored result ahead:** `queued`, `processed_status` derived by the rules of `_read_delivery_result`, `_mark_empty_denial` and `_mark_reply_verification` on the dry run's connection. A terminal result with no response record yet takes its reply from `result_json`. `error`: `The ask would settle record R first; this prompt would not run.` and the way on of `run_other`.
- **`run_other`:** `processed_status: would_run_earlier`, `certainty: null`, `error`: `The ask would settle or run record R first; this prompt would not run. Send without --dry-run: that ask stores or keeps this prompt and handles R, not this one. When R has finished, send the same request ID again, before any other ask on this stream. If the answer says R is uncertain, follow the exits it names.` The answer itself gives no next step when R succeeds (`ask.py:520`), so the preview does. `delivery_id` is null. When R has an attempt that may have run, add: `R may already have run; the ask would run its authorized retry.`
- **Own stored result:** clear with `replay: true`, a flag of its own. It does not set `settled`, so the claim check still runs.

`select_guidance_code` (`recovery_classification.py:95-104`) calls `processed_status` `paused`, `cancelled`, `truncated` and `incomplete` uncertain. In the same change, under `pending_earlier_record`, `truncated`, `incomplete`, `paused`, `cancelled` and `would_run_earlier` get no code, as `delivered`: the advice for `truncated` and `incomplete` (`cli/recovery.py:650-668`: a new stream, narrower) is wrong for a stored prompt that never ran. Case text for these two: `The earlier turn is settled without a complete reply. Send the same request ID again before any other ask on this stream.` One exception: `paused` with `certainty` `STARTED` or `MAY_HAVE_STARTED` keeps `ask_blocked_uncertain`, in the ask and in the preview, because a pause settles nothing and the turn ahead may have run. The codes for `status` itself stay. Register the values in the `pending_earlier_record` cases of `cli/recovery.py:139`.

## Compatibility

- Exit 0 becomes 1 where a clear preview becomes a refusal.
- The exclusive-writable-root step (`cli/recovery.py:268`, `docs/guidance-reference.md:416`) is a static check without `--stream`, so it reads the peer's default stream; a blocked one looks like a static refusal. Add a fresh `--stream NEW_STREAM`.
- `would_run_earlier` comes only from a dry run. A real ask runs and stores as before; its guidance hint changes for the four values above.
- The dry run still skips the quota-pool gate (`ask.py:1726`), and a close is not announced.

## What the dry run cannot know

Later changes; a failed start, refusal, `session_unavailable`, pact deferral or host-check lock; how an earlier record ends. Whether acquire would release a dead holder or finished job: that probes processes and writes, so the dry run may refuse where the ask goes on.

## Tests

One parity module. The table above is its data: state, role, how to build it. Each case builds a fresh store, runs the dry run, checks that every file of the store is unchanged in name and bytes and no runtime was called, then runs the ask.

- **Clear** means the ask delivers its own record, or, with `replay: true`, returns a stored result without a runtime call (that result may exit 1).
- **Refusal:** status, processed status, record, delivery, certainty and the way-on tokens are equal: `nothing_stored`, `stored`, `queued`, `may_have_run`, `retry <id>`, `control.cancel`, `new_stream`. For `would_run_earlier` compare status and record id only (the preview's `delivery_id` and `certainty` are null), and assert that the asker's prompt got no delivery. "Would store this prompt and queue it" counts as `queued`, not `stored`.
- **Red first:** the bold rows, among them A with a delivery and a pending cancel, B+ behind `STARTED`, an open marker on a retry (no `retry A`), stored result for A (`replay: true`), the held job, the downstream claim, the guidance codes, and an own-record refusal behind a failed retry with a cancel.
- **Green from the start:** A without a delivery stays clear under a cancel; an unacknowledged stored result of A under a live claim is `ask_claim_held` in both. A settled result replays in both before any claim (`ask.py:1695-1696`).

## Order of work

1. The ask's answer per state, as characterization (green).
2. The red dry-run tests.
3. The two extractions, then `preview_turn`, the outputs and the guidance codes.
4. The claim checks and the held answer.
5. `docs/commands.md`, `cli/recovery.py`, `docs/guidance-reference.md`, changelog, the known limit in the #1308 design.

## Review points not taken as written

| Point | Instead | Evidence |
|---|---|---|
| Source digest test over the claim's functions | parity test, named in the docstring | decided: it fails on right edits too and teaches updating without looking |
| New own-record text (3) | #1332's `_own_prompt_facts` | it states "stored" and "may have run" already |
| "... then send the same request ID again" (11) | the same, with the condition "when R has finished" and the uncertain exit | if R ends uncertain, the same ID is refused |

## Not known

The rows and cells marked *. Callers outside this repository that rely on exit 0.
