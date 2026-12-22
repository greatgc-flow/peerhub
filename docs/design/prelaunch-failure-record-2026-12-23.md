# An ask runs only its own prompt (#1308)

Status: design, no code. The defect was reproduced: see "Not known". File lines are those of `54597c20`. Paths without a folder are in `peerhub/extensions/`.

## Problem

An ask fails before the provider starts. Its prompt stays queued on the stream. The next ask on that stream, with another request id, runs the old prompt, possibly with write access. The new prompt does not run and its caller reads FAILED. The old reply is stored, but the caller who sent that prompt was already told it failed.

## Facts

| Fact | Where |
|---|---|
| A delivery cycle takes the unacknowledged delivery first, then the oldest unread record. It never asks whose record that is. | `bridge_delivery.py:123-187`, `270-303` |
| A proven pre-start failure resolves the invocation marker and leaves the delivery `NOT_STARTED`, unacknowledged. | `bridge_delivery.py:491-495`, `bridge_ledger.py:594-610` |
| One case already closes such a record: the runtime binding changed. It stores an error, moves the offset and acknowledges. | `bridge_delivery.py:132-142`, `238-268` |
| A retry of the same request reuses the `NOT_STARTED` delivery. | `bridge_ledger.py:891-892` |
| An unresolved marker is promoted to `MAY_HAVE_STARTED` and never replayed. | `bridge_ledger.py:612-624` |
| One ask at a time holds the (stream, peer) claim. The marker write is fenced, so a superseded owner cannot launch. | `bridge_claims.py:235-240`, `349-354`; `bridge_ledger.py:536` |
| `ask()` is the only production caller of `run_cycle`. `delivery_cycle` has none. | `ask.py:1998` |
| Catch-up gives a later session every earlier record except operator-closed ones. | `bridge_sessions.py:472-476`, `505`, `515-516`, `531-535` |
| The newest delivery counts as the stream's last turn, even if it never started. | `bridge_ledger.py:369-371` |

Ways a prompt is left queued with nothing started:

| Where the ask stopped | Examples | What the store holds |
|---|---|---|
| Before the prompt is stored | account, host-check lock, HEAVY, quota, selector (`ask.py:1881-1931`) | nothing; no defect |
| Stored, no delivery yet | refused workspace evidence (`ask.py:1991-1992`), pause (`bridge_delivery.py:180-182`), process killed | record only |
| Delivery, no marker | pact `deferred`, `session_unavailable`, metadata probe raises, pause at the gate, killed (`bridge_delivery.py:194-228`) | `NOT_STARTED` |
| Marker, proven not started | `PrespawnError` from an adapter, the workspace baseline or the pact; `control_halt` | `NOT_STARTED`, marker resolved |
| Marker, not proven | any other error, `RuntimeTargetError`, no start event (`bridge_delivery.py:496-508`, `581-585`) | uncertain |

Who relies on "same request id runs the same record":

| Caller | Relies | Evidence |
|---|---|---|
| Ask retry by hand | yes | `docs/guidance-reference.md:217`, `peerhub/cli/recovery.py:518`, `test_prespawn_is_retryable_without_new_prompt`, `test_missing_root_prespawn_failure_can_be_retried_after_repair` |
| `explain` for `pending_earlier_record` | yes: retry to advance the queued prompt | `recovery.py:138-144` |
| Batch run again with the same batch id | yes: ids come from batch and task id | `batch.py:134` |
| Run worker | yes, when no invocation was reserved | `run_launcher.py:133`, `run_worker.py:313-319` |
| Follow-up queue | no: a released batch is claimed again under a new batch id; a held batch is not retried | `followup_delivery.py:414`, `501-509` |
| Host-check retries | no: they follow a delivered turn with a new prompt | `peerhub/cli/ask_cmd.py:875-885` |

## Requirements

| ID | Requirement |
|---|---|
| R-ask-own-prompt | An ask never starts a provider with a prompt another ask stored, except an authorized `reconcile.retry`. |
| R-ask-unstarted-closed | A never-started ask prompt ahead of a new ask is closed, and both sides can see that. |
| R-ask-unproven-kept | Without proof that nothing started, a record is never closed. |
| R-ask-retry-same-id | Until another request closes it, the same request id runs the same record. |
| R-ask-closed-not-context | A closed prompt is not sent to a provider as history. |
| R-ask-closed-no-hold | A closed prompt does not hold queued follow-ups that do not depend on it. |

## Decision

**D1. One guard where the record is chosen, and no close at failure time.** `ask()` passes its own record id to `run_cycle`. Under its claim, after controls, cancellation and pause, the cycle looks at the record it would deliver. If that is another ask's never-started prompt, it closes it and looks again, until it reaches its own. Without an own record (`delivery_cycle`), behaviour does not change.

This departs from expected behaviour 1 on one point: the record is closed when the next request arrives, not when its ask reports FAILED. Closing at failure time would turn every same-id retry into a replay of the failure, against the documented advice and two tests. It also needs a hook at every exit and still misses a killed process and old stores.

**D2. Proof of "never started".** All of these, read in the closing transaction:

1. The closer holds the claim.
2. The record is a prompt whose idempotency key starts with `ask:`.
3. It has no delivery, or every delivery of it for this peer is `NOT_STARTED` with no unresolved marker.
4. It has no stored result (one that has is only acknowledged, as today).

Anything else keeps today's path: uncertain stays blocked, a terminal or refused turn is settled without running, a `reconcile.retry` record runs (an earlier attempt may have started).

**D3. Closing.** Reuse `_reject_selector` (create the delivery first when there is none). Store `error.code=delivery_failed` with the message "Not started. A later ask on this stream closed it. Send it again with a new request id. Cause: ...". Write one new evidence kind, `request_superseded` (closing record, first cause). Copy saved probe edits; never run the current ask's workspace check on another delivery. No schema change: evidence kinds are free text.

**D4. Not in history.** The reader of operator-closed records (`bridge_ledger.py:924-927`) also returns `request_superseded` records, so all three catch-up paths and record selection leave them out. The text stays in the store.

**D5. Never fall through.** If the ask's own record was closed between its replay check and its claim, it returns the stored failure. The check at `ask.py:1950-1959` takes any acknowledged `NOT_STARTED` delivery, with or without a result. No cycle then runs a later record on its behalf.

**D6. A delivery that never started is not a turn.** `latest_turn` skips `NOT_STARTED` deliveries with no unresolved marker. Without this, the closing ask records the closed prompt as its predecessor, and follow-ups anchored before it are held for good. `_uncertain` and the branch at `followup_delivery.py:299-306` become one check.

**D7. Follow-up admission stays.** `earlier_pending_record` still answers `pending_earlier_record` while the prompt is open: its owner may retry it. Any ask on the stream closes it, and the queue then moves. An entry anchored on the closed turn itself is held with its reason, because what it was written to follow never ran.

**D8. Run worker.** A run whose own prompt is closed and that never reserved an invocation can never start. The launcher holds it (`state='held'`, no invocation id) in place of releasing it for every later drain.

**D9. Delete the binding special case** (`bridge_delivery.py:132-142`). D1 covers it.

The closing ask's result lists what it closed: `closed_unstarted: [{record_id, request_id}]`.

Rejected:

| Alternative | Why not |
|---|---|
| Close when the ask reports FAILED | Breaks same-id retry; misses kills and old stores; one hook per exit. |
| Both close at failure and guard | Two mechanisms and still no retry. |
| Refuse the next ask (expected behaviour 2) | One dead request blocks the stream until someone repeats it exactly: same prompt, binding and options. |
| Run the own prompt and leave the other one queued | The offset is one position; the older delivery stays unacknowledged for good. |
| Exempt queue prompts from closing | A rule per caller, and the direct caller still hits the defect. |
| Close any record, however it was stored | A hand-written `record append` message would be dropped though nobody was told it failed, and an ask is its only way to the peer. |

## State table

"Next ask" means an ask with another request id on the same stream and peer.

| State of the older record | Proof | Who acts | Result for the caller |
|---|---|---|---|
| Stored, no delivery | claim held, no delivery row | next ask closes | next ask runs its own prompt |
| `NOT_STARTED`, no marker | no marker row | next ask closes | same |
| `NOT_STARTED`, marker resolved | `prespawn_failure` or `control_halt` | next ask closes | same |
| Same, but the same request id comes | its own record | the retry runs it | the retry's own outcome |
| Closed by another ask, old id comes | stored result | nobody runs | `failed_not_started`, send with a new id |
| Unresolved marker | none | promotion | `pending_earlier_record`, `processed_status=blocked_uncertain`; unchanged |
| `MAY_HAVE_STARTED`, `STARTED` | none | operator or `reconcile.retry` | unchanged |
| Terminal or refused, unacknowledged | stored result | next ask settles it | `pending_earlier_record`; own prompt stays queued |
| Stream paused | pause control | nobody | `paused`; nothing closed. After resume the next ask closes it |
| Cancelled | cancel evidence | cancel path | unchanged |
| Hand-appended, no `ask:` key | not an ask prompt | next ask delivers it | `pending_earlier_record`, unchanged |

## Error cases

- **Two asks at once.** The second gets `ask_claim_held` and stores nothing. If the first one's lease expired before its marker, the second closes its record, and the first fails its next fenced write. If the first had launched a job with no verified exit, takeover is refused as today (`bridge_claims.py:289-290`).
- **Killed during the close.** Result, evidence, offset and acknowledgement are one transaction. It happens fully or not at all, and the next ask repeats the check.
- **Killed between the failure and any close.** The store looks as in the first three rows; the next ask closes it.
- **The closing ask fails itself.** The older record stays closed. The new one is open and the same rule applies to it.
- **Several old records.** One cycle closes all of them in position order. It renews its claim between them.
- **Follow-up batch prompt stored, never reserved, closed by a direct ask.** Recovery holds it as `prompt_appended_unreserved` (`followup_delivery.py:501-504`). It is not adopted or run.
- **Reserved batch or run that failed before the start.** Already held today (`followup_delivery.py:499-500`, `run_worker.py:313-319`). Today a direct ask can still run its prompt; with D1 it cannot.

## Existing stores

- Records left by old versions match rows 1 to 3 and are closed by the next ask on the stream. No migration. A stream nobody uses again keeps its record, which runs nothing.
- In the reported streams, the second ask's prompt is still queued behind the delivered one. The next ask closes it.
- Records an old version already closed for a binding change have no `request_superseded` row and stay in history.
- Follow-up and run states where an old version's ask delivered a queue prompt still adopt that invocation. That code stays.
- An older PeerHub on the same store skips closed records by offset and ignores the new kind, but puts them in history.

## Tests (red first)

| Test | What makes it fail today |
|---|---|
| A fails in preparation, B with other text | provider receives A; B is `pending_earlier_record` |
| Same with A stopped at `session_unavailable` and at pact `deferred` | A is delivered |
| A killed after the append, and after the delivery row | A is delivered |
| B's catch-up, fresh and resumed, after A was closed | A is delivered, not closed; once closed alone, its text is in history |
| A retried by id before B, and replayed after B | the first half passes and guards D1; the replay delivers A's text |
| A with an open marker, and A uncertain then authorized | passes today; guards R-ask-unproven-kept |
| Follow-up anchored before A: A fails, B runs, drain | B does not run |
| Follow-up staged while A was running: A fails, B runs, drain (expected: held) | B does not run; the entry is `busy` with nothing to act on |
| Run prompt stored unreserved, direct ask, two drains (expected: run held) | the direct ask runs the run's prompt |
| A retry of A races with a close of A (fault point) | the retry goes on to a later record |

Tests that pin the old behaviour and change: `test_older_work_progress_reported_without_uncertain_label` (its earlier prompt has an `ask:` key; give it another key), `test_a_stored_batch_prompt_delivered_by_another_ask_is_adopted_not_redispatched`, `test_adopting_a_batch_prompt_another_ask_still_runs_waits_for_its_settlement`, `test_a_run_prompt_delivered_by_another_ask_is_adopted_not_relaunched`. To keep adoption covered, build the old state with `delivery_cycle`.

## Documents to update

- `peerhub/cli/recovery.py`: `failed_not_started` (another request on the stream closes this one), `pending_earlier_record` (no longer for a never-started ask prompt), the `ask_delivery_failed` avoid text.
- `docs/guidance-reference.md` (same texts), `docs/commands.md` (`closed_unstarted`, `run work`, follow-ups).
- `docs/requirements.md`: the six requirements. Changelog: the behaviour change, including that a paused prompt is closed by a later ask.

## Order of work

1. The red tests above.
2. D1 to D3 and D9: the guard, the proof, the close.
3. D4 and D5.
4. D6, then the follow-up tests.
5. D8 (the run worker is off unless `PEERHUB_RUN_WORKER=1`).
6. Result field, documents, changed tests, full suite.

## Not known

- **Reproduced on 2026-12-23** with the fake runtime on `54597c20`: ask A fails with a prespawn error (`failed_not_started`), ask B on the same stream then ends `pending_earlier_record`, and the delivered record is A's. No other row of the state table was run.
- How profile stats and the monitor's recent view classify a closed record that has no `prespawn_failure` (`profile_stats.py:169-194`). It must count as refused, not as a provider failure.
- Whether tests other than the four named depend on another ask delivering an ask prompt.
- Whether any released version left a `NOT_STARTED` delivery while a provider ran without a marker.
