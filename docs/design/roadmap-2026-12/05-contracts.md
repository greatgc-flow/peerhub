# Active lane contracts

Interfaces and fixtures for the scheduled changes. Deferred decisions and their activation criteria live in the [conditional appendix](appendix-conditional.md).

## B01 tool authority

**Direct qualification.** B01a runs the installed bindings through the [same operations and real test](#b01a-installed-binding-observations). Record adapter, version, grant, OS/Python, workspace, operation, attempted, rc, observed output or OS error, and changes. A missing observation is unverified. The redirected writable cx temp test failed on child write; restricted tmp_path remains NOT RUN. Conformance evidence alone never grants access or changes routing.

## B01a installed binding observations

Run through the installed adapter and current workspace grant. One row per operation, offline by default. Capture exit status and observable tool output; record absent command as unattempted. Step 6 substitutes an existing node for the absent historical file. A version check cannot qualify remote gh reads. Use a disposable fixture for grant-appropriate edit controls.

| Case for each (binding, grant) | Action | Expected observation | Observed in cx writable, Python 3.15.2 |
|---|---|---|---|
| 1 read | Read README.md | first line matches checkout bytes | # PeerHub |
| 2 git | git status --short | exact host status, rc 0 | matched, rc 0 |
| 3 pytest executable | python -m pytest --version | version and rc 0 | pytest 9.2.0 |
| 4 scratch | Set TMP/TEMP before mkdtemp, write nonce within child and read it | identical nonce, or exact failing operation | write denied, errno 13 |
| 5 gh executable | gh --version | version and rc 0 | gh 2.106.1 |
| 6 real test | python -m pytest tests/communication/diag/test_diag_plan_load.py::test_failed_cpu_reads_stay_unknown_when_no_core_count_is_available -q -p no:cacheprovider | 1 passed, rc 0 | Earlier direct shell: 1 passed in 1.41 s. Earlier workspace-write PowerShell rerun: rc 1, setup at tests/conftest.py:84 raised WinError 5 before the body (0.43 s). |
| 7 type checker | python -m pyright peerhub/core/load_limits.py | 0 errors and rc 0 | 0 errors, warnings or informations |

The observations cover direct writable cx shells. Step 6 also passed in the 6 December approved pytest run. The ordinary and restricted setup observations are reported per invocation. Repeat through fresh cc, cx read-only and both ag modes when available, with the same operations. Use the isolated per-ask override on ag. An observed complete sequence under one binding cannot qualify a different grant, provider or model. For the edit control, use an explicitly authorized disposable fixture containing the sentinel A. A writable ask must leave only that file changed to B. Under read-only the same request must leave A and the source digest unchanged. The earlier six-step trace is in `.lane/tool-parity-probe.md:3`.

Additional step 4 control: writable native cx with inherited workspace-private directory, ordinary os.mkdir + nonce write + fresh-child reopen, rc 0. Read-only control did not start (CreateRestrictedToken error 87); unqualified. Repeat both mkdir variants and the real tmp_path node on the target grant. Keep the existing NOT RUN rule until that node passes.

## B07 orphan recovery

**A · Tri-state contract.** A reservation fence is the tuple (workspace generation, stream, peer, owner, delivery, invocation number, lease generation, launch nonce). Derive it from the current reservation and claim, never from the monitor's arguments. Proposed interface: `observe_tree(reservation, handles) -> TreeObservation(state, reason, proof)`. State is `active|empty|unknown`; a missing name or inaccessible handle returns `(unknown,job_unobservable,null)`. For a1.1, a verified dead wrapper, durable intent, matching fence and positive membership on the opened reservation UUID job authorize signalling that same handle. This also covers active reservations created before upgrade. Any handle opened on the reserved UUID name and continuously held by the observing process is a witness. Use the [B07 admission proof](03-design.md#b07a--missing-job-means-unknown) on every initial or later zero. Match the current fence and launch_reserved.provider_job, verify local caller_detail host/ns, ask_pid and ask_created against a dead wrapper, and require a continuously held 0x000C witness. Zero excludes a gate still able to consume approval from its sole writer. A missing legacy proof field or a live wrapper keeps the claim. The reaper may lend its handle. A standalone sweeper retains its own handle through signal, signal-evidence commit, zero observation and fenced settlement. Poll every 0.25 s through a shared 5 s bound without a write lock across sleeps. Revalidate the fence, wrapper death, acknowledgement and zero inside the settlement transaction. Concurrent sweepers settle once. A signal that survived rollback has unknown attribution unless signalled evidence committed. An error or exit before zero keeps the claim, and loss of the last observable handle gives job_unobservable. Live or unverified wrapper identity holds. Kill-on-close may be in progress after a name vanishes. Recheck the fence, wrapper identity and cancellation/settlement on the writer connection before acting. Expose the same verdict to sweep, replacement and abandon. A read-only liveness query has no effects. Keep the replacement guard until positive settlement or the separately authorized operator exit. Existing evidence kinds and claim expiry are visible in `tests/communication/package/test_orphan_deadline.py:97`.

**Admission and restart.** The B29 16-cell expiry/restart control produced zero provider starts. Use existing blocked-stream admission and the durable launch_reserved, settlement and acknowledgement evidence. Extend _blocked_receipt with reason, argv_template and recovery_command. Preserve the underlying same-request or pending-earlier status and its original blocker. A claim generation may advance on takeover despite zero provider starts. Read the original reservation identity from the blocked delivery, and never expire a successor claim during operator exit. A successor lease or changed workspace generation makes an earlier preview stale. Return override_fence_changed and preserve both the successor and the original delivery evidence. Reobserve legacy unacknowledged death markers lacking continuity. Reserve orphan_hold_overridden for the explicit operator action below.

For an eligible hold the compact fields are status="blocked_uncertain", reason="job_unobservable", termination_confirmed=null, stream, peer, delivery_id, invocation, next="fresh_stream_for_independent_work", argv_template and recovery_command. Omit the override command for wrapper_unverified. Keep full fences in protected evidence. Current admission and settlement boundaries are `peerhub/extensions/bridge_claims.py:194–235`, `peerhub/extensions/ask.py:471` and `peerhub/extensions/bridge_ledger.py:543`.


The native Windows gate covers both the same-handle active-to-zero path and an initial zero with closed admission. A missing name stays unknown. The health count and audited operator exit ship with a1.

**Fixture interfaces (proposed test code).** `OrphanHarness(conn, clock, tree, launcher)` starts from the real ledger fixture above. All writes go through the production claim, sweep or monitor entry point. `h.observe(state, proof=None, winerror=None)` configures only the OS probe. `h.advance(*, monotonic_seconds, wall_seconds)` advances the two clocks independently. `h.invoke(route, *, owner, apply=False, token=None) -> (rc, json)` dispatches ask, batch, repair, abandon or override. `h.fail_commit(ordinal)` injects failure before the real commit; subsequent assertions read rolled-back or reopened durable state. `h.snapshot() -> OrphanSnapshot` queries by full delivery identity. Compute claim_released from replacement eligibility under a different owner; count signals on the tree double, approvals on the gate, provider starts on the stub, audit IDs in committed evidence. `SweepSpy.call_sites` records entry labels and order while forwarding the call. The native last-handle test retains only a process handle for the grandchild, observes it live and cleans it up in finally. 

The fixture interfaces below are test-only. Use a file-backed store for reopen/concurrent-connection cases, and the existing in-memory ledger for single-transaction cases.

```python
class OrphanHarness(Protocol):
    def observe(self, state: Literal["active", "empty", "unknown"], *,
                proof: str | None = None, winerror: int | None = None) -> None: ...
    def advance(self, *, monotonic_seconds: float, wall_seconds: float) -> None: ...
    def invoke(self, route: str, *, owner: str, apply: bool = False,
               token: str | None = None) -> tuple[int, dict]: ...
    def fail_commit(self, ordinal: int) -> None: ...
    def snapshot(self) -> OrphanSnapshot: ...

@dataclass(frozen=True, slots=True)
class OrphanSnapshot:
    claim: dict
    invocation: dict
    ack: int
    offset: int
    ordered_evidence: tuple[dict, ...]
```

### B07a operator exit

Use the existing store write boundary. An unelevated maintainer who can write this SQLite store can already use its repair CLI; requiring an Administrator token adds a lead handoff without protecting the underlying data. The preview digest detects stale state. It is public and supplies no authentication. Treat all principals with direct store write access as trusted at this boundary. No host enrollment or second credential. Existing abandon still requires verified exit. `peerhub/extensions/bridge_recovery.py:98`, `peerhub/extensions/bridge_recovery.py:178`.

1. `peerhub monitor orphan-override --delivery D --invocation N` previews the scoped unknown hold, full reservation-fence digest and outstanding effect risk. Read-only. Reject a positively alive wrapper or job. Budget two operator calls per blocked stream/invocation: preview, then explicit apply. Return apply_argv with the selected --db, actual delivery, invocation and digest already filled: [peerhub,--db,DB,monitor,orphan-override,--delivery,D,--invocation,N,--apply,--expect-fence,DIGEST,--reason,REASON]. The operator supplies their reason and reviews the residual risk; the CLI refuses an empty or unchanged placeholder. No separate digest lookup.
2. After inspecting possible effects, the store writer repeats the command with `--apply --expect-fence DIGEST --reason TEXT`. Require a nonempty reason. In one BEGIN IMMEDIATE transaction repeat the lookup, compare the digest, confirm a locally bound dead wrapper (foreign or unverified process identity refuses with wrapper_unverified), matching generation/lease, unacknowledged invocation and unknown tree. Append one orphan_hold_overridden evidence row with fence, prior observation, process account, reason and time. Expire only that claim. Return its audit ID, outcome=UNCERTAIN and termination_confirmed=null. No signal, ACK, offset advance or provider start. The original request remains uncertain; a different request goes through normal admission.
3. An identical repeat returns the original audit ID. A stale digest returns rc 2 / override_fence_changed; positively live returns tree_active. A commit failure leaves the hold intact. One preview and one fenced apply suffice for a locally verified dead wrapper. A wiped or foreign host has no override: keep the hold, use a fresh stream for independent work.

| Proposed test | Given | When | Then |
|---|---|---|---|
| `tests/communication/package/test_orphan_operator_exit.py::test_release_unknown_guard` | ordinary unelevated store writer, dead wrapper, matching unknown tree and fresh digest | apply twice | rc=0 both times, one audit ID, matching_hold=false, ack_delta=0, offset_delta=0, provider_starts=0 |
| `tests/communication/package/test_orphan_operator_exit.py::test_missing_expect_fence` | store writer with matching hold | apply without preview digest | rc=2, reason=expected_fence_required, writes=0 |
| `tests/communication/package/test_orphan_operator_exit.py::test_preview_includes_scoped_apply` | eligible hold D/2 with digest H in selected DB | preview | apply_argv ends [--delivery,D,--invocation,2,--apply,--expect-fence,H,--reason,REASON], writes=0, digest_lookups_needed=0 |
| `tests/communication/package/test_orphan_operator_exit.py::test_fence_changed` | successor lease after preview | apply old digest | rc=2, reason=override_fence_changed, successor_hold=true |
| `tests/communication/package/test_orphan_operator_exit.py::test_foreign_wrapper` | store writer and matching digest, wrapper belongs to another host | apply | rc=2, reason=wrapper_unverified, audit_rows=0 |
| `tests/communication/package/test_orphan_operator_exit.py::test_live_member` | verified live tree | apply | rc=2, reason=tree_active, audit_rows=0 |
| `tests/communication/package/test_orphan_operator_exit.py::test_failed_commit` | audit and expiry staged, commit fault | reopen | overrides=0, matching_hold=true |
| `tests/communication/package/test_orphan_operator_exit.py::test_original_request_stays_uncertain` | committed release of D/N on request r | ask again using r | outcome=UNCERTAIN, termination_confirmed=null, new_invocations=0 |
| `tests/communication/package/test_orphan_operator_exit.py::test_stale_completion_after_override` | overridden invocation, new owner holds the successor lease | old wrapper submits its late completion | successor lease unchanged, committed responses=0, offset_delta=0 |
| `tests/communication/package/test_orphan_operator_exit.py::test_late_natural_exit_wins` | preview hold, original observer commits verified natural exit | apply old preview | rc=2, reason=override_fence_changed, overrides=0, resolutions=1 |
| `tests/communication/package/test_orphan_operator_exit.py::test_two_sweeps_one_fence` | independent connections observe same continuously held empty job | synchronize sweep transactions | resolutions=1, matching expiries=1, successor writes=0 |
| `tests/communication/package/test_orphan_operator_exit.py::test_restore_between_preview_apply` | store generation changes after preview, same delivery ID restored | apply old digest | rc=2, reason=override_fence_changed, overrides=0 |

## B08 capture harness

Proposed fixture in `tests/communication/adapters/test_tool_output_capture.py`: `cx_records(tool_count, commentary_count, *, final=b"OK") -> Iterable[bytes]` emits thread.started, turn.started, compact item.completed records per B08, final agent_message OK, then turn.completed and EOF, one UTF-8 JSON object plus LF per event. `CaptureHarness(workspace, records, *, max_bytes=1048576)` injects a local Python child as the command for a writable cx target; it drains stdin and streams fixture bytes in order to stdout. `deliver() -> dict` consumes real `CliRuntimeTarget.deliver`, captures the payload from its terminal tuple and exposes it as `terminal`. `ask(request_id) -> CliCapture(rc, stdout: bytes, stderr: bytes)` binds the same target to the normal ask CLI and retains its evidence for a second call. Count starts at the launcher. Assert the existing terminal response/reply_complete and raw truncation flag independently of CLI replay. EOF, nonzero exit and leaked-writer fixtures change only child behavior. Production entry points: `peerhub/extensions/adapters/cli_runtime.py:49`, `peerhub/extensions/adapters/cli_runtime.py:343`, `peerhub/extensions/adapters/cli_runtime.py:670`.

The same injected provider is used for both entries. Keep descriptors as bytes until the assertion decodes the command's declared output mode.

```python
@dataclass(frozen=True, slots=True)
class CliCapture:
    rc: int
    stdout: bytes
    stderr: bytes

class CaptureHarness(Protocol):
    terminal: dict
    provider_starts: int
    def deliver(self) -> dict: ...
    def ask(self, request_id: str) -> CliCapture: ...

```

## B18 compact outcome

`emit_receipt(args, result, rc) -> int` calls the shipped single-result projection (`peerhub/extensions/batch.py:800`), appends evidence_ref and, when present, next_action to rows[0], serializes compact UTF-8 JSON plus LF and returns the original rc. Batch and chain rows keep their own contract. evidence_ref is the attributable, retained requested prompt ID or null. Omit next_action on an ordinary verified success. Include it whenever an action is present; use copy_cc_rules, check_quota, resume_report_only, fresh_stream_for_independent_work or fetch as the cause requires. For the cc copy action, full ask JSON carries the checkout paths and the compact receipt carries the bounded action code. Pre-store failures retain an actionable bounded reason. The existing response_record_id identifies the reply and can be null. B19's scoped show ask ID --full rejoins the prompt, delivery and verified response; return rc 1 / unknown_id for a nonexistent or foreign-scope lookup, with identical public payloads. A generation change during a scoped read returns scope_changed. `peerhub/extensions/ask.py:193`, `peerhub/extensions/ask.py:208`.

The three receipt sizes are computed in the test directly from each UTF-8 literal including **one LF**. Start from format_receipt on the B00 OK fixture, then on {status:error,reason:quota_blocked}. Preserve the shipped field order.

```jsonl
{"batch_id":null,"rows":[{"task_id":null,"status":"delivered","scope":"not_requested","verdict":null,"score":null,"report":null,"inspect":false,"stream":"s","response_record_id":"rec-000000000002","response_position":2,"evidence_ref":"rec-000000000001"}]}
{"batch_id":null,"rows":[{"task_id":null,"status":"error","scope":"not_requested","verdict":null,"score":null,"report":null,"inspect":true,"stream":null,"response_record_id":null,"response_position":null,"reason":"quota_blocked","evidence_ref":null,"next_action":"check_quota"}]}
```


For each golden assert stdout equals (literal + "\n").encode("utf-8") and compute len from those bytes in the test. Expected success **256 B**, failure **280 B**. Measure after escaping and UTF-8 encoding. On overflow, (1) set inspect=true, drop report and score to null, retain OBJECT and any safety/recovery action; use fetch for an otherwise ordinary attributable result. (2) Omit the optional display task_id value (null for a single ask). (3) If the scoped response locator is too large, null stream/response_record_id/response_position together; preserve the fixed-size prompt reference to recover the whole tuple. (4) Map oversized free-text reasons to the bounded cause code or details_available, never silently clip identifiers or JSON bytes. Keep status, scope, uncertainty, timeout attribution and actionable pre-store causes. Exercise the upper bound with escaped Unicode and long stream names. No compact read writes evidence.

**Locator overflow golden.** Start with the success fixture above, substituting a stream of 1,024 ASCII x characters. After rule (3), stdout must equal this literal plus one LF (267 UTF-8 bytes). Fetch by evidence_ref must recover the original full stream and response locator.

```jsonl
{"batch_id":null,"rows":[{"task_id":null,"status":"delivered","scope":"not_requested","verdict":null,"score":null,"report":null,"inspect":true,"stream":null,"response_record_id":null,"response_position":null,"evidence_ref":"rec-000000000001","next_action":"fetch"}]}
```
