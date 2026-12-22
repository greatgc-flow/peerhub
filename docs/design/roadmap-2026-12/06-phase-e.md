# Phase E · lead dispatch and release close-out

## Current package status — 8 December 2026

Current baseline is `5b80943f66844eff85669a9a6c61ae82ceccd303`; latest release is v0.34.0, with later main changes distinguished in the [analysis](02-analysis.md#current-source-and-document-gaps--8-december-2026). Read the [residual implementation contract and RT catalog](#residual-implementation-contract--8-december-2026) with the current [requirements](01-requirements.md#current-residual-intake--8-december-2026) and [delivery order](04-plan.md#current-delivery-order--8-december-2026). Older prose below defines intended outcomes; the following table controls current implementation status.

| Package | Source status at frozen main | Remaining disposition |
|---|---|---|
| E1 | Qualification `RunStore` + fake-worker/native-host tool; #783 stage 2a candidate only | CI/integration repair, actual launcher, scoped inbox, Windows supervised-lifetime proof; RUN-1–RUN-3 |
| E2 | Queue storage/state helper merged in #781; no followup CLI or production bridge integration | Revise/receipts/bounds/migration, one bridge transaction, wake/settlement, real race/crash tests; I681-1–8 |
| E3 | Draft #782, absent from main; guessed run schema and failing candidate CI | Supported E1 lookup + scoped result proof; RESULT-1 |
| E4 | G cells done, accepted #722/#723 limitations recorded | Four 3P cells plus current #676 regression reconciliation; I686-1–4 |
| E5 | #747/#765 merged, #629 closed | Preserve existing diagnostic-only provenance contract |
| E6 | #620 verified and closed | B14b duplicate-dispatch trigger remains conditional |
| E7 | #571 verified and closed | Keep observed timing limits; no universal ≤15-minute claim |
| E8 | #750/#754 merged | Existing pre-PR tool is the verification authority |
| E9 | #763 merged | Later #759 child-subprocess/tempfile failure remains distinct |
| E10 | #769 merged | Shared host-pact activation/qualification not observed; OPS-1 |
| E11 | Design only; no `lane` CLI | Integrate after E1/E3 and existing E8–E10; LANE-1–2 |
| E12 | Direct-error parser/no-tool tests exist; missing versioned shape evidence | Only captured `error_message` proof; I504-1–4 |
| E13 | PONG, old hard/regex, saturated effort pilot and duplicate-model facts exist | Discriminating full stage 2 / cohort / grid; I551-1–9 |
| E14 | Test-isolation tooling exists | Target-host 2×2 matched measurement; I586-1–4 |
| E15 | #766/#774 merged | Preserve current logical-text/raw-byte distinction |
| E16 | #770 merged | Existing bounded terminal receipt and readiness/work meters; preserve unknowns |
| E17 | #771 merged | Named consumer + trusted signing rollout still conditional; OPS-2 |
| E18 | New residual contract below | Writable cc, enforced ag grammar/paths/Git effects, catalog; #755/#784/#787–#789 |
| E19 | Shipped #759 safeguards plus remaining incident evidence | Separate research capabilities and Windows child case |
| E20 | #506 candidate only and draft | ACT-1–ACT-5 plus named receiver; reduced single-stream scope |

Monitor remains owned by [design 08](08-monitor-tui.md), including its 50 tests and file ownership. Do not duplicate that design here. “Library/API present”, “candidate”, “implemented on main”, “released” and “qualified on a host/provider” are distinct states.

## Original Phase E package specifications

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

**Status 2026-12-23.** A foreground path exists: `ask --deliver-followups` sends this caller's queued entries after its own turn ([design](../followup-delivery-2026-12-22.md)). Detached delivery is still open.

**Decision.** `peerhub followup STREAM --prompt-file F` snapshots the content in the selected caller/workspace, binds it to the stream generation and predecessor turn, and returns a durable queue ID. Accept while busy or after a clean finish. Staging, listing and cancelling unclaimed entries spend zero quota. Retry with the same request ID returns the same entry. Display IDs and states without echoing prompts into the inbox.

Signal the worker after every committed enqueue and stream settlement, including direct asks. On wake or worker restart, scan durable pending rows and recheck the latest terminal receipt. For an idle compatible stream, select the eligible FIFO prefix as one resume batch and mark it claimed in the same production bridge writer transaction as the direct-ask claim. See the transaction, migration and revision contract below; the dedicated qualification DB callback alone cannot provide this atomicity. If a direct ask wins, leave every entry pending for the settlement wake. Messages arriving after the claim form the next batch. Check current stream health, grants, quota and pact at delivery. HEAVY requires explicit `--allow-heavy` covering each included entry. A blocked head holds the prefix and reports the reason. Claim and cancel race on the same state transition. Link each entry to the resulting prompt and terminal receipt.

On taint, uncertainty, changed generation or incompatible binding, retain the messages and emit a held receipt. List the pending text for its owner to inspect, cancel or explicitly re-brief on a fresh stream after checking partial writes. Never convert an ambiguous submission into an automatic new turn. A restart before claim resumes the queue. A restart after claim uses E1 reconciliation. A new lead call is unnecessary for delivery while the worker is healthy.

**Tests** · `tests/communication/package/test_followup_queue.py` · `test_idle_enqueue_races_direct_ask` (exercise both claim orders through `ask.py:1067` and assert one initial provider start. When the direct ask wins, assert all entries remain pending and settlement produces exactly one resume in FIFO order), `test_staging_spends_no_quota`, `test_clean_terminal_drains_fifo_prefix_as_one_resume`, `test_cancel_racing_claim_has_one_winner`, `test_restart_after_claim_never_double_sends`, `test_heavy_without_consent_holds_prefix`, `test_uncertain_writable_turn_retains_followups`.

**Owned files** · extend the existing qualification `peerhub/extensions/followup_queue.py`, add `peerhub/cli/followup_cmd.py`, queue migration, shared claim and settlement wiring in `peerhub/extensions/ask.py` and the named test file. E1 owns the worker hook.

### E3 · One result command for every returned ID

**Lane** · P1 · S · cx.effort · one independent review of caller isolation. **Depends on** E1 for run-ID lookup only.

**Decision.** `peerhub result ID` accepts a prompt, linked reply (including `write-D3-1452@2`) or run ID. Resolve the exact stored relation under the same caller and workspace-generation checks as `show ask`. Reuse its verified-response proof. Ambiguous, partial or unacknowledged evidence cannot yield a successful result. Foreign IDs receive the ordinary unknown-ID response.

Default text shows the short hand-back, verification, next action, canonical prompt ID and reported input/output/cache usage for this turn. Missing usage displays “unknown”. Running and uncertain runs show status and the recovery locator. `--full` returns verified reply content and `--json` exposes the same scoped fields for scripts. The inbox links directly to this command.

**Tests** · `test_result_prompt_reply_and_run_agree`, `test_foreign_reply_indistinguishable_from_unknown`, `test_partial_reply_shows_hold_without_body`, `test_short_result_keeps_reported_usage_and_unknowns`.

**Owned files** · `peerhub/cli/job_views.py`, `tests/communication/e2e/test_wait_job_views.py`.

### E4 · Remaining ag third-party cells (#686 → #676)

**Lane** · P2 · S · ag.sonnet and ag.opus probes, cx.effort evidence collation · CI only for evidence. **Depends on** explicit live opt-in and actual 3P-7D readmission after 10 Dec 09:23 KST.

**Decision.** Run the seven-step B01a probe separately for each binding × plan/writable grant. Record binding, version, grant, step results and redacted evidence. Writable needs 7/7 including scratch nonce read-back and gh rc 0. Plan needs 6/7 including gh rc 0 and the documented scratch errno 2. An unavailable or refused cell remains open. The 0.33.0 changelog supplies the shipped web and tool grants. Attach all four accepted cells to qualify #686, then reconcile the current #676 checklist. #676 also requires the #784/#755/#787–#789 and #759 dispositions; four cells alone no longer justify its closure. [Probe contract](05-contracts.md) · [Cell criteria](appendix-conditional.md)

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

**Decision.** Use the existing discriminating stage-2 benchmark protocol and the full I551-1–9 intake below. The clean Sol xhigh/high hard pair is one obligation, not the whole experiment. Pin model, CLI version, task, grant, grader and time limit. Repeat the Hydrogen High regex case and compare the ag effort bindings against the same frozen rubric. Record score, elapsed time, reported usage and effective model/effort. Run one hard case per admitted ca/oa/ga binding or mark it availability-only. Reject corrupt runs and label inconclusive cells. Also retain the 11/1393 refusal-cohort breakdown, staged effort grid and at least three paired fresh runs per admitted setting/task. Record a routing decision only under the existing preregistered statistical and no-lost-defect rules. Configured-model identity facts (original item 5) already shipped.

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

This is the original 7 December order. The current package-status table and the [8 December delivery order](04-plan.md#current-delivery-order--8-december-2026) supersede its scheduling instructions; completed E5–E8 work is not reopened.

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

**Historical open-evidence note (7 December).** The original lane lacked GitHub/hosted evidence. The 8 December audit verifies #629 and #571 closed; only the specifically listed native/operational gates remain. Task Scheduler teardown/restart qualification must still be demonstrated for operational rollout.

**Carry forward.** E12–E17 take #504, #551, #586, #587, #589 and #591 into Phase E. Draft PR #506 stays parked until the external Engram WP6 receiver exists and its owner identifies the activity fields it consumes. [Conditional register](appendix-conditional.md)

## Residual implementation contract — 8 December 2026

This section refines the original E packages for the frozen source `5b80943f66844eff85669a9a6c61ae82ceccd303`. It is an implementation proposal and acceptance plan. No proposed CLI, table, grant or RT test below is claimed to exist. The [current intake](01-requirements.md#current-residual-intake--8-december-2026) owns requirements; design 08 owns the monitor contract. Existing production Core semantics, request/ACK identity and fail-closed uncertainty are preserved.

### E1–E3 production transaction and identity contract

**Decision: one bridge transaction owns execution admission.** Keep the run index separate if needed, but production follow-up rows and `bridge_claims` must share the same selected bridge database writer transaction. `ClaimStore.acquire(..., prepare=...)` already exposes its writer connection. Extract transaction-aware queue SQL helpers; they must not commit/rollback a caller-owned connection. The callback validates and CAS-claims the queue prefix, and a later failed stream-claim check rolls back that prefix with the enclosing transaction. Direct asks and queued resumes acquire the same `(peer_id, stream_id, workspace_generation)` boundary. No nested independent `ClaimStore.acquire` call from the existing dedicated `FollowupStore` is an atomicity proof.

Production tables are extension-owned; add an extension-specific migration/version marker. **Never apply the qualification helper's `PRAGMA user_version=1` to Core schema v4.** Core must still boot with extension tables absent; no new imports from Core to extensions. Register any new modules in both architecture/exit-gate lists. Existing dedicated queue DBs remain readable/exportable. An explicit import uses `(source_db_identity, source_queue_id)` as an idempotent key and never starts a provider. Validate source identity against a read-only consistent snapshot and its digest; do not use a pathname alone as identity. Refuse or quarantine atomically if the same import key has conflicting bytes, or if a destination queue ID already belongs to a different source. Never overwrite an existing destination row. Reimporting the same source/payload returns the existing import receipt.

For the actual schema-v1 fixture, preserve stored queue/request IDs, caller/generation/stream/predecessor values, FIFO order and exact prompt UTF-8 bytes. Set `revision=0`, compute a migration-labelled prompt digest from those bytes, and retain the source row digest. There was no original canonical submission digest, binding/grant fingerprint, model/effort or creation/delivery timestamp: keep those historical facts null with `legacy_not_recorded`, and record import time separately as an observation. Existing terminal/cancelled states and known receipt links remain historical; a legacy delivered flag alone is not new verified bridge proof. Import claimed/reserved/ambiguous rows as held, and also hold **every pending row lacking required current caller/store/binding/grant/predecessor proof**. Never fill missing history from today's defaults. Only explicit scoped owner reconciliation with verifiable evidence, or a new submission linked to the held legacy item, can make the intent dispatchable; the original imported record remains auditable. Future richer source schemas preserve their actual revisions/digests without pretending v1 had them. Downgrade or future extension schema returns an actionable incompatibility before mutation. Back up only through the existing consistent-snapshot contract; never copy an active WAL main file alone.

#### Immutable intent and mutable revision

| Record | Required fields and ownership |
|---|---|
| Queue identity | `queue_id`, caller identity, selected store lineage, workspace generation, stream ID/generation, immutable enqueue anchor prompt/receipt, stable FIFO `seq`, created UTC time |
| Original submission | request key, canonical original submission digest, peer/binding identity, requested model/effort, original mode/web grants and effective grant fingerprint. Store the canonical bytes/digest; retry compares the immutable original submission even after later revision |
| Current revision | monotone `revision`, prompt UTF-8 snapshot/digest, `allow_heavy`, updated UTC time, revision request key/digest and audit history. A revision cannot retarget caller, stream, binding, mode or immutable enqueue anchor |
| Claim/attempt link | batch ID, ordered `(queue_id, revision)` members, separately fenced dispatch frontier and validated clean ancestry, claim fence, bridge invocation/delivery IDs, claim UTC time and grant/predecessor validation evidence |
| Terminal receipt | state/reason, canonical prompt/request ID, session handle or scoped locator, terminal receipt reference, delivered UTC time when proven, observed completion time. Unavailable fields remain null with a reason |
| Run index | immutable submission and scope, current owner PID plus process identity, fence, bridge invocation key and completion projection. The bridge invocation/receipt is authoritative if this projection lags |

Request keys are scoped to caller + workspace generation. Identical key and original intent returns the existing queue/run ID without another start. A changed payload, target or grant returns a conflict. Revising a pending message uses `expected_revision` and a separate idempotent revision request key; same revision request/digest returns the applied result, changed digest conflicts. Revision increments the version but preserves FIFO order. Cancellation uses expected revision/state. A claim, cancellation or revision wins one CAS; no mutation of a claimed body is allowed. Owner inspection includes pending, held and terminal history; generic inbox rows contain IDs, state and locators, never prompt text.

**Proposed command surface:** `followup STREAM --prompt-file F --request-id ID`, `followup list STREAM`, `followup show QUEUE_ID`, `followup revise QUEUE_ID --prompt-file F --expected-revision N --request-id ID`, and `followup cancel QUEUE_ID --expected-revision N`. Final spelling is frozen with the CLI inventory before the first implementation PR. Every command explicitly selects an existing store and resolves the same caller/generation as `show ask`; unknown and foreign IDs have indistinguishable public errors. `diag health --stream` shows the scoped queue count, head state/reason and next action. Staging/list/revise/cancel never invokes providers or quota probes.

#### FIFO and delivery rules

Use a configured bounded prefix, with proposal defaults `followup_batch_entries=32` and `followup_batch_utf8_bytes=65536`. These are engineering bounds, not measured optimal values. Count framing and UTF-8 bytes before claim. New over-limit single messages/revisions fail before mutation. An imported over-limit head is held with a visible reason; later messages do not bypass it. Read/list pages have a stable sequence cursor and a maximum page size; do not concatenate an unbounded queue.

Before the claim, validate the current binding, stream generation, health, per-entry HEAVY consent, effective grants, account/quota evidence and existing host pact. Unknown or revoked required capability holds the prefix. Distinguish the immutable **enqueue anchor** from the actual **dispatch frontier**. The anchor is the active turn or last verified terminal turn observed at staging; it remains part of original submission identity. The frontier is the latest eligible verified terminal predecessor used for the next dispatch, compared-and-swapped in the joint queue/stream claim.

Automatic frontier advancement is allowed only through recorded clean descendants of the anchor with the same caller, selected store lineage, workspace/stream generation and compatible peer/session binding. Direct and queued asks must record their expected predecessor relation through the shared bridge boundary; terminal settlement advances that relation only from verified bridge proof. Mere chronological proximity, session token counts or a caller-authored record is not ancestry. Any unproven, unrelated, foreign, tainted, failed/uncertain or changed-generation/binding step holds the queue for explicit reconciliation. A change in the frontier between validation and claim loses the CAS and re-reads evidence; it never dispatches against a stale predecessor.

Consequently, a clean direct ask that wins an idle race may become the frontier and wake exactly one eligible queued resume without changing its original anchor. Likewise, a clean first queued batch may advance the frontier for a waiting second batch or a message enqueued after the first claim. Preserve the actual dispatch predecessor and chain evidence in each batch receipt. Select only messages present at the claim snapshot. Later enqueue commits belong to the next batch. If a direct ask wins, queue entries remain pending and that ask's terminal settlement produces a durable delivery wake.

The queue worker is only another client of the existing ask/bridge executor. It cannot bypass the direct-ask timeout, session-binding, caller, grant, admission or uncertainty checks. A public command can be available while operational detached delivery remains disabled pending E1 host qualification; receipts must distinguish `queued_worker_unavailable` from delivered. An explicit foreground fallback can claim only certainly unstarted work through the same fence.

#### Crash boundaries and reconciliation

| Crash cut | Durable evidence to read on recovery | Required action |
|---|---|---|
| Before enqueue commit | No row | Caller may retry the same original request ID |
| After enqueue/revise commit, before wake | Committed pending row and revision | Return/recover the same receipt; worker startup/poll scan finds it even if notification failed |
| During joint queue/stream claim | One bridge transaction | Both transitions commit or both roll back; direct ask and queue cannot both own the stream |
| After claim, before bridge invocation reservation | Claim fence, owner process identity, no reserved invocation | Reclaim only after verified owner/descendant exit and proof no invocation was reserved; otherwise hold |
| After invocation reservation, before/after actual start | Bridge invocation and launch/exit evidence | Reconcile; ambiguity holds. Missing run-index link or expired lease does not authorize another provider start |
| After provider reply, before settlement | Immutable bridge response/terminal proof | Complete only from verified evidence; partial reply does not become success |
| After bridge settlement, before queue/run projection | Terminal receipt linked to exact invocation and batch revisions | Idempotently repair projections; never redispatch |
| After completion commit, before inbox wake/ACK | Scoped completion sequence | Read-before-subscribe/read-after-subscribe and explicit monotone ACK recover the event |

Do not advertise exactly-once provider execution across an unknowable process boundary. The guarantee is durable intent, one active fenced owner, idempotent local settlement, no automatic replay after an ambiguous start, and a visible hold when proof is missing. Cancellation after invocation reservation does not assert “not executed”; retain the invocation and use the existing cancellation/recovery semantics.

The healthy worker scans on startup and on committed enqueue/direct-ask settlement, with a bounded periodic reconciliation scan to cover lost notifications. Wake files/signals are hints, not the work ledger. The #783 bounded wake implementation and caller-bound ACK checks must survive integration; cap pages and wake retention, reject a future ACK rather than skipping unread completions, and prevent one caller's cursor from consuming another caller's events. Worker owner checks include PID creation identity to detect PID reuse. The Task Scheduler registration is per-user and explicitly installed by the operator; neither package import nor `followup` creates a scheduled task.

**E3 reader boundary.** Freeze a `lookup_run(scope, run_id)` interface with pending/claimed/held/completed outcomes before adapting #782. It returns the bridge locator and source identity, not guessed table SQL. Resolve replies and `STREAM@POSITION` through stored relations, recheck workspace generation around the read, and use existing verified-response proof. Raw result text, partial responses and caller-authored lookalikes cannot establish completion. Retain E16 readiness/work meters by attempt; missing counters are unknown, and replay does not double-count usage. Default text stays bounded; `--full` is an explicit scoped content read.

### E18 · Grant enforcement and declarative catalog (#755, #784, #787–#789)

**Priority P0 for unsafe claims/boundaries; P1 for catalog ergonomics.** One implementer owns the shared semantic policy, another owns adapter renderers only after that interface is frozen. A fresh safety reviewer evaluates the exact resulting head. Grammar, filesystem confinement, executable/config effects and mode authorization are four separate proof obligations.

#### Immediate cc remedy and mode boundary

Main does not render the #784 Python grant. Candidate #786 renders pytest/Pyright for both modes. Split operation classes before landing it: trusted checks require `writable=true`; read-only cc retains file reading/search/VCS only where its actual provider policy permits them safely. Render the same mode-accurate brief and settings on fresh and resumed turns, retain stronger user denies, and prove that denied checks do not fall through to another executable. Do not ask the lead to run every check as the permanent parity solution.

The candidate's broader read-only `gh` allowance conflicts with #755's excluded network scope; its unquoted Q1/Q3/Q4 reference is not sufficient evidence of the exception. Default catalog scope excludes GitHub/network classes. A later recorded owner exception may add a separately named capability with operation/repository/read-only bounds and tests. Existing read-only `--web` remains separate; writable + web continues to fail before launch. An existing dedicated tool-probe grant that explicitly includes `gh` is evidence only for that probe, not normal ask permission.

#### Enforceable runtime boundary

Ask-time settings generation cannot inspect a command the provider invents later. Prefer a fixed trusted **argv broker** as the only command entry for classes whose native policy cannot represent the constraints. A qualified provider pre-execution hook can supply the same interface, but no hook is assumed to exist. The broker receives only a fixed operation ID, scoped capability token and base64url-encoded structured argv under a narrow anchored native rule; it never receives executable shell text. It validates before spawning and invokes a resolved executable directly with `shell=False`. The outer native rule permits no separators, substitutions, alternate executable, redirection, shell expansion or user-supplied interpreter switch. Prove that user/CLI settings cannot retain a wider bypass route for a claimed enforced grant; otherwise report the boundary as unqualified and deny that capability.

Tokens bind caller, store/workspace generation, mode, canonical workspace root, allowed operation/effects, grant digest and expiry. They are local opaque IDs referring to owner-protected records, not secrets placed in public logs. A provider with write access to ordinary repository files must not be able to replace the broker, grant record or policy executable. Resolve installed code outside the writable workspace, verify executable identity, reject invalid/stale tokens, clear inherited execution/config hooks, bound stdout/stderr and runtime, and redact receipts. An unknown provider/runner version invalidates the enforcement qualification; do not silently fall back to the legacy regex path.

The grammar accepts explicit tokens with per-command flag names, arity, value types and path roles. Preserve the #780 negative corpus and safe quoted search literals by converting them to structured argv. If supporting legacy command text, parse the **actual** runner (Windows cmd/native, PowerShell or POSIX); reject expansion and any disagreement among relevant interpretations. `shlex` alone is not a Windows parser. No shell is invoked merely to determine what input means. A tokenizer used only by `diag permissions` is advisory, never enforcement.

#### Filesystem and Git effects

Path roles are `workspace_read`, `workspace_write`, `scratch_write` and explicitly scoped immutable configuration. Reject traversal, drives/UNC/device paths, alternate data streams, case/normalization aliases and unapproved reparse targets. A pre-scan followed by an ordinary path open has a TOCTOU gap. Strict read containment requires a proved OS restriction or race-safe handle-based access in the executor. Where the broker delegates recursive search to an external executable without that protection, do not claim containment: deny that strict class or expose only the existing explicitly documented trusted-workspace policy. Do not silently widen #676's boundary to make parity green.

Git display has side effects from repository/global configuration, optional index refresh, pager, fsmonitor, external diff and textconv. A trusted broker composes fixed safe argv/environment; callers cannot inject `-c`, `--config-env`, output paths or helpers. `--no-optional-locks` and `core.fsmonitor=false` are candidate controls, not proof that every Git subcommand is safe. Qualify status/diff/log/show/ls-files separately with index-byte and helper-process oracles; deny a class whose effects are not bounded. Test, type-check and repository-script classes are trusted code execution, even when their names sound read-only; execute only under the authorized writable/scratch boundary and state provider-policy limitations honestly.

#### Catalog v1 and override rules

| Field | Required contract |
|---|---|
| schema/version | Integer schema version, catalog revision/digest, supported renderer/runner identities; unknown versions fail before launch |
| class | Stable ID; fixed operation/executable identity; read/write/spawn/network effects; permitted mode; flag/argument/path grammar; bounded output/time |
| binding | Per-adapter capability and enforcement type (`os_sandbox`, qualified broker, provider policy, unavailable); qualified CLI/grant evidence locator |
| override | Source layer, entry ID, explicit add/replace/tighten action, digest. Load packaged → user → workspace deterministically; explicit denies from every layer win |
| final grant | Intersection with caller-authorized mode and current per-ask grant; adding a catalog entry does not authorize its use or override a deny |
| diagnostic | Effective class, source, enforcement limit, qualification freshness and denial reason. No secrets or prompt content |

Proposal parser limits are named constants: at most 256 KiB UTF-8 across selected catalog layers, 128 effective operation entries, 256 argv tokens and 16 KiB decoded argv bytes per broker request, with nesting depth at most 16. These are conservative engineering limits, not performance measurements; over-limit input is rejected before constructing a grant or starting a child.

Validate the complete candidate catalog before swapping it in; reject duplicate IDs, ambiguous precedence, unsupported effect expansion and raw-shell wildcards without a partial effective policy. Retain the last known valid config for inspection, but invalid selected config must block a new affected ask rather than silently execute stale policy. Store the effective digest in the receipt. Rollback selects a previously validated catalog revision for **future** asks; it never changes a running or queued invocation's pinned grant silently. A queued entry must revalidate a changed grant and hold on incompatible/revoked permissions.

`diag permissions --parity` is read-only and shows class × adapter × mode × enforcement, including unavailable/unknown. Denial guidance proposes a safe missing class only when it passes the same validator and remains within current authorization; unsafe commands explain the violated rule instead of generating a broader allow. Existing diag output compatibility is preserved or versioned with explicit release notes. Golden rendering is paired with behavioral execution tests; matching a string alone cannot prove safety.

**Implementation files:** existing `adapters/ag.py`, `adapters/cc.py`, `adapters/cx.py`, `diag_permissions.py` and adapter runtime; proposed `extensions/command_grants.py` and trusted executor module only if the qualified broker route is viable. Keep policy independent of Core. Product docs, adapter pages, recovery registry, requirements pins and both module registries change atomically with behavior. Do not ship a new catalog before the enforcement path meets its negative tests.

### E19 · Research capability and Windows incident closure (#759)

Model `web_search`, `page_open` and `download` separately as allowed/denied/unknown, with source and reason. Provider-side search does not imply shell network/download. Briefs list actual operations; a missing page can lead to a publisher abstract or accessible primary source, but receipts identify what was actually read. The public RAG papers in #759 are workload examples, not a requirement to build RAG in PeerHub.

A tool denial may be recoverable **inside the same provider turn** only when a qualified provider interface supports an allowed next choice. Preserve the task and denied-operation record. PeerHub must not secretly resubmit a completed/uncertain ask as a “retry”; offer a new scoped caller action with its cost/uncertainty visible. A prior refusal with no proven tool/start state remains under the existing conservative settlement contract.

Upgrade blockers are already installation-scoped on main (`update.py`, #776). Preserve normal completion and retry guidance; no kill/pip execution is needed to close the design task. Reproduce the later cx Windows child-tempfile failure separately from E9's direct scratch success. The evidence tuple is: source SHA, installed binary/CLI version, fresh/resume mode, restricted-token identity, approved parent, canonical granted child, child `TEMP`/`TMP`, attempted operation, errno and minimal command. Redact account/user paths in public reports. Parent writes, child writes and child subprocess writes are distinct cells. Pass only the unique authorized child into both argv and child environment; hold cleanup until process/descendant exit and reject replaced links. No global ACL change or disabling sandbox to pass a test. Unknown/restricted execution is NOT RUN, not an algorithm failure or success.

### E12–E14 evidence protocols

E12 first retrieves a complete retained redacted trace matching the issue's agy version/transport. A prose report of `error_message` is insufficient to fabricate a captured fixture. Preserve direct terminal error/stderr source and contiguous no-tool proof. If a captured shape cannot establish non-execution, close only the documentation/evidence step; parser broadening stays blocked. A new capture is conditional on a separately admitted live attempt.

E13 reuses [the existing stage-2 methodology](../../benchmarks/effort-review-2026-12-02/README.md#stage-2-design-2026-12-02-why-and-how). The clean Sol pair, Hydrogen regex case, API quality/availability disposition, 11/1393 ag refusal cohort and full staged model/effort grid are separate obligations. Use at least three paired fresh runs per admitted setting/task, private multi-file packages with reference fixes, blinded independent grading, adjudicated out-of-key findings, package-cluster bootstrap and Holm correction. Higher effort needs a positive interval and ≥5 pp recall gain with precision no worse by more than 5 pp. Lower effort needs recall non-inferiority within 5 pp, ≥30% cost reduction **and the earlier no-lost-defect rule** until a recorded decision supersedes it. Saturated or underpowered comparisons stay inconclusive. Preserve unknown effective effort/model and availability-only API cells; PONG is not quality. Do not publish private benchmark prompts/keys in this public repository; publish sanitized aggregate/reproduction metadata under the existing benchmark authority.

E14 assigns the measurement operator (role, not an invented person) to the four idle/active-peers × one/two-worker cells. Freeze SHA, node inventory, interpreter/dependency lock, machine identity/resources and peer load. Run each cell at least twice with reversed order, separate scratch/stores, and include setup, queue waits and flaky reruns in wall time. A run on a moving checkout is invalid. Compare exact collected/completed node sets and outcomes, peak memory/pressure and dispersion. Recommend async execution only when the measured cap plus current host pact permits it; otherwise queue. Retain serial on inconclusive evidence. This audit's Linux fixture run is not the target-host scheduling experiment.

### E20 · Consumer-gated activity candidate (#506)

Keep the candidate draft. The later 70/100 review supplies ACT-1–ACT-5, regardless of earlier passing CI or a second 100/100 opinion. A named WP6 receiver and required field set activate a **narrow single-stream** integration; no external Engram writes occur in this delivery. Preserve `peerhub.activity/1.0`, the golden exchange and atomic item/checkpoint commit on the consuming side. Rebase only when activated, omit duplicate already-shipped backup work, and independently verify scope, provenance and lineage on the rebased exact head. Candidate tests, historical performance and former Python/Linux support do not substitute for the current Windows/Python gate.

### Red-first acceptance catalog

All RT rows are planned acceptance contracts; none denotes a new executed test. Existing pins retain their names. Extend existing test files for unit cases and place real queue/bridge crash/race scenarios in proposed `tests/communication/integration/test_followup_delivery.py`. Use real file-backed SQLite connections and fake provider subprocesses with durable start counters; synchronize concurrency with barriers/events, using elapsed limits only as hang guards. Record each new test's observed RED/PIN on the frozen implementation before fixing it; if a planned defect is already fixed, cite its passing behavior and do not manufacture a failure.

| ID | Requirements / target | First negative or distinguishing input | Required observable oracle |
|---|---|---|---|
| RT01 | I784-1–4, I676-2–3; `test_tool_grants.py` | cc fresh/resume × readonly/writable, named pytest/Pyright arguments | Writable renders checks; readonly has no Python execution; brief matches argv; existing deny wins |
| RT02 | I784-3–4; adapter integration | Unknown interpreter, malicious output/exec flag, compound command | No unauthorized child start or write; exact denial/recovery. Current #786 must fail readonly case |
| RT03 | I787-1–3; grant executor | Internal file/dir link to external sentinel, Windows junction/UNC/device alias | Outside content never returned; strict capability denied when unenforceable; normal in-root read still works |
| RT04 | I787-1–3; platform race | Barrier replaces approved path with external link between validation/use | No outside read/write under actual execution, or capability safely unavailable; pre-scan-only implementation fails |
| RT05 | I788-1–3; Git broker | Index needing refresh plus harmless fsmonitor/pager/textconv/external-diff sentinels across display commands | Index bytes unchanged and no helper sentinel; permitted output intact; caller cannot override fixed controls |
| RT06 | I789-1–5; grammar/renderer | Entire #780 corpus plus fuzzed quoting, escapes, globs and cmd/PowerShell/POSIX disagreement | No shell/expansion or different argv; safe literal patterns preserved; unknown grammar denied |
| RT07 | I755-3, I789-4; runtime adapter | Provider proposes a forbidden command after a valid ask; spoof broker token/path/version | Runtime denies before spawn, not just at config load; no legacy/broader allow route remains |
| RT08 | I755-1–2,5; catalog | Unknown schema, duplicate ID, partial invalid override, user deny vs workspace allow, oversized/deep catalog or argv | Atomic rejection/no partial effective grant, deterministic precedence and digest; deny wins |
| RT09 | I755-4–5, I676-1,6; parity/denial view | Missing renderer, stale grant proof, safe missing entry, unsafe command, secret-bearing args | Facts show unavailable/unknown and source; only safe bounded suggestion; redaction before truncation |
| RT10 | I755-2–5, I676-3; compatibility | Config rollback/revocation between stage and delivery; fresh vs resume | No silent permission increase, incompatible queued grant holds; equivalent valid rendering across both paths |
| RT11 | RUN-1; existing `test_run_worker.py` | Same request/digest twice; same key with altered mode/binding | One durable run; conflict on changed intent; foreign generation cannot inspect/claim |
| RT12 | RUN-1–2; real bridge/fake process | Two workers plus direct ask compete; stale owner/fence and reused PID | One authoritative stream claim, no stale write/start, one fake start counter increment |
| RT13 | RUN-1–2; cross-DB crash cuts | Kill after bridge reservation/settlement but before run projection update | Repaired matching receipt or held state; never another start because index/link is missing |
| RT14 | RUN-2; native Windows qualification | Denied breakaway, lead Job teardown and Task Scheduler worker restart | Observed survival or durable hold, exactly one fake start, scheduler cleanup; native evidence separate from mocked test |
| RT15 | RUN-3; #783 inbox/wake | Lost/duplicate wake, ACK past head/backwards, foreign caller, large backlog | No missed committed completion; monotone scoped ACK, future ACK rejected, bounded page/wake growth, no prompts |
| RT16 | I681-1,3; queue API | Stage/revise retry keys, changed payload, restart after revision, zero-provider harness | Stable original identity; idempotent revision; original retry still reuses ID; no provider/probe calls |
| RT17 | I681-2,8; production integration | Queue vs actual direct ask in both orders; clean direct winner; 33 entries split 32+1; late enqueue during first batch | Joint queue/bridge atomicity; verified descendant frontier advances without changing anchors; each clean settlement yields exactly one eligible resume, FIFO intact |
| RT18 | I681-3,8; CAS concurrency | revise/cancel vs claim, same expected revision, delivered/cancelled inspect | Exactly one winner; immutable claimed payload; FIFO unchanged; scoped terminal history remains readable |
| RT19 | I681-2,4; bounded FIFO | Mixed HEAVY consent, later enqueue, multibyte max boundary and oversized imported head | Eligible bounded prefix only, framing included; no bypass of blocked head; current health/grant/pact rechecked |
| RT20 | I681-4–5; identity changes | Unproven/unrelated/foreign/uncertain predecessor; changed binding/generation/grant; frontier CAS loses to another clean turn | Unsafe ancestry holds with reason; clean CAS loss re-reads proof; no implicit fresh stream/replay; text and original anchor preserved |
| RT21 | I681-5–6,8; restart | Kill at every queue/claim/start/reply/settlement cut from the table above | Reopen real DBs; exact pending/held/terminal rows, preserved revisions, start count ≤1 for ambiguous attempt |
| RT22 | I681-6–7; CLI/health | Worker unavailable or wake raises after commit; restart without lead call | Durable queued receipt with wake status; startup scan finds pending; scoped diag/inbox shows reason and locator |
| RT23 | I681-7–8; migration/receipt | Authentic v1 pending/claimed/delivered/cancelled fixture; missing identity facts; repeated import; conflicting source/queue ID; future schema | Exact bytes/FIFO preserved; revision zero and labelled digest; absent facts stay unknown; pending/claimed missing proof held; zero starts; no overwrite; Core version unchanged |
| RT24 | RESULT-1; `test_wait_job_views.py` | Prompt/reply/STREAM@POSITION/run IDs for same verified completion | Same canonical prompt, scope, content and usage; run uses supported E1 reader, not guessed SQL |
| RT25 | RESULT-1; result failures | Foreign ID, changed generation, forged/partial reply, pending run, absent meter | Foreign indistinguishable from unknown; no success/body leak; hold locator, unknown counters, no double counting |
| RT26 | I779-1,6; existing frame tests | 50-row terminal, six pools, 108 sessions, 150 recent; adaptive/compact/expand/pipe | Whole pool families preserved in PACE order; bounded/scrollable groups; truthful hidden counts |
| RT27 | I779-2–4; read model | 18-day ACTIVE mapping, unknown process, duplicate unregistered lead names, cx missing context | Derived liveness separate from lifecycle, coherent counts, stable IDs and explicit unknown context |
| RT28 | I779-5–6; design 08 tests 1–50 | VT and VK keys/repeats, resize/tick, page boundary, forced exception, large diag | Stable focus; cached navigation makes zero store reads, crossing retained row 100→101 makes exactly one scoped page read; repeated keys do not duplicate fetch; console restored and full-output byte budgets met |
| RT29 | I759-1; capability/brief | Search allowed, page open denied, download unknown | Three separate facts; supported primary-source fallback; no claim of reading an unread source |
| RT30 | I759-2–3; denial continuation | Allowed next tool after denial vs completed/uncertain ask | Same-turn qualified continuation only; no hidden new ask/provider start; retain #780 denial pins |
| RT31 | I759-4; existing update tests | Active target launcher vs other venv process; blocked normal completion | Only correct installation blocks, bounded retry command; no process kill or automatic pip |
| RT32 | I759-5–6; Windows cx scratch | Fresh/resume × parent/child/subprocess tempfile writes, revoked/replaced scratch | Record exact failing operation/errno/grant; no ACL escape; unavailable is NOT RUN; cleanup waits for exit |
| RT33 | I686-1–3, I676-4–5; tool evidence validator | Four exact 3P cells, missing/old/grant-mismatched/PONG-only evidence | Accept each binding separately under documented probe grant; no evidence transfer; failures remain open |
| RT34 | I686-4, I676-5–7; closure checklist | 3P matrix green but cc/links/Git/Windows regression unresolved | Umbrella remains open; only unstarted work uses qualified cells; accepted API/cx limitations explicit |
| RT35 | I504-1–3; recorded replay | Complete versioned `error_message` trace vs prose-only/fabricated fixture | Captured provenance required; conservative uncertainty until valid no-work proof exists |
| RT36 | I504-3–4; existing ag stream pins | Tool/gap/reordering/truncation/unknown step or quota text only in response | None settles NOT_EXECUTED without proof; direct terminal refusal/reset pins remain green |
| RT37 | I551-1–2,5–7; existing graders | Frozen clean pairs, regex rerun, fresh discriminating packages/decoys | Full provenance, reference fixes, matched defect sets; saturated comparison yields inconclusive |
| RT38 | I551-3–4; evidence analysis | 11 refusals / 1393 cohort, unknown cause, unavailable API quality | Cohort/denominator retained; causes and retry outcomes separate; no availability-to-quality promotion |
| RT39 | I551-6–9; model evidence | Missing/unknown observed effort, unsupported grid cells, PONG-only entry, same configured models | Unknowns preserved; 3 paired runs per admitted cell; gated verdict pins and configured-model facts retained |
| RT40 | I551-5–7; statistical protocol | Out-of-key true finding, duplicate hits, inconsistent rater and low-powered sample | Blind adjudication/regrade; package bootstrap+Holm; both lower-effort rules required until explicitly changed |
| RT41 | I586-1–3; scheduling harness | Four matched cells, two reversed repetitions, moving checkout or reused scratch | Invalid cell rejected, isolation and metadata complete; elapsed includes setup/wait/reruns |
| RT42 | I586-4; schedule decision | Missing/duplicate completed node, faster run with different outcome/RAM violation | No recommendation; identical sets/outcomes required; inconclusive retains serial |
| RT43 | LANE-1; proposed lane command | Nested/occupied/replaced sibling path, same dispatch retried, moved head | No unsafe worktree creation; reuse exact recorded setup; grants/role/check commands and IDs truthful |
| RT44 | LANE-2; PR projection | CLEAN unmerged, unavailable auto-merge, changed head, failed/review-blocked checks | One bounded pending action; no inferred merge or bypass; expected-head authorization rechecked |
| RT45 | OPS-1; existing host pact | Two workspaces concurrently reserve same last slot, paused/expired pact, uncertain process | Cap/RAM respected at atomic boundary; explicit activation; uncertain reservation retained |
| RT46 | OPS-2; existing signing checks | Synthetic key accepted locally, substituted/replayed/forged real capture | Real rollout needs trusted capture identity and consumer; signatures do not change observational gate semantics |
| RT47 | ACT-1; candidate activity tests | `reply_to` private path or other-stream record | No cross-scope reference in emitted bytes |
| RT48 | ACT-2; candidate cursor tests | Only unrelated evidence/outcome changes between two empty scoped reads | Same scoped checkpoint; no unrelated activity signal |
| RT49 | ACT-3; candidate provenance tests | Caller forges response author/key/truncation before bridge append | No verified bridge link/truncation without immutable bridge event |
| RT50 | ACT-4; candidate CLI tests | Positional `-- --db` with no real global DB selection | `EXPLICIT_DB_REQUIRED` before lookup; if removed surface, command remains absent |
| RT51 | ACT-5; candidate lineage tests | Real DB and symlink alias, then changed/foreign alias target | Same resolved managed lineage only; scope and generation not weakened |
| RT52 | DOC-1; documentation audit | Missing intake ID, broken anchor, stale current release/source claim, duplicate canonical owner | Complete issue/requirement/test map and current entry points; no future test is marked executed |

**Existing baseline execution in this audit:** Python 3.14.10 on Linux, six focused files (queue, run store, tool grants, cc rules, ag stream parser, pool order): **232 passed, 1 native-Windows skip**. This proves their implemented scope only. Proposed RT scenarios, native Windows, current live grants, quality/scheduling experiments and WP6 receiver integration remain NOT RUN. Implementation PRs must run focused tests plus `tools.ci_local pre-pr`, exact-head hosted Windows/Python 3.14/3.15 gates and the independent safety/data-loss review where applicable.

### Completion, rollout and rollback

Code readiness requires source, regression, generated help/inventory/recovery, mode-accurate docs and architecture pins in the same change. Evidence readiness requires the named binding/host/candidate and an observed receipt; a green mock cannot satisfy a live/native gate. A design score ≥90 never closes an issue or enables operational rollout.

Use the [current sequence](04-plan.md#current-delivery-order--8-december-2026). Each implementation slice has one file owner, a fresh safety reviewer where required, and a reversible rollout flag/config. E1 can disable new supervised starts while draining/holding existing work; E2 can stop new drains without deleting queued intent; catalog rollback affects future asks and holds incompatible queue entries; monitor falls back to its existing noninteractive snapshot; activity remains uninstalled until the receiver gate. Restore data only with existing consistent backup/lineage fencing. No rollback retries a possibly started provider call or deletes a held queue/run.
