# Phase E · lead dispatch and release close-out

7 December 2026 · design for the 0.33.0 checkout. The owner has activated the #681 build. A lead should be able to submit a lane, send it more work and leave. The next lead turn should need only the completions and decisions that accrued in the meantime.

## What cost the lead a turn

| Pain | Cause | Evidence from Phase D and the three cuts |
|---|---|---|
| A peer or PR occupies the lead until it finishes | Row 101 uses a foreground wait of at most ten minutes because the host reaps background shells. A shell PID carries neither ownership nor proof of delivery. | Peer asks took 10–60 minutes. CI commonly occupied a ten-minute wait per PR. One CLEAN PR with auto-merge enabled still required a manual merge. |
| New instructions require another lead turn | Busy streams have a single active turn and no durable next message. Restart loses the lead's reminder. | Three same-context follow-ups elsewhere avoided re-briefing. One writable cx ask left files and lost its final reply. |
| The lead reconstructs the result and its cost | Dispatch handles, prompt IDs and reply IDs have different readers. Short hand-backs and usage are available through different views. | `show ask write-D3-1452@2 --full` failed with `unknown_id`. The lead parsed JSON. One cx turn used about 7M input tokens with lead C-7D at 15%. |
| Lane setup and CI repair are manual | Personal scripts encode worktree placement, adapter permissions and only part of the repository's checks. D3 takes an external scratch parent supplied by the lead. | One relative path nested a worktree. Missing generated outputs, registration gates and strict Pyright cost three CI retries. Restricted cx could not run scratch-dependent tests. |
| Both leads can admit the same spare capacity | Chat notices and a free-RAM reading do not reserve a peer slot across workspaces. | Starts depended on peer caps, an 8 GB free-RAM floor and pause notices from the other lead. |

## Lead experience after Phase E

The lead submits a lane and leaves while the peer works and CI runs. If the stream is busy, the lead stages the next instruction once with `peerhub followup`. The worker resumes that conversation when it is ready. At the next lead turn, `peerhub inbox` shows finished work, holds and PRs needing a merge decision across the workspace.

## Packages

Tests below are proposed pins unless identified as existing. Owned files are implementation reservations. Each behavior PR carries its requirement and changelog entry. The integrator serializes CLI registration, help snapshots, integration hashes and the two extension-module lists across PRs. Follow the independent-review rule in [CONTRIBUTING](../../../CONTRIBUTING.md#releasing).

### E1 · PeerHub-owned runs and completion inbox

**Lane** · P1 · L · cx.effort · one independent safety/data-loss review. **Depends on** row 101 approval for operational rollout.

**Decision.** Submit a trusted, caller-owned `peerhub run submit` request to a host-managed PeerHub worker. Commit the request, immutable ask parameters, workspace generation, caller and idempotency key before returning a run ID. The host operator registers a per-user Windows Task Scheduler task under the caller's account to start the worker at logon and restart it on failure. After lead teardown and worker restart, the run must survive or reach a durable hold without a second provider start. Qualify that boundary on the target host before making detached dispatch the lead default. Plain interactive asks keep their foreground contract. If the service is unavailable, report the pending state and offer an explicit foreground run for unclaimed work.

Claim work atomically under a fenced lease. Persist the invocation ID before provider start, then settle from the existing bridge receipt. On restart, reclaim certainly unstarted work and reconcile started work against the invocation and process evidence. Ambiguous delivery goes on hold, especially for writable asks. An expired lease alone cannot authorize replay. Respect the existing store caller-ownership procedure and stream admission rules.

`peerhub inbox` reads the caller's unread completions and holds across that caller's lanes in the selected workspace. Each row carries run ID, stream, outcome and next action. Explicit acknowledgement advances a durable cursor. Optional `await --after CURSOR --timeout N` checks committed records before and after subscribing to completion signals. A missed wake or lead restart can be recovered from the cursor. The lead normally returns immediately and checks the inbox at its next entry. No shell poller or per-lane lead turn is required.

**Tests** · `test_submit_retry_returns_same_run`, `test_denied_breakaway_lead_teardown_then_worker_restart_windows` (deny breakaway on the target host, tear down the lead job after provider start, then restart the worker and assert run survival or a durable hold with exactly one provider start), `test_lost_worker_after_provider_start_holds_without_replay`, `test_inbox_cursor_recovers_missed_wake_in_caller_scope`.

**Owned files** · new `peerhub/extensions/run_worker.py`, `peerhub/cli/run_cmd.py`, the reaper launch in `peerhub/extensions/bridge_ledger.py` and Windows job controls in `peerhub/extensions/win_job.py` (with `peerhub/extensions/process_tree.py` for tree ownership), run-store migration and `tests/communication/package/test_run_worker.py`. Keep process ownership and completion settlement in this lane.

### E2 · Durable follow-up on a busy stream (#681, B33)

**Lane** · P1 · L · cx.effort · one independent data-loss review. **Depends on** E1's worker wake and fenced delivery interface. Queue storage and state tests can start immediately.

**Decision.** `peerhub followup STREAM --prompt-file F` snapshots the content in the selected caller/workspace, binds it to the stream generation and predecessor turn, and returns a durable queue ID. Accept while busy or after a clean finish. Staging, listing and cancelling unclaimed entries spend zero quota. Retry with the same request ID returns the same entry. Display IDs and states without echoing prompts into the inbox.

Signal the worker after every committed enqueue and stream settlement, including direct asks. On wake or worker restart, scan durable pending rows and recheck the latest terminal receipt. For an idle compatible stream, select the eligible FIFO prefix as one resume batch and mark it claimed atomically with the stream claim that direct asks acquire in `peerhub/extensions/ask.py:1067`. If a direct ask wins, leave every entry pending for the settlement wake. Messages arriving after the claim form the next batch. Check current stream health, grants, quota and pact at delivery. HEAVY requires explicit `--allow-heavy` covering each included entry. A blocked head holds the prefix and reports the reason. Claim and cancel race on the same state transition. Link each entry to the resulting prompt and terminal receipt.

On taint, uncertainty, changed generation or incompatible binding, retain the messages and emit a held receipt. List the pending text for its owner to inspect, cancel or explicitly re-brief on a fresh stream after checking partial writes. Never convert an ambiguous submission into an automatic new turn. A restart before claim resumes the queue. A restart after claim uses E1 reconciliation. A new lead call is unnecessary for delivery while the worker is healthy.

**Tests** · `tests/communication/package/test_followup_queue.py` · `test_idle_enqueue_races_direct_ask` (exercise both claim orders through `ask.py:1067` and assert one initial provider start. When the direct ask wins, assert all entries remain pending and settlement produces exactly one resume in FIFO order), `test_staging_spends_no_quota`, `test_clean_terminal_drains_fifo_prefix_as_one_resume`, `test_cancel_racing_claim_has_one_winner`, `test_restart_after_claim_never_double_sends`, `test_heavy_without_consent_holds_prefix`, `test_uncertain_writable_turn_retains_followups`.

**Owned files** · new `peerhub/extensions/followup_queue.py`, `peerhub/cli/followup_cmd.py`, queue migration, shared claim and settlement wiring in `peerhub/extensions/ask.py` and the named test file. E1 owns the worker hook.

### E3 · One result command for every returned ID

**Lane** · P1 · S · cx.effort · one independent review of caller isolation. **Depends on** E1 for run-ID lookup only.

**Decision.** `peerhub result ID` accepts a prompt, linked reply (including `write-D3-1452@2`) or run ID. Resolve the exact stored relation under the same caller and workspace-generation checks as `show ask`. Reuse its verified-response proof. Ambiguous, partial or unacknowledged evidence cannot yield a successful result. Foreign IDs receive the ordinary unknown-ID response.

Default text shows the short hand-back, verification, next action, canonical prompt ID and reported input/output/cache usage for this turn. Missing usage displays “unknown”. Running and uncertain runs show status and the recovery locator. `--full` returns verified reply content and `--json` exposes the same scoped fields for scripts. The inbox links directly to this command.

**Tests** · `test_result_prompt_reply_and_run_agree`, `test_foreign_reply_indistinguishable_from_unknown`, `test_partial_reply_shows_hold_without_body`, `test_short_result_keeps_reported_usage_and_unknowns`.

**Owned files** · `peerhub/cli/job_views.py`, `tests/communication/e2e/test_wait_job_views.py`.

### E4 · Remaining ag third-party cells (#686 → #676)

**Lane** · P2 · S · ag.sonnet and ag.opus probes, cx.effort evidence collation · CI only for evidence. **Depends on** explicit live opt-in and actual 3P-7D readmission after 10 Dec 09:23 KST.

**Decision.** Run the seven-step B01a probe separately for each binding × plan/writable grant. Record binding, version, grant, step results and redacted evidence. Writable needs 7/7 including scratch nonce read-back and gh rc 0. Plan needs 6/7 including gh rc 0 and the documented scratch errno 2. An unavailable or refused cell remains open. The 0.33.0 changelog supplies the shipped web and tool grants. Attach all four accepted cells, close #686, then reconcile the #676 checklist and close it on that evidence. [Probe contract](05-contracts.md) · [Cell criteria](appendix-conditional.md)

**Tests** · `test_3p_probe_evidence_covers_each_binding_and_grant`, `test_3p_plan_accepts_only_documented_scratch_failure`. Provider evidence comes from the four opt-in runs.

**Owned files** · binding-specific probe evidence beside the existing ag fixtures and `tests/tools/test_tool_probe_evidence.py`.

### E5 · Immediate release provenance check (#629)

**Lane** · P0 · S · cx.effort · one independent release/safety review for changes. **Depends on** none.

**Decision.** Start at the verifier entry points. Hosted resolution already raises `candidate_topology_required` without a bound plan. Existing `test_direct_without_plan` and `test_unsharded_local` both expect rejection. The latter proves refusal before acceptance, leaving the requested *positive* local unsharded verification uncovered.

Keep hosted and publish paths fail-closed. E5 owns the metadata producer in `tools/release_flow.py`. Add a diagnostic entry point, `python -m tools.release_flow verify-local --version V --ci-run-id N`. Before reading reports, resolve the exact checkout SHA and protected unsharded cell/job mapping from the trusted release policy. Query the selected repository's Actions run and job records before reading reports. Require the run's `head_sha` to match the checkout. For each required job, use the latest attempt in which that job ran up to the selected attempt. Jobs skipped by a partial rerun retain their earlier attempts. Verify all report stamps, required cases and digests through the common verifier. Missing trusted inputs fail closed. Local diagnostic success cannot mint a hosted publish receipt. Retain the existing missing-plan negative test for the implicit route.

**Tests** · `tests/communication/package/test_release_provenance_routes.py` · existing `test_direct_without_plan`, `test_unsharded_local` plus `test_verify_local_cli_builds_topology_from_actions_before_reading_reports` (invoke the command with fake Actions responses, check distinct effective attempts for rerun and retained jobs, reject a mismatched Actions SHA and reject missing job evidence even when reports agree), `test_explicit_local_unsharded_checks_every_report` (valid, wrong SHA/attempt, missing cell), `test_publish_rejects_local_unsharded_evidence`.

**Owned files** · `tools/release_ci.py`, provenance entry points in `tools/release_flow.py` and the named test file.

### E6 · Release ref identity, live-gate ancestry and dispatch visibility (#620)

**Lane** · P1 · XS · cx.effort · verification only. **Depends on** none.

**Decision.** Item 2 already posts `refs/heads/rel/ci-<sha>` to REST `git/refs`. On HTTP 422 the lookup must match exact ref, commit type and SHA. Other errors propagate. Item 3 already checks live gates for non-blocking OBSERVE and rejects transitive live ancestry in publish/invariant gates in `validate_package.py`. Exercise both protections and close the items against their evidence.

Accept row 115 for item 4. The normal path takes the returned run URL and retries transient visibility on that run ID. Keep the separate crash-before-state-write reconciliation parked under B14b. Reopen only with evidence of a duplicate candidate dispatch. A slow first read alone does not trigger that work.

**Tests** · existing `test_dispatch_pins_candidate_after_main_advances` and candidate-ref lifecycle cases. Run existing `test_blocking_live_gate` and `test_live_ancestor` for the validator. Record any uncovered branch or failure for separate triage.

**Owned files** · verification of `tools/release_flow.py`, `docs/m1_spec/tools/validate_package.py` and their existing tests only.

### E7 · Windows CI wall clock (#571, B16)

**Lane** · P1 · S · cx.effort · verification only. **Depends on** none.

**Decision.** B16 fired on 6 December. The original 50–55 minute runs justified the shard cutover. The changelog records same-SHA parity in run 47078210830 and retirement of the legacy matrix. The current workflow uses candidate shards, independent inventory, serial checks and merge jobs for full PR/main paths. Retain the protected base planner and required `ci-pass`.

Verify the full PR path exercises the union verifier and rejects a dropped or duplicated node. For a release-sized full-suite PR and its corresponding full-suite main push, read the completed Actions workflow runs. Record event, SHA, run ID, attempt, UTC `created_at` and `updated_at`. Compute wall clock including queue time as `updated_at - created_at` for each run. Require successful first attempts within 15 minutes each to close #571. Record reruns separately. If either misses, keep the issue open and identify the critical-path job for separate triage. The release timing command requires a PyPI publication timestamp. The ten-minute candidate result alone cannot close the issue.

**Tests** · existing `test_shard_union_detects_dropped_and_duplicate_ids` and inspection of the full PR/main dependency path from shard merge to `ci-pass`. Attach both run IDs and elapsed times at close-out.

**Evidence only** · Inspect `.github/workflows/ci.yml`, `tools/ci_platform.py` and `tests/communication/package/test_release_shards.py`. The shipped shard cutover is complete.

### E8 · One repository pre-PR command

**Lane** · P1 · M · cx.effort · CI only for the developer command. **Depends on** none.

**Decision.** Extend `python -m tools.ci_local pre-pr --base origin/main`. Classify committed, staged, unstaged and untracked files. Regenerate the repository's generated outputs from their sources, including CLI help/command inventory, guidance and lessons references, applicable integration snapshots and the M1 seal on spec changes. Report the changed paths. A second run on the same tree produces identical bytes. Review intended API/hash changes against their source before accepting a new baseline. Never bless a missing registration or lower a ratchet to turn a check green.

Run the help golden, recovery registry, generated-doc freshness, integration-manifest hash, architecture/extension registration and provider-branch ratchet gates, strict `python -m pyright` for code, and the brief's focused test nodes. Preserve the prose route for prose-only changes. Return the first actionable failure and a summary of remaining checks. A restricted writer records each unavailable check as NOT RUN for the lead's host run before PR. Put the command and named tests in the writer role immediately so hand-written briefs also inherit it.

**Tests** · `test_pre_pr_regenerates_idempotently`, `test_pre_pr_rejects_unregistered_recovery_and_extension`, `test_pre_pr_reports_pyright_and_manifest_failure`, `test_incomplete_sandbox_run_requires_host_completion`.

**Owned files** · `tools/ci_local.py`, `docs/roles/implementer.md`, `CONTRIBUTING.md`, new `tests/tools/test_pre_pr.py`.

### E9 · Per-ask Windows cx scratch

**Lane** · P1 · M · cx.effort · one independent filesystem-safety review. **Depends on** none.

**Decision.** Before launching a writable cx ask on Windows, allocate a unique ACL-inheriting child under an operator-approved external parent. Respect an explicitly configured valid parent. Validate absolute resolved paths against the source checkout and worktrees, reject reparse components and verify access under the restricted token. Set `PEERHUB_TEST_SCRATCH` to this invocation's scratch child and grant that same absolute child via `--add-dir` on fresh launches and `sandbox_workspace_write.writable_roots` on resumes. Use D3's existing fixture. Read-only asks receive no extra grant.

Record the allocation with its invocation. Remove only that verified child after worker and descendants exit. Retain on ambiguous liveness for operator inventory. If allocation or restricted-token access fails, report scratch unavailable and affected tests NOT RUN, then hand them to the lead.

**Tests** · extend `test_cx_scratch.py` with `test_writable_scratch_grant_matches_env_on_fresh_and_resume` (launch through both paths, check exact argv roots and child env, preserve other grants, exclude stale scratch), `test_two_writable_asks_get_disjoint_external_grants`, `test_readonly_ask_gets_no_scratch`, `test_cleanup_holds_live_or_replaced_child`. Qualify an actual `tmp_path` read/write from the Windows restricted token.

**Owned files** · `peerhub/extensions/adapters/cx.py`, cx launch wiring in `peerhub/extensions/adapters/cli_runtime.py`, `docs/adapters/cx.md`, `tests/communication/package/test_cx_scratch.py`.

### E10 · Cross-workspace start limits

**Lane** · P1 · M · cx.effort · one independent safety review. **Depends on** both workspace owners for activation.

**Decision.** Put a versioned, host-local pact at an agreed path readable by both leads. Owners set participating workspace IDs, peer and total caps, minimum free RAM per start (initially 8 GB), pause reason and expiry. Keep prompts, account credentials and store contents out of it. Use a shared admission lock and durable slot reservations keyed by workspace and invocation. Inside the lock, re-read policy, capacity, live reservations and free RAM before reserving a start. Concurrent starts must see each other's reservations. Release against verified exit. Reconcile stale reservations by process identity and hold on uncertainty.

`peerhub diag --plan` previews the same decision and reason without reserving. Recheck on every dispatch, including a queued resume. Defer starts on pause, stale/invalid configured pact or insufficient RAM. Running jobs may finish. An installation outside the pact keeps existing admission. E14 measures the local test-worker limit independently.

**Tests** · `test_two_workspaces_cannot_claim_last_slot`, `test_plan_and_dispatch_agree_on_pause_and_ram`, `test_expired_pact_defers_and_live_reservation_survives_restart`.

**Owned files** · `peerhub/extensions/dispatch_policy.py`, `peerhub/cli/diag_cmd.py`, new `tests/communication/package/test_workspace_pact.py`.

### E11 · Lane dispatch, briefs and merge handoff

**Lane** · P1 · M · cx.effort · one independent safety review for worktree and grant handling. **Depends on** E1, E3, E8, E9 and configured E10 admission.

**Decision.** `peerhub lane dispatch --role writer|reviewer` resolves the approved sibling worktree root to an absolute path before creating anything. Reject a destination inside any checkout, an occupied branch or an existing unrelated directory. Writers start from a refreshed, recorded origin/main SHA. A reviewer reads the exact proposed head with its base SHA recorded. Persist branch, worktree, prompt/result IDs and verification status in the lane receipt. Retrying the same dispatch reconciles its recorded setup before starting an ask.

Render the role, scope, owned files, applicable grants and hand-back contract. Include E8 and focused nodes in every writer brief. List exact allowed commands for cx and qualified writable ag. Render “no shell commands” for file-reader-only ag grants. Reviewers get the read-only grant. Show the lead the result locator at submission. Keep commits, push and merge with the authorized lead.

For an authorized PR, use GitHub auto-merge where available and release the lead. At next inbox entry, reconcile tracked PRs in one bounded read. Record merged SHA, failed checks, policy blockers or a single manual action. If CLEAN still has auto-merge enabled and required checks have completed, offer the authorized lead a normal merge against the expected head after review checks. For workspace-env, record manual merge required immediately. Re-read head and rules before acting. Never bypass reviews or infer merge from CLEAN.

**Tests** · `test_lane_rejects_nested_worktree_before_git_add`, `test_dispatch_retry_reuses_recorded_worktree`, `test_brief_matrix_matches_role_grants_and_pre_pr`, `test_clean_unmerged_and_auto_merge_unavailable_surface_once`, `test_changed_pr_head_invalidates_merge_action`.

**Owned files** · new `peerhub/cli/lane_cmd.py`, `tests/communication/package/test_lane_dispatch.py`, `docs/collaboration.md`. E1 owns the inbox projection hook.

### E12 · Versioned ag refusal evidence (#504)

**Lane** · P2 · S · cx.effort with an ag capture. **Depends on** explicit opt-in for a fresh live probe.

**Decision.** Items 2–4 shipped. The classifier already accepts a validated failed terminal's direct `result.error` or the first nonblank stderr line. Inspect retained redacted evidence first. If needed, make one authorized read-only attempt on a binding already reporting quota exhaustion. Record agy version, descriptor, exit status, ordered step types and indices, and the redacted terminal fields. Extend recognition to a reported `error_message` step only if that trace establishes its source and pre-work meaning. If the shape never appears, record the probe outcome and leave that classifier change open.

**Tests** · Replay the captured refusal through the adapter. A tool step, gap, truncation or quota text solely in response content must never settle as a pre-work refusal.

**Owned files** · `peerhub/extensions/adapters/ag.py`, the ag adapter regression fixtures and the versioned probe record under `docs/model-profiles/`.

### E13 · Matched profile measurements (#551)

**Lane** · P2 · M · cx.effort owns scoring. **Depends on** explicit live opt-in, available bindings and quota for measured cells.

**Decision.** Decide whether Sol xhigh earns a hard-review slot over high. Pin model, CLI version, task, grant, grader and time limit, then run one clean hard pair. Repeat the Hydrogen High regex case and compare the ag effort bindings against the same frozen rubric. Record score, elapsed time, reported usage and effective model/effort. Run one hard case per admitted ca/oa/ga binding or mark it availability-only. Reject corrupt runs and label inconclusive cells. Record a routing decision only where comparable scores support it. Item 5 already shipped.

**Tests** · Replay the hard and regex graders on retained answers, check binding provenance for each scored cell and exclude corrupt or PONG-only records from quality comparisons.

**Owned files** · `docs/benchmarks/profiles-hard-2026-11-10/`, `docs/benchmarks/profiles-top-2026-11-10/` and the comparison record in `docs/model-profiles/`.

### E14 · Local test-worker limit (#586)

**Lane** · P2 · S · cx.effort measurement owner. **Depends on** an isolated local test environment and an agreed window with active lanes.

**Decision.** Freeze SHA, host, environment and test node list. Compare one and two concurrent test workers, first idle and then under the same recorded peer-lane load. Use disjoint scratch and stores. Run each cell twice in reversed order. Record wall time, idle waits, peak memory or pressure, worker count and flaky reruns. Recommend the fastest repeatable cap that respects the host RAM floor and preserves outcomes. Retain serial execution if the evidence is inconclusive.

**Tests** · Verify identical collected and completed node sets and outcomes in all cells. Count setup, waiting and reruns in elapsed time.

**Owned files** · new `docs/benchmarks/local-test-scheduling.md` and the measured worker-limit guidance in `CONTRIBUTING.md`.

### E15 · Pinned bytes across checkouts (#587)

**Lane** · P2 · M · cx.effort · independent release review. **Depends on** none.

**Decision.** Inventory each digest producer and verifier. Migrate hashes only after reproducing a pin failure on a supported checkout. For logical text, normalize CRLF to LF at both ends and set tracked text to LF in Git. Review the normalization diff against the inventory. Preserve raw-byte contracts for the M1 seal, its four CRLF CSVs, packaged schema copies, binaries and release artifacts. Exercise the affected gates in fresh LF and Windows autocrlf checkouts at the same SHA.

**Tests** · Both checkouts must reproduce logical-text pins and match the frozen raw bytes. A content edit must invalidate a text pin, and a one-byte edit must invalidate a raw pin.

**Owned files** · `.gitattributes`, affected pin generators and verifiers identified by the inventory, `tests/communication/package/test_integration_manifest.py`, checkout coverage in `.github/workflows/ci.yml` and the byte contract in `CONTRIBUTING.md`.

### E16 · Terminal receipts and phase usage (#589)

**Lane** · P2 · M · cx.effort. **Depends on** none for the fake-worker probe.

**Decision.** Launch a Python fake worker through the client path with layered user/project settings. Emit a startup warning on stderr and one JSON response on stdout, then repeat with deliberately merged descriptors. Count parses, reads and starts. Change receipts only for a reproduced client symptom or an identified usage decision that requires phase-level attribution. Preserve separate streams through parsing and emit a bounded, redacted terminal receipt with exit status and truncation flags. Malformed output gets one actionable failure. Record readiness and work usage by attempt and phase so the result reader can attribute retry costs. Preserve unknown readings and count each reported meter once.

**Tests** · Split streams yield one valid result and one start. Merged or oversized output yields a bounded diagnostic without automatic replay. Two readiness attempts and one work turn retain their distinct meters, including a missing meter.

**Owned files** · `peerhub/extensions/adapters/cli_runtime.py`, `peerhub/cli/ask_receipts.py`, the readiness and work meter producers and `tests/communication/package/test_receipt_budget.py`. Coordinate result fields with E3.

### E17 · Authenticated G3 capture (#591)

**Lane** · P2 · M · cx.effort · independent release-trust review. **Depends on** a release operator provisioning a trusted capture key for rollout. The local proof uses a disposable key pair.

**Decision.** Roll out signing only when a named audit consumer needs authenticated G3 evidence. Have the trusted capture process collect quota and JUnit evidence itself and sign a manifest binding both sets of digests to repository, candidate SHA, run, attempt and capture time. Pin the accepted public key outside the submitted bundle. Verify signature, scope, freshness and digests before accepting evidence at both run and publish. Exercise the full path locally with a test trust root. Preserve G3's observational gate semantics.

**Tests** · Accept an authentic capture at both entry points. Invent zero readings for real mapped pools and refresh every unsigned hash. Both paths must reject that bundle, altered JUnit, a substituted signer and a replay for another candidate.

**Owned files** · `tools/live_gate.py`, G3 evidence checks in `tools/release_evidence.py`, release run/publish wiring and `tests/communication/package/test_release_flow.py`.

## Execution order and owner decisions

1. Start E5 immediately alongside E1's host-lifetime qualification and E8. Fill free slots from E6 verification, E7, E9 and E10 without exceeding the current pact. Release reviews use an independent ag.effort reader where admitted. Reserve cc for owner decisions.
2. As soon as E1 fixes the scoped run ID, claim and completion interfaces, develop E2 and E3 in parallel. Prioritize E2 for integration. Land shared migrations in E1 → E2 order. E3 can ship prompt/reply lookup before enabling run IDs. Integrate E10 at the shared start boundary before enabling cross-workspace starts.
3. E4 takes the first admitted, opted-in 3P window independently. E11 can render briefs against E8 while waiting for E1/E3/E9, then qualify one writable lane and one read-only review through the normal entry point. Group clean results into one lead handoff. Wake the lead for holds, review findings or a merge decision.
4. Reserve starts for E5, E1 and then E2. Use spare slots for E12/E13 within their own opt-in budgets and schedule E14 in a separate measurement window. E15 can inventory pins immediately and land checkout coverage after E8 baseline changes. Start E16 with the offline probe. Develop E17 against local keys. Apply the E15–E17 decision gates before migrating hashes, integrating receipt fields after E3 or rolling out signing after E5, respectively. None of E12–E17 gates E1, E2 or E5.

| Owner decision (workspace ledger rows 119–122) | Agreed disposition |
|---|---|
| Workspace ledger row 101 | Permit PeerHub-owned supervised dispatch by default after Windows teardown/restart qualification. Retain bounded foreground waiting as the explicit fallback and the ban on background shell pollers. Revise row 101 after qualification. Until then, exercise the worker in qualification only. |
| Cross-workspace pact | Both leads adopt one host-local authority, the existing peer caps and 8 GB start floor. Confirm the shared path, writers and pause expiry before activation. |
| Local unsharded support | Accept E5's diagnostic-only route if an independent local producer supplies the expected run metadata. Otherwise retain fail-closed rejection and record that the positive local request is outstanding. |
| Live and merge authority | Opt in to the four E4 cells after readmission. Keep manual merges under existing repository authorization, including workspace-env. No change to branch protection is needed. |

**Open evidence.** Rollout needs the Task Scheduler teardown/restart receipt. #629 needs a successful diagnostic through the E5 producer. #571 needs the paired PR/main workflow timings. These determine rollout or issue close-out. GitHub issue state and hosted timings were unavailable to this design lane.

**Carry forward.** E12–E17 take #504, #551, #586, #587, #589 and #591 into Phase E. Draft PR #506 stays parked until the external Engram WP6 receiver exists and its owner identifies the activity fields it consumes. [Conditional register](appendix-conditional.md)
