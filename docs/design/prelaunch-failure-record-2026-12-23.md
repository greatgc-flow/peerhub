# An ask runs only its own prompt (#1308)

Status: built. The defect was reproduced: see "Not known". File lines are those of `54597c20`, before the change. Paths without a folder are in `peerhub/extensions/`.

## Problem

An ask fails before the provider starts. Its prompt stays queued on the stream. The next ask on that stream, with another request id, runs the old prompt, possibly with write access. The new prompt does not run and its caller reads FAILED. The old reply is stored, but the caller who sent that prompt was already told it failed.

## Facts

| Fact | Where |
|---|---|
| A cycle takes the newest delivery if unacknowledged, else the oldest unread record. It never asks whose it is. | `bridge_delivery.py:123-187`, `270-303` |
| A proven pre-start failure resolves the marker and leaves the delivery `NOT_STARTED`, unacknowledged. | `bridge_delivery.py:491-495`, `bridge_ledger.py:594-610` |
| A retry attempt that failed before start is started again for whichever ask comes next. | `bridge_delivery.py:175-187`, `bridge_ledger.py:891-892` |
| An unresolved marker is promoted to `MAY_HAVE_STARTED` and never replayed. | `bridge_ledger.py:612-624` |
| One ask at a time holds the (stream, peer) claim; the marker write is fenced. | `bridge_claims.py:235-240`, `bridge_ledger.py:536` |
| `ask()` is the only production caller of `run_cycle`; `delivery_cycle` has none. | `ask.py:1998` |
| Operator close already inserts and settles attempts for queued records in one transaction. | `bridge_recovery.py:366-370` |

A prompt can be left queued with nothing started in three states: stored with no delivery (refused workspace evidence, pause, killed process); a `NOT_STARTED` delivery with no marker (pact `deferred`, `session_unavailable`, killed); or a marker proven not started (`PrespawnError`, `control_halt`). The same request id runs that record again. Retry by hand, batch reruns and the run worker rely on this (`docs/guidance-reference.md:217`, `batch.py:134`, `run_launcher.py:133`, `test_prespawn_is_retryable_without_new_prompt`).

## Requirements

| ID | Requirement |
|---|---|
| R-ask-own-prompt | An ask never runs another ask's attempt. |
| R-ask-unstarted-closed | A never-started ask prompt ahead of a new ask is closed, and both callers can learn that. |
| R-ask-unproven-kept | Without proof that nothing started, neither an ask nor a cancel closes a record; only the operator's `monitor abandon` does. |
| R-ask-retry-same-id | Until another ask closes it, the same request id runs the same record. |
| R-ask-closed-not-context | A closed prompt is not sent to a provider as history. |
| R-ask-closed-no-hold | A closed prompt does not hold a follow-up that does not depend on it. |

## Decisions

**D1. One close step in one fenced transaction.** `ask()` passes its own record id to `run_cycle`. After controls are applied (`bridge_delivery.py:122`), and unless the stream is paused, the cycle walks every record from the peer's offset up to that record, in position order, before it chooses a delivery:

- Never started (D2) and a cancel applies (`_cancel_applies`, `bridge_control.py:260-272`, or stored cancel evidence): settle the newest attempt as cancelled, with what `_cancel_attempt` writes. `_cancel_applies` does not look at certainty, so D2 is checked first, over every attempt.
- Never started, no cancel: close it, inserting the attempt first if there is none, as operator close does.
- Anything else: stop. A hand-appended record of any non-control kind (`note`, say) is deliverable (`bridge_delivery.py:279-302`), so the walk stops at it.

Records that selection already passes over (controls, the peer's own, operator-closed, omitted replies) are passed over. The cycle looks first in a read snapshot and opens the write transaction only when there is a record to settle, then looks again inside it. An ordinary ask takes no extra write transaction; the pause check is part of the look, because `control_state` opens one. There is no claim renewal between records, no kill between creating an attempt and closing it, and no workspace check run on another ask's delivery.

This departs from expected behaviour 1 on one point: the record is closed when another request arrives, not when its ask reports FAILED. Closing at failure time would turn every same-id retry into a replay of the failure, and still misses a killed process and old stores.

**D2. Proof of "never started".** All of these, read in the closing transaction: the closer holds the claim; the record is an ask's, meaning a prompt whose idempotency key starts with `ask:` (`is_ask_prompt`, used by D4 too, so a hand-appended prompt with such a key counts and a record of another kind does not); it has no delivery, or every delivery of it for this peer is `NOT_STARTED` with no unresolved marker; it has no stored result.

**D3. What a close writes.** A result with `error.code=delivery_failed` and "Not started. A later ask on this stream closed it. Send it again with a new request id. Cause: ...", evidence `request_superseded` (closing record, first cause), saved probe edits, the acknowledgement and the offset. No schema change: evidence kinds are free text.

**D4. No ask runs another ask's attempt.** With its own record, the cycle never creates or starts an attempt for another `ask:` prompt. If one is still open ahead, it returns `blocked_uncertain` naming the newest uncertain attempt; the caller reads `pending_earlier_record`. This covers a retry that failed before start (attempt 2 `NOT_STARTED`, attempt 1 uncertain) and an unused `reconcile.retry`. The ways on are a retry with the blocked record's own request id, prompt, binding and selector, or new work on a new stream. Reconcile and abandon both refuse a failed retry (`bridge_ledger.py:1401`, `bridge_recovery.py:37-44`), and `monitor abandon` takes only `STARTED`.

**No cancel releases such a stream.** The walk settles a record only when every attempt is unstarted. The pre-invoke gate answers `blocked_by_cancel` instead of cancelling a retry whose earlier attempt may have run; before this change a cancel arriving during preparation released the stream. A `control.cancel` appended there also blocks the retry of the same id (`bridge_control.py:274-282`), which leaves only a new stream. No command creates this state; only the library's `reconcile_uncertain` does.

The blocked message names the ways on that exist and says this prompt is queued, not "Nothing was stored" (`ask.py:636-639`). `--dry-run` answers these states as the ask does since [the dry run design](dry-run-matches-ask-2026-12-23.md) (#1325); `preview_gate`, which reads only the newest attempt, still serves the append guard and `diag health`.

**D5. A settled own record runs nothing.** `ask()` returns the stored receipt for any own delivery that is acknowledged `NOT_STARTED` (`ask.py:1950-1964` returns only operator-closed or cancelled). It reads that under the same claim as the cycle, so the cycle needs no check of its own.

**D6. Not in history.** The reader of operator-closed records (`bridge_ledger.py:924-927`) also returns `request_superseded` records, so selection and all catch-up paths leave them out. The text stays in the store.

**D7. A superseded delivery is not a turn.** `latest_turn` skips only deliveries with `request_superseded` evidence, and `ask()` reads its predecessor again after a close (`ask.py:1819` reads it before). Without the second read the closing ask records no lineage. `followup_delivery.py` does not change. An entry anchored on the closed turn is held, because what it was written to follow never ran. A stream with no close behaves as today.

Follow-up and run-worker asks never close anything: they refuse first (`followup_delivery.py:302`, `418`, `run_launcher.py:121`). Their queue stays busy until a direct ask.

**D8. Delete the binding special case** (`bridge_delivery.py:132-142`). An ask's own retry with a changed binding is refused or replayed before the claim (`ask.py:1661-1667`), so the case only ever closed another ask's record, which D1 now does.

**D9. What callers see.** The closing ask writes one stderr line per closed record (record id, request id) as soon as the transaction commits, directly and not through `notice()`, which drops it under `--quiet`, `--response-out` and `--json` (`peerhub/cli/ask_cmd.py:766-769`). So it survives a later error in the same ask.

| Output mode | Closing ask | Closed id asked again |
|---|---|---|
| `--json` | stderr line, and `closed_unstarted: [{record_id, request_id}]` | `failed_not_started` with `error.message` |
| every other mode | stderr line only | `failed_not_started`, no reason text |

A caller told `paused`, `deferred`, `session_unavailable` or `pending_earlier_record` was not told its prompt is dead. Its guidance must say: the prompt is kept only until another ask arrives on the stream.

**D10. Stats and monitor.** A closed record is refused, not a provider failure: `request_superseded` classifies as `refused`/`prespawn` (`profile_stats.py:148`, `178`). The monitor needs no change: it reads the stored result first and shows `delivery_failed`.

**The run worker** (off unless `PEERHUB_RUN_WORKER=1`). A run whose stored prompt a direct ask closed would be launched on every drain, each launch replaying the failure. The launcher instead reserves invocation `0`, which no bridge marker has, so the next drain holds the run as it holds any run that failed before start. Not changed: a run whose never-invoked prompt was cancelled is still launched again on each drain.

**D11. `monitor abandon --queue keep`.** A kept ask prompt waits for a retry of its own request id. An ask with another id closes it like any other prompt that never started, and says so. No extra state.

Rejected:

| Alternative | Why not |
|---|---|
| Close when the ask reports FAILED | Breaks same-id retry; misses kills and old stores; one hook per exit. |
| Refuse the next ask (expected behaviour 2) | One dead request blocks the stream until someone repeats it exactly. |
| Close one record per loop step with `_reject_selector` | Needs claim renewal, has a kill window, and checks the current workspace against another ask's delivery. |
| Close any record, however it was stored | A `record append` message would be dropped though nobody was told it failed, and an ask is its only way to the peer. |

## State table

"Another ask" means another request id on the same stream and peer.

| State of the older record | Another ask | Its own request id |
|---|---|---|
| Stored, no delivery | closes it, runs its own | runs it |
| `NOT_STARTED`, no marker, or marker resolved | closes it, runs its own | runs it |
| Never started, with a delivery, and a cancel applies | settles it cancelled, runs its own | cancel path, unchanged |
| Closed by another ask | passes over it | `failed_not_started`; send with a new id |
| Retry failed before start, earlier attempt uncertain | neither runs nor closes; `pending_earlier_record`, `blocked_uncertain` | runs it |
| Same, after `control.cancel` | neither runs nor closes; only a new stream goes on | blocked, unchanged |
| Kept by `monitor abandon --queue keep` | closes it, runs its own | runs it |
| `MAY_HAVE_STARTED` with unused `reconcile.retry` | neither runs nor closes | runs it |
| Unresolved marker, `MAY_HAVE_STARTED`, `STARTED` | neither; `blocked_uncertain` | unchanged |
| Terminal or refused, unacknowledged | settles it; own prompt stays queued | unchanged |
| Stream paused | `processed_status: paused`; nothing closed | the same |
| Hand-appended, no `ask:` key, or not a prompt | walk stops; delivers it, unchanged | not applicable |

## Error cases

- **Two asks at once.** The second gets `ask_claim_held` and stores nothing. If the first one's lease expired before its marker, the second closes its record and the first fails its next fenced write. A launched job with no verified exit still refuses takeover (`bridge_claims.py:289-290`).
- **Killed during the close.** The whole walk is one transaction: all or nothing.
- **Killed between the failure and any close.** The store is as in the first two rows.
- **Several old records.** The walk stops at the first it may not close. Those behind it wait for a later ask.
- **Follow-up batch prompt stored, never reserved, closed by a direct ask.** Recovery holds it as `prompt_appended_unreserved` (`followup_delivery.py:501-504`).

## Existing stores

- Records left by old versions match the first two rows and are closed by the next ask. No migration. This includes the second prompt still queued on the reported streams.
- Records an old version closed for a binding change have no `request_superseded` row and stay in history.
- Follow-up and run states where an old version's ask delivered a queue prompt still adopt that invocation.
- An older PeerHub on the same store skips closed records by offset, but puts them in history.

## Tests (red first)

**Guard** marks a test, or the named half of one, that passes without the change. It pins behaviour to keep and is no proof of the fix.

| Test | What makes it fail today |
|---|---|
| A fails in preparation, B sends other text | provider receives A |
| Same with A at `session_unavailable`, at pact `deferred`, killed after append, killed after delivery row | A is delivered |
| Two old records, a hand-appended one (`prompt`, and `note`), a third: first two closed, hand one delivered, third stays | the first is delivered |
| A killed after the marker, `control.cancel`, B: A is not settled, B does not run | **Guard**: passes today |
| Catch-up after a close: native fresh, native resumed, local session (`bridge_sessions.py:481-505`) | A is delivered, not closed |
| A retried by id before B (**guard** half), then replayed after B | the replay delivers A's text |
| Retry of A fails before start, B asks: no provider call, and the same id still runs | B runs A |
| Same, after `control.cancel`: nothing is released, only a new stream is named | only the message; the block itself is a **guard** |
| `control.cancel` arriving while a retry is prepared does not release the stream | the retry reads `cancelled` and B runs |
| Uncertain A, B neither runs nor closes it | **Guard**: passes today |
| Unused `reconcile.retry`: B neither runs nor closes | B runs the authorized A |
| A killed after its delivery row, `control.cancel`, B: A is cancelled, not `delivery_failed` | B does not run |
| Clean P, cancelled A, entry anchored on P stays held | **Guard** for D7: passes today |
| Entry staged before A has a delivery: A fails, B runs, the entry delivers | B does not run |
| Entry staged after A has a delivery: same steps, held `predecessor_unrelated` (B's lineage skips A, `followup_delivery.py:148-149`) | B does not run |
| Retry of A; its `launch_gate` first runs a changed-binding B (closes A today), plus a later hand-appended record | the retry runs the later record |
| Closed A without `prespawn_failure` is `refused` in stats and an error in the monitor | A is never closed |
| Stderr line under `--json`, `--quiet`, `--final-only`, and when the closing ask then raises | A is never closed |
| Run prompt stored unreserved, direct ask, two drains: the run is held and A never reaches the provider | the direct ask runs it |
| After `monitor abandon --queue keep`, an ask with a third id closes the kept prompt and reports it | it delivers the kept prompt |
| Hand-appended `ask:` prompt is closed | it is delivered |
| Hand-appended `ask:` record of another kind is delivered | **Guard**: passes today |
| An ordinary ask takes as many write transactions as a cycle that looks for nothing | **Guard**: passes today |

Tests that pin the old behaviour and change: `test_older_work_progress_reported_without_uncertain_label` (give its earlier prompt a key without `ask:`), `test_a_stored_batch_prompt_delivered_by_another_ask_is_adopted_not_redispatched`, `test_adopting_a_batch_prompt_another_ask_still_runs_waits_for_its_settlement`, `test_a_run_prompt_delivered_by_another_ask_is_adopted_not_relaunched`, `test_compact_ask_preserves_queued_reply_ownership`. To keep these paths covered, build the old state with `delivery_cycle`.

## Documents to update

- `peerhub/cli/recovery.py`: `failed_not_started`, `pending_earlier_record` (D4, D9), `session_unavailable` (D9), the `ask_delivery_failed` avoid text.
- `docs/guidance-reference.md` (same texts); `docs/commands.md` (`paused`, `deferred`, `closed_unstarted`, the ways on, follow-up and run queues, `monitor abandon`); `docs/remote-ask.md` and the `--queue` help (D11).
- `docs/requirements.md`: the six requirements. Changelog: the behaviour change, including that a paused prompt is closed by a later ask.

## Order of work

1. The red tests above.
2. D1 to D3 and D8: the walk, the proof, the close.
3. D4 and D5.
4. D6 and D7, then the follow-up tests.
5. D9 and D10, documents, changed tests, full suite.

## Not known

- **Reproduced on 2026-12-23** with the fake runtime on `54597c20`: ask A fails with a prespawn error (`failed_not_started`), ask B on the same stream then ends `pending_earlier_record`, and the delivered record is A's. No other row of the state table was run.
- Whether tests other than the five named depend on another ask delivering an ask prompt. The full suite has not run.
- Whether every adapter raises `PrespawnError` only when nothing started. D2 relies on it, as same-id retry does today.
- Whether any released version left a `NOT_STARTED` delivery while a provider ran without a marker.
