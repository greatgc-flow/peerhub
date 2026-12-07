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

## Packages

Tests below are proposed pins unless identified as existing. Owned files are implementation reservations. Each behavior PR carries its requirement and changelog entry. The integrator serializes CLI registration, help snapshots, integration hashes and the two extension-module lists across PRs. Follow the independent-review rule in [CONTRIBUTING](../../../CONTRIBUTING.md#releasing).

### E1 · PeerHub-owned runs and completion inbox

**Lane** · P1 · L · cx.effort · one independent safety/data-loss review. **Depends on** row 101 approval for operational rollout.

**Decision.** Submit a trusted, caller-owned `peerhub run submit` request to a host-managed PeerHub worker. Commit the request, immutable ask parameters, workspace generation, caller and idempotency key before returning a run ID. The service owns the provider process tree outside the initiating shell's Windows job. Qualify that boundary on the target host before making detached dispatch the lead default. Plain interactive asks keep their foreground contract. If the service is unavailable, report the pending state and offer an explicit foreground run for unclaimed work.

Claim work atomically under a fenced lease. Persist the invocation ID before provider start, then settle from the existing bridge receipt. On restart, reclaim certainly unstarted work and reconcile started work against the invocation and process evidence. Ambiguous delivery goes on hold, especially for writable asks. An expired lease alone cannot authorize replay. Respect the existing store caller-ownership procedure and stream admission rules.

`peerhub inbox` reads the caller's unread completions and holds across that caller's lanes in the selected workspace. Each row carries run ID, stream, outcome and next action. Explicit acknowledgement advances a durable cursor. Optional `await --after CURSOR --timeout N` checks committed records before and after subscribing to completion signals. A missed wake or lead restart can be recovered from the cursor. The lead normally returns immediately and checks the inbox at its next entry. No shell poller or per-lane lead turn is required.

**Tests** · `test_submit_retry_returns_same_run`, `test_worker_survives_lead_job_teardown_windows` (host qualification), `test_lost_worker_after_provider_start_holds_without_replay`, `test_inbox_cursor_recovers_missed_wake_in_caller_scope`.

**Owned files** · new `peerhub/extensions/run_worker.py`, `peerhub/cli/run_cmd.py`, the Windows breakaway launch in `peerhub/extensions/win_job.py` (with `peerhub/extensions/process_tree.py` for tree ownership), run-store migration and `tests/communication/package/test_run_worker.py`. Keep process ownership and completion settlement in this lane.

### E2 · Durable follow-up on a busy stream (#681, B33)

**Lane** · P1 · L · cx.effort · one independent data-loss review. **Depends on** E1's worker wake and fenced delivery interface. Queue storage and state tests can start immediately.

**Decision.** `peerhub followup STREAM --prompt-file F` snapshots the content in the selected caller/workspace, binds it to the stream generation and predecessor turn, and returns a durable queue ID. Accept while busy or after a clean finish. Staging, listing and cancelling unclaimed entries spend zero quota. Retry with the same request ID returns the same entry. Display IDs and states without echoing prompts into the inbox.

On clean settlement the worker claims a FIFO prefix in one transaction, seals the ordered IDs and sends one resume turn on the original compatible binding. Messages arriving after the claim form the next batch. Check current stream health, grants, quota and pact at delivery. HEAVY requires explicit `--allow-heavy` covering each included entry. A blocked head holds the prefix and reports the reason. Claim and cancel race on the same state transition. Link each entry to the resulting prompt and terminal receipt.

On taint, uncertainty, changed generation or incompatible binding, retain the messages and emit a held receipt. List the pending text for its owner to inspect, cancel or explicitly re-brief on a fresh stream after checking partial writes. Never convert an ambiguous submission into an automatic new turn. A restart before claim resumes the queue. A restart after claim uses E1 reconciliation. A new lead call is unnecessary for delivery while the worker is healthy.

**Tests** · `tests/communication/package/test_followup_queue.py` · `test_staging_spends_no_quota`, `test_clean_terminal_drains_fifo_prefix_as_one_resume`, `test_cancel_racing_claim_has_one_winner`, `test_restart_after_claim_never_double_sends`, `test_heavy_without_consent_holds_prefix`, `test_uncertain_writable_turn_retains_followups`.

**Owned files** · new `peerhub/extensions/followup_queue.py`, `peerhub/cli/followup_cmd.py`, queue migration and the named test file. E1 owns the worker hook.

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

Keep hosted and publish paths fail-closed. For a supported local unsharded run, pass an explicit local report topology anchored to the protected required cells and independently recorded SHA, run identity and job attempts. Verify all report stamps, required cases and digests through the common verifier. Missing trusted inputs fail closed. Local diagnostic success cannot mint a hosted publish receipt. Retain the existing missing-plan negative test for the implicit route.

**Tests** · `tests/communication/package/test_release_provenance_routes.py` · existing `test_direct_without_plan`, `test_unsharded_local` plus `test_explicit_local_unsharded_checks_every_report` (valid, wrong SHA/attempt, missing cell), `test_publish_rejects_local_unsharded_evidence`.

**Owned files** · `tools/release_ci.py`, provenance entry points in `tools/release_flow.py` and the named test file.

### E6 · Release ref identity, live-gate ancestry and dispatch visibility (#620)

**Lane** · P1 · XS · cx.effort verification · one independent release review for any correction. **Depends on** none for verification. Serialize any release-flow repair after E5.

**Decision.** Item 2 already posts `refs/heads/rel/ci-<sha>` to REST `git/refs`. On HTTP 422 the lookup must match exact ref, commit type and SHA. Other errors propagate. Item 3 already checks live gates for non-blocking OBSERVE and rejects transitive live ancestry in publish/invariant gates in `validate_package.py`. Exercise both protections and close the items against their evidence.

Accept row 115 for item 4. The normal path takes the returned run URL and retries transient visibility on that run ID. Keep the separate crash-before-state-write reconciliation parked under B14b. Reopen only with evidence of a duplicate candidate dispatch. A slow first read alone does not trigger that work.

**Tests** · existing `test_dispatch_pins_candidate_after_main_advances` and candidate-ref lifecycle cases. Pin any uncovered branch with `test_422_wrong_commit_never_dispatches`, `test_live_gate_transitive_publish_dependency_rejected`, `test_late_run_visibility_dispatches_once`.

**Owned files** · verification of `tools/release_flow.py`, `docs/m1_spec/tools/validate_package.py` and their release tests. A validator correction includes the regenerated M1 seal.

### E7 · Windows CI wall clock (#571, B16)

**Lane** · P1 · S · cx.effort · one independent protected-path release review for workflow changes. **Depends on** none.

**Decision.** B16 fired on 6 December. The original 50–55 minute runs justified the shard cutover. The changelog records same-SHA parity in run 47078210830 and retirement of the legacy matrix. The current workflow uses candidate shards, independent inventory, serial checks and merge jobs for full PR/main paths. Retain the protected base planner and required `ci-pass`.

Verify the full PR path exercises the union verifier and rejects a dropped or duplicated node. Use `release_flow timing` on a release-sized PR and its main push. Both must finish within 15 minutes to close #571. If either misses, identify the job on that run's critical path and scope a protected-path correction to it. The ten-minute candidate result alone cannot close the issue.

**Tests** · existing `test_shard_union_detects_dropped_and_duplicate_ids` plus `test_full_pr_requires_verified_shard_union_for_ci_pass`. Attach both run IDs and elapsed times at close-out.

**Owned files** · `.github/workflows/ci.yml`, `tools/ci_platform.py`, `tests/communication/package/test_release_shards.py` if a gap remains.

### E8 · One repository pre-PR command

**Lane** · P1 · M · cx.effort · CI only for the developer command. **Depends on** none.

**Decision.** Extend `python -m tools.ci_local pre-pr --base origin/main`. Classify committed, staged, unstaged and untracked files. Regenerate the repository's generated outputs from their sources, including CLI help/command inventory, guidance and lessons references, applicable integration snapshots and the M1 seal on spec changes. Report the changed paths. A second run on the same tree produces identical bytes. Review intended API/hash changes against their source before accepting a new baseline. Never bless a missing registration or lower a ratchet to turn a check green.

Run the help golden, recovery registry, generated-doc freshness, integration-manifest hash, architecture/extension registration and provider-branch ratchet gates, strict `python -m pyright` for code, and the brief's focused test nodes. Preserve the prose route for prose-only changes. Return the first actionable failure and a summary of remaining checks. A restricted writer records each unavailable check as NOT RUN for the lead's host run before PR. Put the command and named tests in the writer role immediately so hand-written briefs also inherit it.

**Tests** · `test_pre_pr_regenerates_idempotently`, `test_pre_pr_rejects_unregistered_recovery_and_extension`, `test_pre_pr_reports_pyright_and_manifest_failure`, `test_incomplete_sandbox_run_requires_host_completion`.

**Owned files** · `tools/ci_local.py`, `docs/roles/implementer.md`, `CONTRIBUTING.md`, new `tests/tools/test_pre_pr.py`.

### E9 · Per-ask Windows cx scratch

**Lane** · P1 · M · cx.effort · one independent filesystem-safety review. **Depends on** none.

**Decision.** Before launching a writable cx ask on Windows, allocate a unique ACL-inheriting child under an operator-approved external parent. Respect an explicitly configured valid parent. Validate absolute resolved paths against the source checkout and worktrees, reject reparse components and verify access under the restricted token. Set `PEERHUB_TEST_SCRATCH` and grant only the child via `--add-dir`. Use D3's existing fixture. Read-only asks receive no extra grant.

Record the allocation with its invocation. Remove only that verified child after worker and descendants exit. Retain on ambiguous liveness for operator inventory. If allocation or restricted-token access fails, report scratch unavailable and affected tests NOT RUN, then hand them to the lead.

**Tests** · extend `test_cx_scratch.py` with `test_two_writable_asks_get_disjoint_external_grants`, `test_readonly_ask_gets_no_scratch`, `test_cleanup_holds_live_or_replaced_child`. Qualify an actual `tmp_path` read/write from the Windows restricted token.

**Owned files** · `peerhub/extensions/adapters/cx.py`, cx launch wiring in `peerhub/extensions/adapters/cli_runtime.py`, `docs/adapters/cx.md`, `tests/communication/package/test_cx_scratch.py`.

### E10 · Cross-workspace start limits

**Lane** · P1 · M · cx.effort · one independent safety review. **Depends on** both workspace owners for activation.

**Decision.** Put a versioned, host-local pact at an agreed path readable by both leads. Owners set participating workspace IDs, peer and total caps, minimum free RAM per start (initially 8 GB), pause reason and expiry. Keep prompts, account credentials and store contents out of it. Use a shared admission lock and durable slot reservations keyed by workspace and invocation. Inside the lock, re-read policy, capacity, live reservations and free RAM before reserving a start. Concurrent starts must see each other's reservations. Release against verified exit. Reconcile stale reservations by process identity and hold on uncertainty.

`peerhub diag --plan` previews the same decision and reason without reserving. Recheck on every dispatch, including a queued resume. Defer starts on pause, stale/invalid configured pact or insufficient RAM. Running jobs may finish. An installation outside the pact keeps existing admission. #586 concerns measured local test-worker scheduling and has a separate trigger.

**Tests** · `test_two_workspaces_cannot_claim_last_slot`, `test_plan_and_dispatch_agree_on_pause_and_ram`, `test_expired_pact_defers_and_live_reservation_survives_restart`.

**Owned files** · `peerhub/extensions/dispatch_policy.py`, `peerhub/cli/diag_cmd.py`, new `tests/communication/package/test_workspace_pact.py`.

### E11 · Lane dispatch, briefs and merge handoff

**Lane** · P1 · M · cx.effort · one independent safety review for worktree and grant handling. **Depends on** E1, E3, E8, E9 and configured E10 admission.

**Decision.** `peerhub lane dispatch --role writer|reviewer` resolves the approved sibling worktree root to an absolute path before creating anything. Reject a destination inside any checkout, an occupied branch or an existing unrelated directory. Writers start from a refreshed, recorded origin/main SHA. A reviewer reads the exact proposed head with its base SHA recorded. Persist branch, worktree, prompt/result IDs and verification status in the lane receipt. Retrying the same dispatch reconciles its recorded setup before starting an ask.

Render the role, scope, owned files, applicable grants and hand-back contract. Include E8 and focused nodes in every writer brief. List exact allowed commands for cx and qualified writable ag. Render “no shell commands” for file-reader-only ag grants. Reviewers get the read-only grant. Show the lead the result locator at submission. Keep commits, push and merge with the authorized lead.

For an authorized PR, use GitHub auto-merge where available and release the lead. At next inbox entry, reconcile tracked PRs in one bounded read. Record merged SHA, failed checks, policy blockers or a single manual action. If CLEAN still has auto-merge enabled and required checks have completed, offer the authorized lead a normal merge against the expected head after review checks. For workspace-env, record manual merge required immediately. Re-read head and rules before acting. Never bypass reviews or infer merge from CLEAN.

**Tests** · `test_lane_rejects_nested_worktree_before_git_add`, `test_dispatch_retry_reuses_recorded_worktree`, `test_brief_matrix_matches_role_grants_and_pre_pr`, `test_clean_unmerged_and_auto_merge_unavailable_surface_once`, `test_changed_pr_head_invalidates_merge_action`.

**Owned files** · new `peerhub/cli/lane_cmd.py`, `tests/communication/package/test_lane_dispatch.py`, `docs/collaboration.md`. E1 owns the inbox projection hook.

## Execution order and owner decisions

1. Start E5 immediately alongside E1's host-lifetime qualification and E8. Fill free slots from E6 verification, E7, E9 and E10 without exceeding the current pact. Release reviews use an independent ag.effort reader where admitted. Reserve cc for owner decisions.
2. As soon as E1 fixes the scoped run ID, claim and completion interfaces, develop E2 and E3 in parallel. Prioritize E2 for integration. Land shared migrations in E1 → E2 order. E3 can ship prompt/reply lookup before enabling run IDs. Integrate E10 at the shared start boundary before enabling cross-workspace starts.
3. E4 takes the first admitted, opted-in 3P window independently. E11 can render briefs against E8 while waiting for E1/E3/E9, then qualify one writable lane and one read-only review through the normal entry point. Group clean results into one lead handoff. Wake the lead for holds, review findings or a merge decision.

| Owner decision | Recommended disposition |
|---|---|
| Workspace ledger row 101 | Permit PeerHub-owned supervised dispatch by default after Windows teardown/restart qualification. Retain bounded foreground waiting as the explicit fallback and the ban on background shell pollers. Until approval, exercise the worker in qualification only. |
| Cross-workspace pact | Both leads adopt one host-local authority, the existing peer caps and 8 GB start floor. Confirm the shared path, writers and pause expiry before activation. |
| Local unsharded support | Accept E5's diagnostic-only route if an independent local producer supplies the expected run metadata. Otherwise retain fail-closed rejection and record that the positive local request is outstanding. |
| Live and merge authority | Opt in to the four E4 cells after readmission. Keep manual merges under existing repository authorization, including workspace-env. No change to branch protection is needed. |

**Open evidence.** Which installed host supervisor survives the actual shell reaper? Which local producer can attest unsharded job attempts? What are the paired release-sized PR/main timings after the shard cutover? These determine rollout or issue close-out. GitHub issue state and hosted timings were unavailable to this design lane.

**Carry forward.** Keep #504 (versioned pre-work refusal), #551 (named routing comparison), #586 (measured local worker-limit need), #587 (supported-checkout digest failure), #589 (producer warning causing a parse failure or extra read) and #591 (named authenticated-evidence consumer) parked. Today's observations meet none of those triggers. Draft #506 waits for the Engram WP6 receiver and its field contract. [Conditional register](appendix-conditional.md)
