# Design at a2641ecd

## As-Is

### One request, several identities

Core assigns each record a stream position and immutable content. Within a stream and author, an idempotency key can recover its matching record, while conflicting content fails. The ask's requested prompt record identifies the logical work. A delivery attempt and its invocation number identify execution. The response is another record. Session handles identify retained context, and claim tokens identify the writer entitled to mutate this stream/peer now. Interchanging these IDs can return a sibling’s reply or advance the offset for the wrong attempt. `peerhub/core/store.py:225`, `peerhub/core/store.py:492`, `peerhub/extensions/ask.py:99`, `peerhub/extensions/bridge_ledger.py:333`, `peerhub/extensions/bridge_claims.py:56`.

| State holder | Decision at the boundary | Authority |
|---|---|---|
| Stream and offset | Stream state/membership updates and offset revisions use CAS. Read-through is monotonic and bounded by the committed head. The offset says how far the peer has consumed. | `peerhub/core/store.py:459`, `peerhub/core/store.py:609` |
| Delivery | Execution certainty is `NOT_STARTED`, `MAY_HAVE_STARTED`, `STARTED` or `TERMINAL`. An unresolved invocation marker can survive before a `started` event. A confirmed pre-effect failure and an ambiguous post-launch error therefore take different replay paths. | `peerhub/extensions/bridge_ledger.py:282`, `peerhub/extensions/bridge_ledger.py:384`, `peerhub/extensions/bridge_ledger.py:408` |
| Settlement | The first committed result digest or acknowledgement fences later callback writes. Matching terminal callbacks are duplicates. Conflicting or late ones can add audit evidence. Materialization recovers the original response record and acknowledgement. | `peerhub/extensions/bridge_ledger.py:808`, `peerhub/extensions/bridge_ledger.py:1001` |
| Cancellation and closure | Cancellation before invoke can acknowledge without a result. Replay checks the exact delivery and prompt against `cancelled_before_invoke` and its `cancel_record_id`. Missing evidence prevents redispatch on the acknowledged latest attempt. Operator closure persists disposition, cause and queue choice under a fence. | `peerhub/extensions/ask.py:104`, `peerhub/extensions/ask.py:120`, `peerhub/extensions/bridge_recovery.py:127`, `CHANGELOG.md:27` |
| Session | Reuse checks runtime kind, workspace generation, adapter fingerprint and binding. `latest` chooses an eligible retained mapping, `fresh` starts another generation, and an exact selector validates the requested handle. Native eligibility includes vendor ID and a versioned context watermark. LOST and TOMBSTONED mappings remain historical. | `peerhub/extensions/bridge_sessions.py:190`, `peerhub/extensions/bridge_sessions.py:216`, `peerhub/extensions/bridge_registry.py:98`, `peerhub/extensions/bridge_registry.py:122` |

### Claims, deadlines and evidence of exit

`ClaimStore.acquire` enters a write transaction for (stream, peer). A live foreign owner blocks acquisition. A live renewal preserves generation, while takeover after expiry advances it. The token carries owner, scope, claim generation and workspace generation. Fenced settlement rechecks the token inside the transaction. A restore invalidates prior lineage. Lease expiry is an ownership fact and cannot establish whether a provider acted. `peerhub/extensions/bridge_claims.py:171`, `peerhub/extensions/bridge_claims.py:194`, `peerhub/extensions/bridge_claims.py:235`, `peerhub/extensions/bridge_claims.py:276`, `peerhub/core/workspace.py:71`.

For supervised native asks, the wrapper reserves the gated process and records the launch identity and original total deadline. The detached reaper verifies the tree and acknowledges readiness before gate approval. Windows uses a named Job Object and duplicates a handle into the gate. Breakaway denial retries detached launch inside the enclosing job. The observer polls through deadline + 60 seconds. A living, hung wrapper can outlast it. Later ask acquisition, non-chain batch launch and explicit monitor repair call `reap_dead_asks`, which makes at most two extra passes after its initial sweep. This gives no bounded completion time when no observer remains. `peerhub/extensions/bridge_delivery.py:303`, `peerhub/extensions/adapters/process.py:362`, `peerhub/extensions/win_job.py:172`, `peerhub/extensions/bridge_ledger.py:130`, `peerhub/extensions/bridge_ledger.py:174`, `peerhub/extensions/bridge_ledger.py:203`, `peerhub/extensions/ask.py:951`, `peerhub/cli/batch_cmd.py:293`, `peerhub/cli/monitor.py:563`.

The sweep checks the same invocation and wrapper death. It persists `orphan_timeout_requested` before a later write transaction calls `tree.terminate()`. If that transaction fails to commit, the OS signal may already have occurred. Only a durable `orphan_timeout_signalled` supports confirmed signal attribution. Observed exit after intent gives `runtime_timeout` with the original total limit and `outcome=UNCERTAIN`. Natural exit without intent gives `processes_dead`. The matching claim can expire without advancing the delivery offset. `peerhub/extensions/bridge_ledger.py:245`, `peerhub/extensions/bridge_ledger.py:543`, `peerhub/extensions/bridge_ledger.py:590`.

**Windows exception at this revision.** `open_ask_job` returns `None` on WinError 2. Named jobs omit kill-on-last-handle. Loss of all named handles can make the job unopenable even if a descendant survives. The sweep falls through to its exit branch, liveness returns `PROCESSES_DEAD` and the recovery reader returns true. Neither the durable `processes_dead` marker nor `termination_confirmed=true` produced on that path independently proves descendant exit. Access errors follow a different branch. The existing orphan suite covers surviving descendants, reaper loss, inaccessible identity and generation changes. It does not pin this last-handle case. `peerhub/extensions/win_job.py:101`, `peerhub/extensions/win_job.py:150`, `peerhub/extensions/bridge_ledger.py:555`, `peerhub/extensions/liveness.py:106`, `peerhub/extensions/bridge_recovery.py:69`, `tests/communication/package/test_orphan_deadline.py:119`.

### Reply proof and receipts

At main, cx retires settled item IDs under pressure and rejects ambiguous reuse (`peerhub/extensions/adapters/event_parser.py:565,612`; `tests/communication/test_reply_past_cap.py:69`). A provider can finish the invocation while PeerHub lacks a complete answer. The raw stdout retention budget, incremental parser, terminal/EOF evidence, selected answer buffer and live display have separate roles. A valid same-turn answer can survive a discarded classified tool record. An unclassified gap or ambiguous answer can invalidate the proof. `peerhub/extensions/adapters/process.py:451`, `peerhub/extensions/adapters/event_parser.py:192`, `peerhub/extensions/adapters/cli_runtime.py:617`.

| Consumer | Decision made now |
|---|---|
| Core/Bridge projections | `reply_complete` and `reply_completeness_version` qualify the exact materialized response. Read, catch-up and search also validate linkage. Historical proof can be unverified, and unresolved worker lifecycle can override an apparently successful terminal payload. `peerhub/_reply_completeness.py:54`, `peerhub/_reply_completeness.py:69`, `peerhub/core/store.py:541`. |
| Ask CLI | A usable file/compact answer requires a settled, error-free, attributable requested record and complete reply proof. A settled but missing/unverified output can return `class=response_output_failed` and rc 1. Plain historical replay has an explicit unverified path. `peerhub/cli/ask_cmd.py:689`, `peerhub/cli/ask_cmd.py:708`. |
| Batch | Receipt rows bind `status`, `scope`, `inspect`, verdict/score/report and the exact stream/response ID/position when verified. Failure rows can carry request or blocking identity, reason and timeout evidence. Partial or ambiguous reviews require inspection. `peerhub/extensions/batch.py:800`, `peerhub/extensions/batch.py:840`. |
| Read-only chain | `claim.json` binds the single-use batch ID and frozen task digest. Each `step-N.json` records the gate before any successor launches. Advance requires a completed, inspect-free lookup or an agreeing review/vote. `final.json` commits `event=chain_completed`, final status and rows. A step file without that final receipt establishes only the recorded step. `peerhub/extensions/chain_storage.py:166`, `peerhub/extensions/chain_storage.py:191`, `peerhub/extensions/batch.py:872`. |

### Metering and quota

The v1 provider usage envelope retains `scope`, `source`, `reported`, `normalized` and `coverage`. #657 adds an optional `factors` object at schema version 2. Validation checks the provider-specific reported fields and bounded request evidence, and recomputes derived token partitions for replay. A measured zero survives. Unavailable fields remain unknown, overlapping token categories cannot simply be added, and request-only rate evidence can survive a refusal without an inference total. `peerhub/extensions/usage_normalization.py:93`, `peerhub/extensions/usage_normalization.py:136`, `peerhub/extensions/usage_normalization.py:203`, `peerhub/extensions/usage_normalization.py:267`, `peerhub/extensions/adapters/api.py:104`.

Quota probes append evidence with observation time, source and pool scope. At read time, own and effective LEFT can differ because a qualifying shared/parent pool limits the child. PACE compares the used fraction against the elapsed window fraction. A conclusive exhausted covered pool can refuse a new ask before dispatch, while missing or stale evidence follows a different path. These facts have different units from token counters and billing observations. `peerhub/extensions/quota_capture.py:406`, `peerhub/extensions/pool_health.py:92`, `peerhub/extensions/pool_health.py:156`, `peerhub/extensions/quota_refusal.py:116`, `peerhub/extensions/billing.py:207`.

### Library state and external effects

Work and skill views can be rebuilt from ordered Core records. The skill reducer tracks which mutation records were accepted. Search builds a separate index from verified sources, and backup restoration replaces a managed workspace with a new lineage. The exit gate deletes derived projections and checks the logical result after rebuild. The status register limits restore/rebuild guarantees under concurrent mutation. `peerhub/extensions/work.py:568`, `peerhub/extensions/skill_projection.py:163`, `peerhub/extensions/search.py:388`, `peerhub/core/workspace.py:48`, `tests/continuity/test_m2_m3_exit_gates.py:170`, `docs/history/deferred-defects-2026-10-20.md:28`.

For an outbound A2A submission, the optional journal writes attempt and endpoint evidence before the transport call. Restart can recover uncertainty without repeating a possible remote effect. The journal checks dedicated-stream membership and appends in separate calls, leaving the documented multi-writer exception. Approval consumption instead hashes the exact effect payload and validates and consumes the grant within one SQLite write transaction. These are independent library contracts. `peerhub/extensions/a2a_journal.py:43`, `peerhub/extensions/a2a_journal.py:112`, `peerhub/extensions/approval.py:238`, `docs/history/deferred-defects-2026-10-20.md:32`.

### Release flow

1. **Select evidence.** The version lock and prepared state bind the checkout. Selection can adopt verified exact-head or same-tree PR evidence, or bind a candidate CI dispatch. Sharded reports bind each suite to the tested SHA, run, effective merge attempt and matrix cell. Local verification calls the provenance check conditionally on sharded topology. `tools/release_flow.py:879`, `tools/release_flow.py:1045`, `tools/release_flow.py:1207`, `tools/release_flow.py:1253`, `tools/release_ci.py:521`.
2. **Resume or abandon a stale cut.** A head mismatch stops with the old head, recorded draft ID, new head and paths for archive. `run --version V --abandon-stale` refuses unresolved create intent, checks checkout/main/tag and verifies draft identity, old target and unpublished state or absence. It creates a unique archive, copies active state, moves live/evidence paths, deletes the verified draft by ID if present and rechecks discovery. The active state is removed last. The same run can then proceed with the cut at the new head. The archive and remote deletion have separate failure points, with active state retained through the absence check. `tools/release_flow.py:1284`, `tools/release_flow.py:1300`, `tools/release_flow.py:1681`.
3. **Stage and publish.** The flow persists creation intent, verifies the recorded draft and staged evidence, waits for the hosted dry run and requires explicit publish authorization for the release flip. A read-only job verifies the packages and prepares the artifact-bound upload plan. The isolated publish job owns OIDC. G3 is observational in this release policy. `tools/release_flow.py:1379`, `tools/release_flow.py:1681`, `tools/release_ci.py:709`, `.github/workflows/publish.yml:520`, `docs/requirements.md:8`, `docs/requirements.md:42`.

## To-Be (phase B)

The following packages define the funded changes. Proposed tests use offline fixtures unless explicitly marked native. Installed-provider observations require opt-in. I00 verifies the public entries and generated inventories.

### B00 collaboration scorer

**Lane.** P1 · S · standard review · no prerequisites. New files are `tools/collaboration_score.py` and `tests/tools/test_collaboration_score.py`.

One offline package owns `tools/collaboration_score.py`, its CLI tests and the strict meter reader in `peerhub/extensions/ask_budgets.py`. Open the frozen snapshot read-only. Take the latest explicit mark per prompt. Within each transcript, deduplicate by session and tool-use ID. Join one ASK-RESULT prompt to one started delivery of the same owner and generation. Include failed joined dispatches in the byte numerator. Divide by joined dispatches and separately by replies with linked completion proof. Report coverage and null for a zero denominator. Acceptance and matched fresh/resume comparisons are observe-only.

**Per merged task stream.** Reuse the exact task:N/first-parent (#N) join on the pinned Git revision. Count a stream once per workspace lineage when its sole integration is at or after the first prompt and within the snapshot horizon. Exclude and count no match, multiple matches and a predated match separately. Count an ambiguous restored lineage in excluded_restore. Across the retained streams take every distinct delivery through the published snapshot cutoff, including failed, repeated and unmetered attempts. Report deliveries_per_merged_stream as that total divided by merged_streams. This is a rerun proxy. Record cutoff and class so post-merge follow-up work is visible.

The strict meter reader supplies one strict input/output pair per delivery. Report covered_input, covered_output and covered/total deliveries. Divide full sums by merged_streams for peer_input_per_merged_stream and peer_output_per_merged_stream only with complete coverage. An unmetered or cross-restore delta makes both rates null. Report deliveries per merged stream even when token coverage is partial. A zero denominator yields null. Lead-byte ratios use only joined ask-command results per dispatch and per verified reply.

| Scorer CLI node | Given | When | Then |
|---|---|---|---|
| `tests/tools/test_collaboration_score.py::test_latest_mark_wins` | one prompt marked accepted then rejected | read snapshot | accepted=0, rejected=1, per_acceptance=null |
| `tests/tools/test_collaboration_score.py::test_stream_issue_merge_join` | first task:552 prompt at t0, one first-parent subject "fix (#552) (#668)" at t0+3600 | score | brief_to_merge_s=3600, matched=1 |
| `tests/tools/test_collaboration_score.py::test_unmarked_fallback` | two dispatch calls returning 30 B and 50 B, one linked complete, zero marks | score | calls/dispatch=1, bytes/dispatch=40, calls/verified=2, bytes/verified=80, bytes/accepted=null |
| `tests/tools/test_collaboration_score.py::test_transcript_join_ambiguous` | one tool result contains two ASK-RESULT prompt IDs | join to seeded store | joined=0, reason=ambiguous_join, attributed_bytes=0 |
| `tests/tools/test_collaboration_score.py::test_merged_stream_complete_cohort` | two uniquely matched streams with one delivery each, meters (60,15) and (40,5) | score | deliveries_per_merged_stream=1, peer_input_per_merged_stream=50, peer_output_per_merged_stream=10 |
| `tests/tools/test_collaboration_score.py::test_merge_restore_boundary` | task:3 reused across restored lineages with no unique merge attribution | score | excluded_restore=1, merged_streams=0, cross-epoch deltas used=0 |

The same package owns `peerhub/extensions/ask_budgets.py` and `tests/communication/unit/test_meter_delta.py`. The scorer consumes `cohort_delivery_delta(conn, delivery_id, epoch) -> (input_tokens?, output_tokens?, reason?)`. Use existing provider-normalized counting and immediate prior delivery lookup (ask_budgets.py:109–160). For delivery-scoped evidence take the measured pair directly once. For cumulative evidence compare only adjacent, ordered deliveries in the same owner/store epoch, stream, peer, provider, session handle and generation. Verify each telemetry handle against its persisted delivery binding. If the handle conflicts use foreign_session; a new bound session with no predecessor gives no_baseline. Require proof both counters span exactly this delivery. Unknown epoch/order or an intervening unobserved session use gives null. Never subtract across a restore or skip an unmetered delivery. Refuse a decrease in either counter. Deduplicate by delivery ID; record excluded reasons and coverage separately. Explicitly preserve the existing fresh-session zero convention for existing budget callers. The stricter cohort reader requires a measured predecessor. No schema or provider change; diagnose rather than interpolate missing evidence.

| Proposed test in tests/communication/unit/test_meter_delta.py | Given | When strict reader scores current delivery | Then (input, output, reason) |
|---|---|---|---|
| `tests/communication/unit/test_meter_delta.py::test_consecutive_delta` | same bound generation, (100,10) then (160,25) | read second | (60,15,null) |
| `tests/communication/unit/test_meter_delta.py::test_first_in_session_unknown` | first cumulative meter | read first | (null,null,no_baseline) |
| `tests/communication/unit/test_meter_delta.py::test_counter_reset` | (160,25) then (40,5) | read second | (null,null,meter_regressed) |
| `tests/communication/unit/test_meter_delta.py::test_foreign_session` | bound delivery expects handle H; its immediately preceding telemetry names J | read current | (null,null,foreign_session) |
| `tests/communication/unit/test_meter_delta.py::test_resume_after_restore` | resumed handle reused across restored epoch | read first post-restore meter | (null,null,restore_boundary) |
| `tests/communication/unit/test_meter_delta.py::test_missing_middle_delivery` | D1 and D3 metered, D2 unmetered | read D3 | (null,null,meter_gap) |
| `tests/communication/unit/test_meter_delta.py::test_legacy_unbound` | legacy telemetry lacks bound generation | read pair | (null,null,legacy_unbound) |

### B01 tool-contract

**B01a · P0 · S · standard review · installed peer qualification.** Run the seven controls in the qualification table against each applicable installed peer, under each applicable grant. Use the real normal ask entry point, checked-in README, offline git/gh version controls, one real pytest node and the same pyright target. Capture tool calls and outputs independently of the model's summary, plus workspace diff, grant, model/adapter version and per-step result. Record restricted temp denial as observed. Only a successful actual operation qualifies its seat. B01a owns the [commands, cases and baseline results](05-contracts.md#b01a-installed-binding-observations). No fake vendor or transcript can certify parity. Native observations require a permitted installed seat; missing seats remain pending without blocking safe fixes.

**Offline evidence gate.** B01a owns `docs/adapters/evidence/tool-probe/<binding>-<grant>.json` (one versioned observation set per binding/grant, including ag-plan.json and ag-writable.json), `tools/tool_probe_evidence.py` and `tests/tools/test_tool_probe_evidence.py::test_unattempted_operation_never_qualifies`. Validate a retained JSON row with binding/version, OS, grant, operation, attempted (bool), child_rc (integer or null), expected_result and observed_result or denial. Derive qualified=true only when attempted=true, child_rc=0 and observed_result matches the operation’s expected_result. Given attempted=false, child_rc=null, observed_result=null, return qualified=false, reason=not_attempted. In the same module, `test_attempted_matching_result_qualifies` supplies attempted=true, child_rc=0 and observed_result=expected_result="OK", and expects qualified=true. The validator checks observation integrity; only a real operation can qualify a seat.

**Done for B01a.** Publish the binding/version × grant × operation matrix with expected and observed results, child rc and verification source. Mark unattempted, denied and passing cells separately. A missing seat remains unverified.

For ag use one authorized per-ask override per grant, with the shipped repository instructions intact. A skipped operation stays unverified, denied_empty counts as denial, and exhausted quota leaves the packaged wording in force. Both evidence files use the shared validator.

### B02 cc-rules

**Owned files and review.** B02 owns `peerhub/extensions/ask.py` before B07a1.2, `peerhub/extensions/adapters/cc.py`, the worker-row projection in `peerhub/extensions/batch.py:633–637`, `docs/adapters/cc.md` and `tests/communication/adapters/test_cc_rules.py`. Standard review. I00 owns compact rendering in `peerhub/cli/ask_cmd.py`. Full ask JSON already emits the result dictionary.

On the actual launch path after settled replay, check only a writable implement ask whose resolved provider kind is cc. Resolve the worker checkout and the non-bare primary checkout from Git worktree metadata. For distinct resolved roots, stat the worker’s `.claude/settings.local.json`. Set `result["cc_allow_rules"]="absent"` on FileNotFoundError, or `"unchecked"` for a present file or any other lookup failure. A bare, unresolved or same checkout yields unchecked without a rules-file stat. Read zero file contents. A preflight observation cannot block the launch. Other peers, read-only asks and settled replay omit this launch-only fact.

On ordinary success, full ask and batch JSON may carry the worker-local rules-file fact, with no copy recipe or `next_action`. Attach the copy recipe and `next_action` only on evidenced cc denial, using the shipped `denied_empty` classification (`ask.py:270`, `ask_cmd.py:307`). Only for a known-missing target in a distinct resolved worktree set `next_action="copy_cc_rules"`, `rules_source=str(main / ".claude/settings.local.json")` and `rules_target=str(worker / ".claude/settings.local.json")`. For a present or unchecked target omit the copy action and paths. The operator can inspect existing rules separately. I00 adds the fact to the compact ASK-RESULT line and the recipe to its denial hint. Machine clients read the returned fields. Batch copies the same keys when present from its worker JSON to the full task row. Keep retry manual.

In `docs/adapters/cc.md`, tell the operator to inspect the main checkout’s local rules, copy the approved file to the same relative path in the lane worktree, then resume the stream. For a fresh worktree in PowerShell, use `New-Item -ItemType Directory -Force (Join-Path $laneRoot .claude)` followed by `Copy-Item -LiteralPath (Join-Path $mainRoot .claude/settings.local.json) -Destination (Join-Path $laneRoot .claude/settings.local.json) -ErrorAction Stop` after confirming the destination is absent. Leave existing lane-local settings under operator control. In `peerhub/extensions/adapters/cc.py:39`, use “For an authorized test use python -m pytest. For an authorized type check use python -m pyright.” Verify both callers of `peerhub/extensions/adapters/common.py:78` at `peerhub/cli/ask_cmd.py:577` and `peerhub/cli/batch_cmd.py:189`.

| Proposed node in `tests/communication/adapters/test_cc_rules.py` | Entry and expected observation |
|---|---|
| `test_missing_worker_file` | Primary M has rules, distinct worker W lacks them. cc_allow_rules="absent", starts=1, rc=0. |
| `test_present_worker_file` | W has local rules. cc_allow_rules="unchecked", content_reads=0, starts=1, rc=0. |
| `test_inaccessible_worker_file` | Stat raises PermissionError. cc_allow_rules="unchecked", content_reads=0, starts=1. |
| `test_brief_command_spelling` | Ask and batch role briefs each include the two exact authorized module invocations above. |
| `test_tool_denied_recipe` | Empty terminal answer with denied actions in W with a known-missing local file. class="tool_denied", next_action="copy_cc_rules", rules_source=str(M/".claude/settings.local.json"), rules_target=str(W/".claude/settings.local.json"), starts=1, retries=0, rc=1. |
| `test_non_cc_peer_has_no_fact` | Writable cx implement ask succeeds. cc_allow_rules absent, rules_stat_calls=0. |
| `test_read_only_cc_skips_check` | Read-only cc succeeds. cc_allow_rules absent, rules_stat_calls=0. |
| `test_unresolved_copy_pair[same_checkout]` | cc_allow_rules="unchecked", rules_stat_calls=0, next_action absent. |
| `test_unresolved_copy_pair[bare]` | cc_allow_rules="unchecked", rules_stat_calls=0, next_action absent. |
| `test_unresolved_copy_pair[unresolved]` | cc_allow_rules="unchecked", rules_stat_calls=0, next_action absent. |
| `test_denied_present_target_has_no_copy_action` | W has local rules and the worker reports denial. class="tool_denied", next_action absent, rc=1. |
| `test_settled_replay_skips_check` | Replay a settled request. rules_stat_calls=0, additional_starts=0, cc_allow_rules absent. |
| `test_batch_worker_fact` | A successful cc implement worker in W lacks the file. Full tasks[0].cc_allow_rules="absent", starts=1. |

### B03 cx-scratch

**B03a · fixture only · 0.5 lane-day · permission review.** Own `tests/conftest.py` after B27 and `tests/communication/package/test_cx_scratch.py`. The operator sets PEERHUB_TEST_SCRATCH only for a writable cx test invocation with an already-granted external parent. The shipped peer marker is PEERHUB_PEER (`cli_runtime.py:45`). The fixture cannot grant filesystem access.

Require an existing absolute directory outside the resolved checkout, reject reparse components, and use an exclusive plain-mkdir child per worker/test under that parent. The measured plain-mkdir control passed child reopen under a workspace-scoped parent. Qualification still requires a real tmp_path node and fresh-child nonce read on the actual grant. Retain the built-in factory for unset, invalid or inapplicable inputs and for tests of native tempfile ownership. Keep restricted tmp_path tests marked NOT RUN until qualified.

| Proposed case in tests/communication/package/test_cx_scratch.py | Given / when | Then |
|---|---|---|
| `tests/communication/package/test_cx_scratch.py::test_root_inside_repo_refused` | ordinary directory under worktree, no reparse component | eligible=false, reason=scratch_in_repo, mkdir_calls=0 |
| `tests/communication/package/test_cx_scratch.py::test_unset_env_uses_standard_factory` | cx, PEERHUB_TEST_SCRATCH unset | built-in factory, scratch mkdir_calls=0 |
| `tests/communication/package/test_cx_scratch.py::test_reparse_parent_refused` | parent contains a symlink or junction, including under the worktree; check reparse components first | eligible=false, reason=scratch_reparse, mkdir_calls=0 |
| `tests/communication/package/test_cx_scratch.py::test_fixture_uses_scratch_child` | env names existing verified external P on qualified grant, fixture writes a nonce and reopens it | tmp_path.parent == P, plain mkdir for child, child process reads identical bytes |
| `tests/communication/package/test_cx_scratch.py::test_stale_scratch_env` | env names missing P | built-in factory, reason=scratch_missing, scratch provisioning makes zero directories outside P |
| `tests/communication/package/test_cx_scratch.py::test_other_peer_uses_standard_factory` | cc requests tmp_path | built-in factory, cx allocations=0 |
| `tests/communication/package/test_cx_scratch.py::test_worker_paths_disjoint` | two workers request same basename | distinct owned children; both sentinels survive sibling cleanup |

### B06 tool-routing

**Capability-based routing and instructions.** Some profile cards prohibit tools by family. The ag trace leaves the effect of those instructions unresolved.
**Lane** · P0 · M · independent safety review · cx wording can land immediately. The two ag grants gate the static wording.

**Owned files** · `AGENTS.md`, `peerhub/config_data/model-defaults.toml`, `peerhub/config_data/lessons.toml`, `peerhub/extensions/adapters/{ag,cx}.py`, generated views under `docs/model-profiles/`, `docs/lessons.md`, `docs/adapters/cli-options.md`, `tests/communication/package/test_tool_routing.py`.

**B06a · Grant-specific briefs.** The cx literal (extensions/adapters/cx.py:21) and cx card can land at entry. Change the ag literal (extensions/adapters/ag.py:43) and ag cards only after both B01a ag observations qualify. Plan U defers the ag literal and card changes pending both grant observations in [#686](https://github.com/greatgc-flow/peerhub/issues/686). Verify peerhub/extensions/adapters/common.py:78 through peerhub/cli/ask_cmd.py:577 and peerhub/cli/batch_cmd.py:189. The shared assemble_brief signature and TOOLS framing stay stable. B02 owns cc.py:39. B06a owns the cc/cx guidance. Use this cx brief: “Read workspace files and run the read/test commands authorized for this ask. Use git status and the named python -m pytest node within the workspace. Run python -m pyright only when granted. Keep read-only asks offline and report any unavailable operation.” Keep the cx temp restriction until B03 qualifies the actual grant. After that replace AGENTS.md:9–10 with “On a cx Windows grant qualified for an already-granted external scratch parent, run tmp_path tests using that scratch. On other cx grants run the remaining targeted tests and report tmp_path tests as NOT RUN. Keep scratch outside the repository.”

**Static ag instructions.** The wheel packages the TOML files in `peerhub.config_data` (pyproject.toml:53–56). B01a’s JSON observations are review evidence in the checkout. The release editor compares the packaged binding/version and results for both plan and writable grants before editing the three surfaces together:

- Replace the ag lane rule at AGENTS.md:33 with “ag: read files with your file reader; shell commands are limited to those your brief lists for this grant; every file you need is inside your `-w`.”
- For the concrete passing control, require `git status --short` and the named `python -m pytest` node to return child rc 0 and their expected output in **both** grants. Set `AgSpec.brief_tools` in adapters/ag.py:43 to this fixed literal: “Use the file reader for workspace reads. When the brief authorizes them, run git status --short and the named python -m pytest node only.” A plan brief lists no write operation. Keep the existing ask and batch calls to `assemble_brief(role, task, spec.brief_tools)`. They perform no evidence lookup.
- Apply the ag card replacements below. Keep the denied-command diagnosis in lessons.toml:43 and link the static brief from the generated guidance. If quota is exhausted or either control fails, retain the shipped ag instructions, adapter literal and cards. Rerun B01a before carrying the wording forward to another binding version. Any different passing subset requires its own reviewed literal and golden.

| Card and field | Replacement value |
|---|---|
| ag.standard :187 avoid_for | operations outside the qualified grant or writes in plan mode |
| ag.effort :201 use_for | read-only review and analysis with the file reader and grant-qualified commands |
| ag.effort :202 avoid_for | short votes or writes in plan mode |
| ag.deepthink :216 avoid_for | tasks requiring operations outside the qualified grant |
| ag.neon :230 avoid_for | pairing with another Neon seat or operations outside the qualified grant |
| ag.sonnet :245 avoid_for | the same batch as a cc seat on Sonnet or operations outside the qualified grant |
| ag.hydrogen :276 avoid_for | routine work or operations outside the qualified grant |

API cards (:291–387) describe transport limits and are outside this target. Scan the rendered repo-task instruction and the selected card’s use_for/avoid_for, case-folded with whitespace collapsed, for literal substrings “no tools”, “NO shell command”, “material inlined”, “material is inlined”, “tool use”, “tool-heavy work”, “tasks requiring shell commands” and “no shell fallbacks”. Also match “shell commands” in card avoid_for. The grant-qualified AGENTS sentence above is allowed verbatim. Include the active AGENTS.md lane guidance. The pre-change ag effort card and restricted ag rule give positive controls at model-defaults.toml:202 and AGENTS.md:33. Apply that prohibition check only where the named operation qualified. Unqualified grants keep the file reader rule. Verify the active Named options reference in docs/adapters/cli-options.md:8–15.

B06a regenerates the packaged profile views with `python -m tools.render_model_profiles` and verifies with --check. Regenerate docs/lessons.md with the exact render_lessons_reference command at docs/lessons.md:5; run test_lessons_generation_drift. The combined model-defaults, lesson and guidance change expects code track Tier 3 (mixed/unverified profile scope, tools/release_classify.py:548–558). Reclassify the cumulative diff at release.

**Offline acceptance.** Pin the shipped ag literal unconditionally in the baseline PR. Only the PR that changes the packaged ag literal after both B01a observations pass replaces that baseline expectation and adds the qualified ag card and literal cases. CI exercises the checked-in texts without live seats or runtime evidence files.

| Proposed test | Given | When | Then |
|---|---|---|---|
| `tests/communication/package/test_tool_routing.py::test_cx_card_has_no_toolless_override` | shipped cx fixture and revised cx guidance | scan cx card and repo instructions offline | family_prohibitions=[] |
| `tests/communication/package/test_tool_routing.py::test_ag_brief_unqualified_literal` | shipped AgSpec before qualification | assemble reviewer brief offline | exact line “TOOLS: Use granted file tools and explicitly granted tests only.” |
| `tests/communication/package/test_tool_routing.py::test_ag_card_has_no_toolless_override` | packaged ag wording changed after qualification | scan ag card and repo instructions offline | family_prohibitions=[] |
| `tests/communication/package/test_tool_routing.py::test_cx_brief_literal` | cx reviewer role and authorized reads/tests, cx.brief_tools from the actual adapter | call assemble_brief with the reviewer role | output contains the exact four-sentence cx paragraph above, including punctuation |
| `tests/communication/package/test_tool_routing.py::test_ag_brief_literal` | packaged binding after both B01a controls pass | assemble the ag reviewer brief | TOOLS line is exactly “TOOLS: Use the file reader for workspace reads. When the brief authorizes them, run git status --short and the named python -m pytest node only.” |
| `tests/communication/package/test_tool_routing.py::test_ag_brief_reads_no_files` | loaded AgSpec and in-memory role/task strings, file opens spied after imports | call assemble_brief(role, task, spec.brief_tools) | opens=0, literal appears once |

### B07 orphan-proof

#### B07a · Missing job means unknown

**B07a1 · P1 · XL · 4–6 lane-days across the three readers, native fixtures, blocked receipt, operator CLI and gauge · independent safety review.** Ship the tri-state change after the baseline tapes, offline regressions and one native Windows last-handle fixture. Preserve the detached reaper, pre-dispatch gate, existing POSIX identity checks and original launch policy. Own `peerhub/extensions/{bridge_ledger,liveness,bridge_recovery,ask,win_job}.py`, `peerhub/cli/{ask_hold,monitor,diag_cmd}.py` and their integration pins. Sweep, liveness and abandon consult the same active/empty/unknown verdict. An inaccessible or missing job gives unknown even when the wrapper died; an unacknowledged legacy death marker alone cannot bypass it. An observer with a witness handle on the reserved UUID job, closed admission and zero members settles job_active_zero directly under the reservation fence. Scope the zero check to a dead wrapper and the gate/provider tree; retain the handle through commit. If observation or commit is lost, a later sweep needs fresh proof. A second durable witness from that same observer adds no resolvable history. `peerhub/extensions/bridge_ledger.py:543–586`, `peerhub/extensions/liveness.py:106`, `peerhub/extensions/bridge_recovery.py:69`.

**Delivery units.** Land a1.1–a1.3 as one release under one shared safety review. The release gate exercises the public routes together. The reader correction ships with the tested admission barrier and actionable receipt. B29 retains the zero-start characterization. B07 flips B29's missing-job test from pinning false release to requiring a durable hold.

| Slice | Exclusive writer(s) | Done at the real entry point |
|---|---|---|
| a1.1 · tri-state | extensions/bridge_ledger.py, win_job.py, liveness.py, bridge_recovery.py | Missing job makes sweep, liveness and abandon unknown; no expiry, signal or ACK. Continuously held empty job still settles once. Native last-handle and offline reader pins pass. |
| a1.2 · characterize admission and extend receipt | extensions/ask.py, new cli/ask_hold.py exporting render_hold_receipt(result) for I00’s compact ask renderer, after a1.1 | B29 exercises the two post-TTL request paths and their race variants. The 16-cell baseline yielded zero starts. Extend _blocked_receipt and reuse the existing admission barrier. |
| a1.3 · explicit exit | cli/monitor.py and scoped apply in bridge_recovery.py after a1.1 | Preview is read-only; apply releases one matching fence, writes one audit row, keeps outcome uncertain; repeat, races and restore pass operator-exit pins. |

Revalidate the workspace generation, stream, peer, delivery, invocation, lease generation, launch identity and wrapper death under the existing write fence. Unknown leaves `reason=job_unobservable, termination_confirmed=null`. Neither TTL nor same-owner reacquisition authorizes another invocation. Keep the offset, ack and original certainty. Commit timeout intent before a later transaction rechecks the fence and calls terminate inside that transaction. An OS signal survives rollback. Report confirmed signal attribution only from committed signalled evidence. Positive empty without intent records `processes_dead`; after intent record total `runtime_timeout`, the original limit and observed termination. Both release only the matching claim and retain UNCERTAIN.

The fraction of holds is unknown until a target-shell trace. Expect a hold when caller teardown loses the reaper and the last observable job handle. A missing name alone cannot distinguish an empty tree from a surviving grandchild.

**User-visible recovery.** On an unobservable job, even a truly empty tree remains indistinguishable from a live grandchild. Keep that invocation held. Return `status=blocked_uncertain`, `reason=job_unobservable`, `next=fresh_stream_for_independent_work` plus the original stream/delivery IDs. Return before dispatch with rc 1. The compact text includes the same next token and a suggested argv template: `peerhub ask PEER --fresh --stream NEW_UNIQUE_STREAM --request-id NEW_REQUEST --query-file HANDOFF.md`. The operator checks the original workspace for effects and supplies a new independent brief before submitting. Never copy or rerun the original prompt. Do not suggest `--downstream-of` on an unknown tree: existing admission requires a stopped invocation. Rendering the suggestion creates no stream, claim or process. Share the receipt builder on the same-request and blocked-prior-result paths. `peerhub/extensions/ask.py:364`, `peerhub/extensions/ask.py:390`, `peerhub/extensions/ask.py:471`, `peerhub/cli/ask_cmd.py:351`.

Abandon preview/apply settles a delivery (bridge_recovery.py:98,145). The separate monitor orphan-override action releases only its fenced claim and preserves the uncertain outcome.

**Operator exit ships with B07a.** Alongside the fresh-stream hint, return `recovery_command=peerhub monitor orphan-override --delivery D --invocation N`. A local maintenance operator may release this specific unknown hold after inspecting possible external effects. One preview and one explicit apply suffice regardless of age. The preview is read-only; apply rechecks the full fence and records acceptance of residual risk. The guard is released, outcome remains UNCERTAIN, and no retry, acknowledgement or offset change occurs. Only separately authorized new work may start. See [fence, audit and replay tests](05-contracts.md#b07a-operator-exit). Ordinary abandon remains proof-based.

Add one read-only health count at `diag --json health` key `job_unobservable_holds`. That JSON field is the public reader for `test_diag_counts_current_fences`. Count distinct unresolved in-scope fences with a verified dead wrapper and unobservable tree. Exclude resolved fences and return null on an unavailable store.

**Windows verdict and action.** A verified dead wrapper and the current reservation fence are prerequisites for deadline enforcement. The launcher generates a fresh UUID4 job name for every launch (adapters/process.py:320). Within the trusted local-writer model, use that exact reserved name to open the job, inspect membership and signal the same handle after committed deadline intent. This preserves enforcement for active legacy jobs. The optional provider_pid and provider_created already identify the original process for identity checks (bridge_delivery.py:355, bridge_ledger.py:104). A departed provider can leave live grandchildren. Missing names supply no evidence of exit.

| Wrapper and job observation | Verdict and effect |
|---|---|
| Wrapper alive or identity unverified, any membership | Hold. No clearance to signal, write settlement or release. |
| Dead wrapper, members >0, deadline not due | Active. No signal or write. |
| Dead wrapper, opens by name, members >0, due deadline | Active. After deadline and durable timeout intent, recheck the fence and signal that same open handle inside the write transaction. |
| Witness opened by reaper or sweeper, first or subsequent read returns zero | With verified dead wrapper, closed admission and current fence, settle once. Hold the handle through commit. The initial read may already be zero. |
| WinError 2 or other observation error | Unknown. No signal, claim release or acknowledgement. |

**Witness lifetime.** The reaper itself opens the reserved name before reporting ready. Today each sweep pass opens it again and closes it on exit (bridge_ledger.py:116–129,179,203–213,555). In a1.1, lend the reaper handle to the sweep when available. Otherwise `reap_dead_asks` owns one handle per observed fence for the duration of the call. A witness is any handle opened on that reservation's name and held continuously by this observer. The handle keeps the object observable across transactions. Close owned handles in finally, including on timeout or a changed fence.

1. Verify the wrapper identity and death, reserved job name, handle rights and current fence. With positive membership and a due deadline, commit timeout intent. On the next transaction, revalidate and signal that same handle once. Commit signalled evidence before reporting confirmed attribution. A second sweeper finding committed signalled evidence observes only.
2. Poll `active()` immediately after signal and at 0.25 s intervals up to 5 s, including a final read. Use one monotonic budget per sweep call across all signalled jobs. Release the SQLite write lock between polls. On zero, open a short writer transaction, compare the full fence, recheck cancellation, acknowledgement, wrapper death and zero on the still-held handle. Write exactly one settlement and expire only the matching claim. Committed intent plus signal gives runtime_timeout/confirmed. Intent alone gives runtime_timeout/unknown attribution. A natural zero without intent gives processes_dead. All keep the outcome UNCERTAIN.
3. A failed signal-evidence commit rolls back the database write. The OS signal may have succeeded. Revalidate the surviving witness before recording exit and use only committed attribution. A stale fence discards the handle without signalling or releasing the successor. A read error, early observer exit or bound reached without zero leaves the claim held and termination unconfirmed. A positive observation still means active. If the last witness is lost and the name cannot be opened, report job_unobservable. A later successful fenced read can settle the hold.

**Why an initial zero can settle.** Zero establishes exit only for members of this job. Work handed to an external service or scheduled task can outlive it, so the outcome remains UNCERTAIN. In the trusted-writer model the wrapper creates one UUID job, assigns the gate once and duplicates its creator handle into the gate. The gate belongs to the job, so zero members excludes a live gate. A verified dead wrapper has dropped its creator handle. Subsequent PeerHub observers open only query/terminate handles (0x000C). No remaining PeerHub path can assign another process under that reservation. Require these ownership and closed-admission conditions for old reservations as well. If either is unknown, hold. [Native assignment control](02-analysis.md#windows-observer-measurement)

**Admission proof for a zero-member job.** Evaluate `admission_closed(reservation)` while holding the witness. Require all three checks below, then repeat them under the settlement fence.

1. The current claim and `launch_reserved` still identify this invocation. Require local `caller_detail` v=1, host, ns, ask_pid and ask_created, and `claim_wrapper_alive(..., reused_is_gone=True) is False`. A live wrapper, foreign host or missing creation time cannot certify closure (liveness.py:71–81).
2. The reservation’s `provider_job` matches the supervised launcher’s `Local\PeerHubAsk-<32 lowercase hex>` name. The wrapper was the only gate approver. This launch path assigns the gate to the job before publishing the reservation and sending approval (adapters/process.py:318–323,363–370 and adapters/cli_runtime.py:475–489). Zero active members excludes a gate still able to consume even a buffered approval. There is no persisted approval bit. A missing `started` row alone proves nothing.
3. This observer successfully opened that exact name with query/terminate access (0x000C, win_job.py:138), held the same handle continuously, and read zero. Access rights and membership come from the live handle. Legacy rows use the same persisted caller and job fields. Missing required identity, unrecognized launch provenance, an observation error or a changed fence withholds settlement. Optional `provider_created` identifies the provider and cannot substitute for `ask_created`.

| Proposed test | Given | When | Then |
|---|---|---|---|
| `tests/communication/package/test_orphan_operator_exit.py::test_override_missing_store` | absent selected database | monitor orphan-override --delivery D --invocation 1 through main | rc=5, store_missing, no file created |
| `tests/communication/package/test_orphan_deadline.py::test_zero_members_live_wrapper_holds` | reserved job has zero members and original wrapper identity is alive | sweep | released=0, signals=0 |
| `tests/communication/package/test_orphan_deadline.py::test_zero_missing_wrapper_creation_holds` | reserved job opens empty, caller_detail lacks ask_created | sweep | released=0, signals=0 |
| `tests/communication/package/test_orphan_deadline.py::test_gate_alive_keeps_name_openable` | native Windows, dead wrapper/reaper, live gate retains duplicate_into handle, grandchild alive | open reserved name | opens=1, members>0, verdict=active, releases=0 |
| `tests/communication/package/test_orphan_deadline.py::test_missing_job_live_grandchild_holds_claim` | native Windows fixture drops wrapper, gate and observer job handles but retains a process handle to the living grandchild | OpenJobObject returns WinError 2 and repair runs | process_state=unknown, reason=job_unobservable, replacement_count=0 |
| `tests/communication/package/test_orphan_deadline.py::test_empty_but_unobservable_offers_fresh_stream` | fake tree actually empty, last job handle gone, stale request on stream s | ask again and render receipt | status=blocked_uncertain, reason=job_unobservable, next=fresh_stream_for_independent_work, downstream=null, new_streams=0, provider_starts=0, original_hold=true |
| `tests/communication/package/test_orphan_deadline.py::test_compact_hold_has_action` | guard refuses stream s and the original ask may still be running | request compact receipt | rc=1, next=fresh_stream_for_independent_work, argv_template=["peerhub","ask","cx","--fresh","--stream","NEW_UNIQUE_STREAM","--request-id","NEW_REQUEST","--query-file","HANDOFF.md"], same_stream_retries=0 |
| `tests/communication/package/test_orphan_deadline.py::test_diag_counts_current_fences` | two unknown fenced invocations, repeated observations of one and one live wrapper | read store health twice | job_unobservable_holds=2 both times, evidence_writes=0, signals=0 |
| `tests/communication/package/test_orphan_deadline.py::test_diag_after_operator_exit` | one authorized override of the only held fence | read health | job_unobservable_holds=0, ack_delta=0 |
| `tests/communication/package/test_orphan_deadline.py::test_reservation_before_effect` | gated ca fake with recorded launch_reserved but no supervisor acknowledgement | kill wrapper | provider_effect_count=0 |
| `tests/communication/package/test_orphan_deadline.py::test_alive_hung_wrapper_keeps_owner` | verified alive wrapper stalls beyond deadline+60 and observer exits | run monitor repair | orphan_signals=0, claim_released=false |
| `tests/communication/package/test_orphan_deadline.py::test_sweep_without_observer` | dead wrapper and reaper, expired intent, reserved UUID job opened with positive membership | acquire via a new ask | one fenced signal on the observed handle, ack_delta=0; no release until verified empty |
| `tests/communication/package/test_orphan_deadline.py::test_legacy_reservation_without_creation_time` | verified dead wrapper, current fence, active reserved UUID job and no provider_created | sweep after committed timeout intent | signals=1 on the opened handle, released=0 |
| `tests/communication/package/test_orphan_deadline.py::test_zero_member_query_handle_cannot_assign` | native waiting child is the only member, creator handle closed, gate exits, fresh 0x000C handle reads zero | try to assign a second waiting child, then assign it to a separate creator-owned control job | access denied (WinError 5), control succeeds, three further zero reads on witness |
| `tests/communication/package/test_orphan_deadline.py::test_fresh_zero_closed_admission` | verified dead wrapper, admissions closed, reserved name opens with zero members | sweep | released=1, processes_dead=1, signals=0 |
| `tests/communication/package/test_orphan_deadline.py::test_sweeper_signal_then_zero_same_handle_settles` | dead wrapper and reaper, durable intent, query returns two members | signal and commit, same handle reads zero | kind=runtime_timeout, termination_confirmed=true, signal_attribution=confirmed, released=1, job_opens=1 |
| `tests/communication/package/test_orphan_deadline.py::test_sweeper_exits_before_zero_holds` | signalled job still active when observer exits and its last handle closes | next repair cannot open the name | released=0, reason=job_unobservable, termination_confirmed=null |
| `tests/communication/package/test_orphan_deadline.py::test_signal_fence_changes_before_zero` | same handle reads zero after claim replacement between transactions | settle | successor expiry unchanged, settlement_writes=0 |
| `tests/communication/package/test_orphan_deadline.py::test_two_sweepers_one_settlement` | independent connections and handles for the same fence, both observe zero after committed signal | race to settle | one runtime_timeout row, sum(released)=1, no further signal |
| `tests/communication/package/test_orphan_deadline.py::test_signal_poll_error` | active() raises after committed signal | observe | released=0, termination_confirmed=null, reason=job_unobservable |
| `tests/communication/package/test_orphan_deadline.py::test_signal_poll_budget` | committed signal, at least one member through the 5 s bound | sweep | last poll at 5 s, released=0, handles closed, no write lock across sleeps |
| `tests/communication/package/test_orphan_deadline.py::test_wrong_generation_never_signals` | restore DB after intent but before second pass | recheck token under write lock | terminate_calls=0 |
| `tests/communication/package/test_orphan_deadline.py::test_kill_commit_failure_is_ambiguous` | terminate succeeds then signalled-evidence COMMIT fails | restart with durable request and verified empty tree | kind=runtime_timeout, timeout_kind=total, signal_attribution=unknown |
| `tests/communication/package/test_orphan_deadline.py::test_natural_empty_frees_only_claim` | held matching job reports zero before any timeout request | sweep twice | one processes_dead event, offset_delta=0, outcome=UNCERTAIN |
| `tests/communication/package/test_orphan_deadline.py::test_legacy_orphan_receipt_requires_proof` | unacknowledged legacy processes_dead row and no exit witness | same owner retries after TTL | replacement_count=0, reason=tree_exit_unverified |
| `tests/communication/package/test_orphan_deadline.py::test_liveness_missing_job_is_unknown` | dead wrapper, named job returns WinError 2 | call ask_process_state through the read-only monitor | returns None, evidence rows unchanged |
| `tests/communication/package/test_orphan_deadline.py::test_abandon_does_not_bypass_hold` | process_state=unknown with expired claim | monitor abandon --stream s --ask r --apply --cause fixture --queue keep | abandon_count=0, ack_delta=0 |
| `tests/communication/package/test_orphan_deadline.py::test_pid_reuse_never_signals` | POSIX leader PID now has different boot/start identity | sweep | terminate_calls=0, process_state=unknown |
| `tests/communication/package/test_orphan_deadline.py::test_confirmed_signal_and_exit` | durable requested then signalled records, bound handle now empty | sweep | kind=runtime_timeout, timeout_kind=total, termination_confirmed=true, signal_attribution=confirmed, claim_released=true |
| `tests/communication/package/test_orphan_deadline.py::test_handle_lost_after_signal` | durable signal but no bound tree observation | repair | reason=job_unobservable, termination_confirmed=null, claim_released=false |
| `tests/communication/package/test_orphan_deadline.py::test_ask_acquire_sweeps` | expired verified orphan | ask on same stream | SweepSpy.call_sites=["ask.acquire"], offset_delta=0 |
| `tests/communication/package/test_orphan_deadline.py::test_batch_dispatch_sweeps` | ordinary non-chain batch with expired orphan | dispatch batch | trace[:2]=["batch.pre_dispatch_sweep","worker.start"], batch_sweep_calls=1 |
| `tests/communication/package/test_orphan_deadline.py::test_chain_worker_sweeps` | chain successor on s2 uses ask admission | launch successor | successor_trace[:2]=[("ask.acquire.sweep","s2"),("claim.acquire","s2")], successor_sweep_calls=1 |
| `tests/communication/package/test_orphan_deadline.py::test_diag_never_sweeps` | orphan past deadline | run diag | SweepSpy.call_sites=[], claim DB unchanged |
| `tests/communication/package/test_orphan_deadline.py::test_stream_show_never_sweeps` | orphan past deadline | stream show s | SweepSpy.call_sites=[], claim DB unchanged |
| `tests/communication/package/test_orphan_deadline.py::test_normal_terminal_clears_guard` | fenced invoke finishes locally with attributable complete reply | settle and look up the same request id | hold=false, reply_complete=true, total_provider_starts=1 |
| `tests/communication/package/test_orphan_deadline.py::test_tree_none_no_release` | expired invocation, launch.tree() returns None on WinError 2 | sweep the same fence | released=0, processes_dead rows added=0, claim.expires_at unchanged |
| `tests/communication/package/test_orphan_deadline.py::test_terminal_no_hold_on_lookup_failure` | durable acknowledged terminal; old job gone | project holds | job_unobservable_holds=0 |

### B08 capture

**Lane** · P1 · S · reply-proof review. #675 (841b10f2) landed the #667 parser fix. At pressure it retires a settled ID into a set of up to 65,536 eight-byte digests, keeps 64 current IDs and treats reuse or exhausted tracking as a gap. Above the proof budget an incomplete answer stays incomplete. Shipped CLI pins exercise oversized tool output, 192 completed commentary messages, oversized replies and retired-ID reuse. `peerhub/extensions/adapters/event_parser.py:16–18,565–569,609–620`, `tests/communication/test_reply_past_cap.py:43–79`.

**Owned files and seam** · `peerhub/cli/ask_capture_hint.py` exports `incomplete_hint(peer, stream) -> str`, used by I00 at `peerhub/cli/ask_cmd.py:729`, `tests/communication/adapters/test_tool_output_capture.py`, boundary fixture in `tests/communication/test_reply_past_cap.py`. On reply_incomplete direct the lead to the same peer and stream with a **new** request ID and a report-only brief. Replay of the original successful request still returns its original response. No parser redesign or automatic retry. The first task:552 result had output_truncated and oversized_event_count=1; task:656 had neither on its incomplete result. Neither retained ordered wire bytes. Preserve this distinction before reopening the classifier. [Harness](05-contracts.md#b08-capture-harness)

| Proposed test | Given / when | Then |
|---|---|---|
| tests/communication/adapters/test_tool_output_capture.py::test_incomplete_hint_report_only | unclosed final message on retained cx stream s; render compact failure | reason=reply_incomplete, next_action=resume_report_only; hint names cx, s, a new request ID and report-only turn; auto_starts=0 |
| tests/communication/adapters/test_tool_output_capture.py::test_replay_after_capture | 80 tool outputs ×16 KiB, 64 settled commentary messages, final OK and EOF; repeat original request ID | response="OK", reply_complete=true, same linked response ID, provider_starts=1 total |
| tests/communication/test_reply_past_cap.py::test_retired_set_full | 65,599 distinct settled commentary IDs then a settled final OK | terminal EOF at capacity | reply_complete=true, response=OK |
| tests/communication/test_reply_past_cap.py::test_retired_set_overflow | same input plus one distinct settled commentary before terminal EOF | observe proof | reply_complete=false, answer_loss=true |

Feed the two retired-set cases directly to the cx parser and inspect its reply-proof output. The smaller replay fixture exercises the CLI. Offline boundary replay on main: the control and overflow selected the same text OK; answer_loss changed false → true at the extra ID. **Done** · Run the shipped four test functions and the four residual cases. Reopen streaming-classifier work only on a new minimized wire trace that fails on this base.

### B09 quota-source

**Quota observation provenance.** A false zero blocks legitimate work or misattributes another login.
**Lane** · P1 · M · independent safety review · prerequisites none.

**Owned files** · `peerhub/extensions/quota_capture.py`, `peerhub/extensions/quota_read_model.py`, `peerhub/extensions/quota_refusal.py`, `peerhub/extensions/diag_quota.py` (read-only projection), `tools/quota_report.py`, `tools/live_gate.py`, `peerhub/extensions/quota_probes/claude.py`, `peerhub/extensions/quota_probes/agy.py`, `tests/communication/observation/test_bound_quota_capture.py`.

Persist `source,account_scope,observed_at,captured_at,capture_complete` in the existing observation row. Use observations.source, observed_at and captured_at as authoritative columns and observations.payload_json for account_scope and capture_complete. The five-field reader projects one row. Keep Core user_version=4 and observation envelope version "1.0" (peerhub/extensions/observation.py:53–64, peerhub/extensions/observation_model.py:93–102). Compute scope from resolved runtime config including override, redact raw identifiers, preserve source timestamp. Require scope equality, successful probe, complete mapped rows and both times within existing freshness window. Preflight, diag and quota-based deferral share the verdict. Old unbound capture is unknown. Independent fresh refusal evidence keeps its current precedence.

Proposed capture/reader seam: `quota_verdict(capture: Mapping, *, account_scope: str, now: datetime, max_age_s: int) -> tuple[str, str | None]`. Return (quota_state, quota_reason) to both preflight and diag; capture writes remain with the provider probe.

**Implementation split.** B09 owns capture and probe parsing, the read model and reports, diag, the quota gate, and peer-selected G3. The gate accepts an optional keyword-only `account_scope` and preserves compatibility with `refuse_blocked_pool(db, peer, pools, *, now=None)`. With scope omitted, any fresh MEASURED zero for an applicable pool blocks as before, including a bound probe row. Keep `test_quota_preflight_uses_fresh_plan_exhaustion` (R-ask-quota-preflight) unchanged. Independent provider refusals retain their precedence. Exercise the gate with explicit scope and pools in offline fixtures. Plan U applies to both steps, with X-authored implementation and offline checks using fake providers and subprocesses.

**B09i · Ask integration after B07 closes.**
**Lane** · P1 · S · independent safety review · prerequisites B07, B09.

The B09i X writer owns `peerhub/extensions/ask.py` and the three normal-entry regressions in `tests/communication/observation/test_bound_quota_capture.py`. Resolve the account scope from the selected runtime configuration, including overrides. Pass the scope and a separate list of applicable pools to `refuse_blocked_pool` for preflight only. Keep the existing `quota_pools` assignment and `record_refusal` call (`ask.py:837` and `ask.py:1062`) unchanged. Refusal rows are pool-scoped, so recording an override's refusal through that path would block the default account. If scope cannot be resolved, omit `account_scope` and apply the omitted-scope rule to the applicable pools.

**B09i done.** Through normal ask entry a matched, complete, current zero blocks dispatch. An unresolved scope with fresh measured pool exhaustion also blocks. An override provider refusal leaves the default account free to start.

**G3 consumer.** Add `g3_quota_deferral(capture, account_scope, now, max_age_s)` in `tools/live_gate.py`. In `run_stages` (`tools/live_gate.py:47`), after explicit opt-in and removal of stale stage reports, call it before launching a peer-selected live stage. Resolve the selected peer’s current bound account and consume the same read-only `quota_verdict` as preflight. Only a confirmed zero for that scope permits deferral. Report the reason, skip that subprocess and return observationally deferred (nonpassing rc 1, no passing JUnit). Missing capture, stale evidence, mixed-peer selection or unavailable scope runs the selected stage normally. Keep publish eligibility independent. Wire the stale-zero fixture through this caller with a fake subprocess and assert one start.

Parameterize the incomplete and malformed report cases independently over claude and agy. Compute each UTC age as now − timestamp. For the provider source allow a proposed SOURCE_FUTURE_TOLERANCE_S=2: age in [−2, max_age_s] passes and age below −2 gives source_future. Capture time is from the local clock and must be in [0, max_age_s]. Older timestamps give source_stale or capture_stale. Keep observed_at and captured_at intact so ObservationView.skew_seconds (observed_at − captured_at, observation_model.py:211) remains available for diagnosis.

**Rejected alternative.** Treating the log reread time or a missing percentage as a new zero changes dispatch decisions.

**B09 done.** The scoped gate recognizes a bound, current zero. Unknown and stale reports allow the fake start and cannot defer G3. The reader reports coverage and preserves schema version 4.

B09 exercises the verdict and the quota gate with offline fixtures. B09i owns the three normal-entry tests marked below.

| Proposed test | Given | When | Then |
|---|---|---|---|
| `tests/communication/observation/test_bound_quota_capture.py::test_different_claude_root` | runtime override B and complete zero from root A | evaluate the bound verdict | quota_state=unknown, quota_reason=scope_mismatch |
| `tests/communication/observation/test_bound_quota_capture.py::test_dispatch_gate[301-fixture-account-evidence4-True]` | matched zero with stale source and capture | fake dispatch | rc=0, provider_starts=1 |
| `tests/communication/observation/test_bound_quota_capture.py::test_bound_verdict[changes1-blocked-None]` | matched complete zero, source age 60 s, fresh capture, max_age_s=60 | evaluate the bound verdict | quota_state=blocked |
| `tests/communication/observation/test_bound_quota_capture.py::test_bound_verdict[changes0-unknown-source_stale]` | matched complete zero, source age 61 s, fresh capture, max_age_s=60 | evaluate the bound verdict | quota_state=unknown, quota_reason=source_stale |
| `tests/communication/observation/test_bound_quota_capture.py::test_schema_version_unchanged` | v4 store, scoped capture | write and reopen | five fields round-trip, PRAGMA user_version=4, envelope schema_version="1.0" |
| `tests/communication/observation/test_bound_quota_capture.py::test_bound_verdict[changes5-unknown-capture_stale]` | fresh source, capture age 61 s, max 60 | evaluate the bound verdict | quota_state=unknown, quota_reason=capture_stale |
| `tests/communication/observation/test_bound_quota_capture.py::test_bound_verdict[changes6-unknown-capture_future]` | fresh source, capture 1 s ahead | evaluate the bound verdict | quota_state=unknown, quota_reason=capture_future |
| `tests/communication/observation/test_bound_quota_capture.py::test_bound_verdict[changes2-blocked-None]` | matched complete zero, source now+2 s, capture now | evaluate the bound verdict | quota_state=blocked |
| `tests/communication/observation/test_bound_quota_capture.py::test_bound_verdict[changes3-unknown-source_future]` | matched complete zero, source now+3 s, capture now | evaluate the bound verdict | quota_state=unknown, quota_reason=source_future |
| `tests/communication/observation/test_bound_quota_capture.py::test_bound_verdict[changes4-unknown-source_future]` | observation tomorrow | evaluate the bound verdict | quota_state=unknown, quota_reason=source_future |
| `tests/communication/observation/test_bound_quota_capture.py::test_incomplete_probe[claude]` | unsuccessful exit plus all-zero rows | project | capture_complete=false, quota_state=unknown |
| `tests/communication/observation/test_bound_quota_capture.py::test_incomplete_probe[agy]` | unsuccessful exit plus all-zero rows | project | capture_complete=false, quota_state=unknown |
| `tests/communication/observation/test_bound_quota_capture.py::test_malformed_report[claude]` | successful exit missing required pool fields | project | capture_complete=false, quota_reason=incomplete_capture |
| `tests/communication/observation/test_bound_quota_capture.py::test_malformed_report[agy]` | successful exit missing required pool fields | project | capture_complete=false, quota_reason=incomplete_capture |
| `tests/communication/observation/test_bound_quota_capture.py::test_dispatch_gate[0-fixture-account-evidence4-True]` | matched current complete zero | fake dispatch | rc=2, quota_blocked, provider_starts=0 |
| `tests/communication/observation/test_bound_quota_capture.py::test_confirmed_zero_through_ask_entry` (B09i) | override runtime with a matched, complete, current zero | `main ask` | rc=2, `quota_blocked`, provider_starts=0 |
| `tests/communication/observation/test_bound_quota_capture.py::test_override_refusal_not_recorded` (B09i) | override reaches a fake provider that returns a quota refusal | `main ask` with override, then with the default account | no new refusal row, default ask provider_starts=1 |
| `tests/communication/observation/test_bound_quota_capture.py::test_unresolved_scope_through_ask_entry` (B09i) | scope unresolved and an applicable pool has a fresh MEASURED zero | `main ask` | rc=2, quota_blocked, provider_starts=0 |
| `tests/communication/observation/test_bound_quota_capture.py::test_bound_verdict[changes9-unknown-scope_unverified]` | legacy row lacking account_scope | evaluate the bound verdict | quota_state=unknown, quota_reason=scope_unverified |
| `tests/communication/observation/test_bound_quota_capture.py::test_g3_deferral_requires_bound_capture[301-0-1]` | successful probe reports stale zero for bound account | `run_stages` for the selected peer with a fake subprocess | rc=0, subprocess_starts=1 |

### B13 release-provenance

**Provenance on every verification route.** The default direct verifier and unsharded local path can skip provenance.
**Lane** · P1 · M · independent safety review · writer prerequisite the B25 baseline tape (no production move); owner hold until 8 December. Design/fixtures can proceed separately.

**Owned files** · `tools/release_ci.py`, `tools/release_flow.py`, `tests/communication/package/test_release_publish.py`, `tests/communication/package/test_release_provenance_routes.py`.

Resolve the protected topology from verified candidate root or require its bound plan and digest for every entry point, including direct `--verify-ci-reports` and local reuse. Reject unsupported historical topology before eligibility. Verify SHA/run/effective attempt/cell on every suite and retain independent required-case checks. Remove only imports proven unused after conversion.

Use the same topology resolver for candidate selection, direct verification and the local flow. Map errors to stable machine reasons and concise human messages, e.g. `candidate_topology_required` → `Candidate report verification requires a bound shard plan.` Current branch points are `tools/release_ci.py:999` and `tools/release_flow.py:1217`.

**Verifier and fixture.** Both callers supply the bound plan, tested SHA, run ID, effective merge attempts by cell job, protected required-case path and the verified report digests. Each Report is (path: Path, cell: str, sha256: str, root: Element). Check the file digest before parsing. Reuse ci_platform.verify_candidate_report for every Report, including every testsuite. It raises ValueError (tools/ci_platform.py:760–784), which the direct verifier maps to rc 1 (tools/release_ci.py:1297–1298). The machine reasons below are proposed. Use ci_platform.REQUIRED_RELEASE_CASES and release_ci.SHARD_PLAN_REL for the protected inputs.

Seed .peerhub/work/release-flow/state-{version}.json at flow.state_path using serialized State(head="a"*40, ci_run_id=42, initial_ci_attempt=1) and its remaining defaults. Stub the local unsharded route and downloaded reports, leaving the protected plan unavailable in the rejection case. For reuse, copy the hosted fixture at tests/communication/package/test_release_publish.py:818–852. Use tested="b"*40, run=42, the protected plan and its enumerated merge attempts. Wrap one valid suite in testsuites, append a second suite with copied properties and change only shard.run_id to "43". Recompute that file’s receipt digest. Suite one and the hash check pass before suite two rejects provenance.

**Rejected alternative.** Allowing absent plans for local runs keeps the bypass.

**Acceptance.** Same rejection codes across both routes, rc=1 and no publish on verification failure.

| Proposed test | Given | When | Then |
|---|---|---|---|
| `tests/communication/package/test_release_provenance_routes.py::test_direct_without_plan` | direct --verify-ci-reports without bound root or plan | verify | rc=1, reason=candidate_topology_required |
| `tests/communication/package/test_release_provenance_routes.py::test_unsharded_local` | local state with no protected topology | verify | rc=1, reason=candidate_topology_required |
| `tests/communication/package/test_release_provenance_routes.py::test_reuse_second_suite` | correct first suite, second suite has wrong run under otherwise reusable candidate | verify | rc=1, reason=report_provenance_mismatch, publish_calls=0 |
| `tests/communication/package/test_release_provenance_routes.py::test_missing_required_case` | valid suite identity omits one protected case | verify | rc=1, reason=required_case_missing |
| `tests/communication/package/test_release_provenance_routes.py::test_hosted_explicit_wrong_plan` | plan digest differs from protected candidate data | verify reports | rc=1, reason=candidate_topology_mismatch, accepted_cells=0, publish_calls=0 |
| `tests/communication/package/test_release_provenance_routes.py::test_bound_all_cells` | both supported cells match all required cases | verify | rc=0, reason=null |

### B14 release-resume

**Owned files and review.** Protected tier, independent safety review. Own `tools/release_flow.py` after B13 and before B20b, `docs/m1_spec/tools/validate_package.py`, the regenerated `docs/m1_spec/{MANIFEST.json,SHA256SUMS.txt,PACKAGE_VALIDATION.txt}` and `tests/communication/package/test_candidate_ref_lifecycle.py`. B14 also owns the dispatch pin in `tests/communication/package/test_release_flow.py` and the G3 compatibility pin in `tests/communication/package/test_rel_validator_evidence.py`. Start after the 8 December hold.

**Candidate ref.** In ReleaseFlow.dispatch replace the empty-lease git push (release_flow.py:957–965) with the existing post_json helper used for preparation refs. POST git/refs with the full ref and target commit. On POST failure, `checked` includes gh stderr in FlowError (release_flow.py:238–242). Recognize the terminal `(HTTP 422)` suffix as workflow_run does for 404 at :929. Fake rc=1 and stderr `gh: Reference already exists (HTTP 422)`; propagate every other error. Only this POST failure permits GET git/ref/heads/rel/ci-<sha>. Verify the response’s full ref and object SHA against the request. Compare full 40-digit hex SHAs case-insensitively and preserve the exact requested ref name. Missing, malformed or different identity raises FlowError before workflow dispatch. A matching prior-cut ref or a resume after ref creation and before workflow dispatch takes the same 422 path. This check binds the ref only.

**Validator.** Today validate_package.py:298 checks blocking/on_fail for G3 and :322 checks its G5/G7 ancestry and required publish evidence. Keep both G3 diagnostics byte-identical: `G3 must be non-blocking and OBSERVE` and `G3 cannot be a publish or invariant dependency or required publish evidence`. Apply the same checks to other phase="live" gates with the new `Live gate …: <id>` diagnostics only for those other IDs. Use the existing transitive ancestor sets. Preserve the separate blocking/OBSERVE rule. Run seal_package.py for any implementation edit under docs/m1_spec.

| Proposed node in tests/communication/package/test_candidate_ref_lifecycle.py | Fixture | Required result |
|---|---|---|
| `test_created_ref` | POST creates the ref (201) | create_calls=1, lookups=0, workflow_dispatches=1, git_pushes=0 |
| `test_same_ref_on_422` | Same full ref from an earlier cut, matching SHA in mixed case | create_calls=1, lookups=1, workflow_dispatches=1 |
| `test_different_ref_on_422` | GET returns the requested ref at a different full SHA | FlowError, lookups=1, workflow_dispatches=0 |
| `test_422_lookup_fails[404]` | POST 422 then GET 404 | FlowError, lookups=1, workflow_dispatches=0 |
| `test_422_lookup_fails[503]` | POST 422 then GET 503 | FlowError, lookups=1, workflow_dispatches=0 |
| `test_422_wrong_identity` | Parameterize wrong full ref at the same SHA, short SHA and 40-character non-hex SHA | FlowError, lookups=1, workflow_dispatches=0 |
| `test_other_error_propagates` | POST fails with 403 | FlowError, lookups=0, workflow_dispatches=0 |
| `test_blocking_live_gate` | Add G8 with phase="live", blocking=true, on_fail="HOLD", outside both ancestor sets | errors contains “Live gate must be non-blocking and OBSERVE: G8” |
| `test_live_ancestor` | Add G8 with phase="live", blocking=false, on_fail="OBSERVE", then add G8 to G5.depends_on | errors contains “Live gate cannot be a publish or invariant dependency: G8” |
| `test_g3_messages_unchanged` | Add G3 to G5.depends_on in the shipped graph | gate errors exactly ["G3 cannot be a publish or invariant dependency or required publish evidence"], zero generic Live gate messages |
| `test_live_gate_as_publish_evidence` | Add nonblocking OBSERVE G8 and list G8 in G5.evidence only | errors contains “Live gate cannot be a publish or invariant dependency: G8” |
| `test_shipped_package_still_valid` | Validate the shipped gate graph | errors=[] |

At a2641ecd, running the existing DAG checks on the shipped graph and then on each G8 fixture produced an empty error list in all four cases. Ref cases exercise ReleaseFlow.dispatch with a fake command runner and count workflow dispatch separately from ref creation. Validator fixtures use a disposable copy of the sealed package. Mutate its release-gates.json, regenerate its seal, and inspect the validator’s emitted `ERROR: ` lines as its error list. The new G8 cases each isolate a defect the G3-specific checks miss. No production package is mutated by a test.

**Existing regression pins.** In `test_dispatch_pins_candidate_after_main_advances` replace the push assertion with zero git pushes, one `post_json("git/refs", {"ref": ref, "sha": SHA})`, then one `dispatch_workflow("ci.yml", branch, "full_matrix=true")`. The second lookup reuses the run and the off-main case performs neither effect. Keep `test_rel_004_validator_rejects_g3_as_publish_evidence` passing with its existing stdout assertion. Review the ordered-effect change in the B14 diff. At capture `68d81e67`, B25’s `test_identical_remote_trace` stubs `select_ci` and has no candidate push to replace; rerun its existing trace.

### B16 hosted-budget

**#571 · Verify, then close.** PR CI is already sharded at a2641ecd. The union and protected path already ship; topology alone cannot prove elapsed time. Release owner, read-only, no code or independent review. Record the sample and disposition in the existing #571 lane handoff.

When read-only history is available, sample the latest ten PR and ten main runs after sharding. Record run, topology, release-sized coverage and queue-to-completion seconds. Close #571 on complete eligible samples within 900 seconds each. An overrun remains open and incomplete evidence gives unknown.

### B18 receipt-budget

**Lane** · P1 · S · standard review. Depends on the frozen snapshot and B19 scoped lookup; scoring can land independently.

**Owned files** · `peerhub/cli/ask_receipts.py`, `docs/roles/implementer.md`, `docs/collaboration.md` and `tests/communication/package/{test_ask_machine_output,test_receipt_budget}.py`. I00 owns the ask_cmd.py delegation.

**Seam** · `emit_receipt(args, result, rc)` appends evidence_ref to the single-result projection and includes next_action only when actionable.

**I00 hand-off** · After registering scoped show and delegating the ask receipt branches, replace the single evidence_ref command line in the [implementer hand-back](../../roles/implementer.md#hand-back) with the scoped full lookup. Pass pre-store failure codes as the receipt reason. The interim command opens the retained prompt and the receipt's evidence_ref stays the same prompt ID.

**Done** · The implementer hand-back also fits ≤2,000 UTF-8 bytes including LF. B18 owns the marked hand-back template in `docs/roles/implementer.md` alongside its CLI files. Keep the existing verification/NOT RUN and evidence requirements. Render four labelled plain-text lines (status, verification, next_action, evidence_ref). Budget field values after escaping newlines at 96/840/600/240 UTF-8 bytes respectively; overflow points to a scoped record with full details. A reference must resolve intact. The single ask receipt fits ≤1,000 UTF-8 bytes including LF, original rc and scope, one scoped lookup for retained detail. Test exact success/failure bytes, overflow, timing and opaque foreign IDs. [Receipt contract](05-contracts.md#b18-compact-outcome)

| Proposed test | Given | When | Then |
|---|---|---|---|
| `tests/communication/package/test_ask_machine_output.py::test_windows_path_and_cpu_notice` | path C:\users\lane and admission warning | capture split descriptors from ask --json | 1 JSON document, decoded path identical, decoded JSON stderr field contains the original admission warning, extra_asks=0. |
| `tests/communication/package/test_receipt_budget.py::test_golden_success` | verified scoped OK fixture in contract | ask --receipt-only | rc=0, stdout exactly the 256-byte success line |
| `tests/communication/package/test_receipt_budget.py::test_golden_failure` | quota_blocked pre-effect failure, original rc 2 | ask --receipt-only | rc=2, stdout exactly the 280-byte failure line |
| `tests/communication/package/test_receipt_budget.py::test_exact_byte_boundary` | shaped row including report fits in exactly 1,000 B | render | 1,000 B including LF, report retained |
| `tests/communication/package/test_receipt_budget.py::test_unicode_overflow` | durable scoped ask, multibyte report makes 1,001 B | render and resolve prompt once | ≤1,000 B, report=null, inspect=true, next_action=fetch, full reply equals original |
| `tests/communication/package/test_receipt_budget.py::test_timed_out_receipt` | scoped p with recorded timeout and unknown termination, no verified response | render | rc=1, evidence_ref=p, inspect=true, timeout_event.termination_confirmed=null, provider_starts=0 |
| `tests/communication/package/test_receipt_budget.py::test_foreign_locator` | request from different generation or owner | show ask ID --full | reason=unknown_id, records_returned=0 |
| tests/communication/package/test_receipt_budget.py::test_peer_first_routing_recipe | read docs/collaboration.md | assert literal text | “Route repository work to a peer with the required grant. Use a native seat when no qualified peer is available, and record the reason.” |
| tests/communication/package/test_receipt_budget.py::test_handback_template_budget | load the real implementer template; fill all four fields to their byte maxima including multibyte values | render and encode including final LF | ≤2,000 bytes; status, verification, next_action and evidence_ref present with their full values; evidence locator resolves |

### B19 wait

**B19a · P1 · S · standard review.** Close #588 item 1 as not planned. A host-background ask wakes its launcher. For a parallel wave the guide uses one host-background `peerhub batch run <manifest> --batch-id ID --max-parallel n --receipt-only`. A separate observer in the sample had only a file path. ASK-RESULT exposes the prompt ID at completion (ask_cmd.py:351–365).

**I00 guide item.** After registering scoped show, add `peerhub show ask PROMPT_ID --full` to the guide for retrieving retained evidence by the ID in ASK-RESULT. Update `test_wait_guide` to require the example and verify that it parses with the public CLI.

**Ownership.** job_views.py and terminal_marker.py are new. B19 owns peerhub/cli/{guide,job_views,terminal_marker,batch_cmd}.py and tests/communication/e2e/test_wait_job_views.py. After durable settlement the formatter appends one human log line, `DONE` or `STOP: <reason>`. I00 connects it in cli/ask_cmd.py and registers scoped show. B19 connects it in cli/batch_cmd.py after committed final.json. The wrapper forwards the producer marker once. Machine stdout keeps its existing contract. Show opens the selected store read-only, checks caller scope, generation and requested prompt kind, and returns only its linked response. A foreign ID yields rc 1 / unknown_id. Show performs zero provider starts, sweeps and writes.

| Proposed test | Given | When | Then |
|---|---|---|---|
| `tests/communication/e2e/test_wait_job_views.py::test_show_missing_store` | --db selects an absent path | show ask ID --full via main | rc=5, store_missing, no database created |
| `tests/communication/e2e/test_wait_job_views.py::test_show_full` | scoped prompt rec-000000000001 has verified response rec-000000000002 | show ask rec-000000000001 --full | rc=0, requested_record_id=rec-000000000001, response_record_id=rec-000000000002 |
| `tests/communication/e2e/test_wait_job_views.py::test_marker_once_through_wrapper` | producer emits DONE, wrapper forwards its log | read complete human log | DONE count=1 |
| `tests/communication/e2e/test_wait_job_views.py::test_no_marker_before_final_json` | inject commit fault before chain final.json is durable | finish producer | DONE count=0 |
| `tests/communication/e2e/test_wait_job_views.py::test_successful_ask_marker` | settled ask, enabled human log | render completion | final human line="DONE", marker count=1, machine stdout unchanged |
| `tests/communication/e2e/test_wait_job_views.py::test_last_log_marker` | producer finishes failed chain | read last human log line | line="STOP: quota_blocked", marker_count=1 |
| `tests/communication/e2e/test_wait_job_views.py::test_wait_guide` | funded base | render guide | contains “background batch” and “Use the --response-out path you supplied”, no wait command advertised; guide including LF ≤1,600 UTF-8 bytes, prescribed poll loops=0 |

**Done.** The guide fits 1,600 bytes, each human log ends with one durable terminal marker and scoped show retrieves the verified response by the ID in ASK-RESULT.

### B20 lead-output

**B20a · Review summary.** P1 · S. Close #584 item 1 on shipped --response-out, its verified UTF-8 writer and ASK-RESULT fields ask, stream, request and out (peerhub/cli/ask_cmd.py:87,351–365). The ordinary success line measured 58 B and the file-output fixture measured 115 B. B19 provides scoped full retrieval.

**B20a also owns #584 item 6** in docs/release-workflow.md and its test_release_writer_doc_fixture before handing the test module to B20b. Route every SAFETY correction to a writable effort seat with the original review file, followed by independent recheck.

B20a owns peerhub/cli/review.py, docs/roles/reviewer.md, the writer handoff in docs/release-workflow.md and tests/communication/package/test_lead_output_contract.py. I00 registers review. B20b owns the pure summary parser in tools/release_flow.py.

B20a documents the shipped outer frame in the Scoring review section of docs/roles/reviewer.md and reuses `parse_review_receipt` (peerhub/extensions/batch.py:769). That parser requires the whole file to match the frame and returns verdict, integer score, report text and blocker flag. The new summary grammar applies within the report body. An empty-findings file is exactly these lines, with an optional final LF:

```text
VERDICT: AGREE
SCORE: 95/100
REPORT
SAFETY: none
PRE-EXISTING: none
EDGE: none
END REPORT
```

Accept the existing AGREE/OBJECT verdicts and 0–100 score syntax. Require each category once in the order shown. For findings, use the heading alone with its colon and one or more following lines starting with `- ` or a decimal number, period and space. Count nonempty top-level items. Indented continuations belong to the preceding item. Map PRE-EXISTING to PRE. Any failed outer parse, missing or repeated category, or unclassified text gives rc 2 / review_format_invalid. Existing chain reviews retain their own acceptance rules.

**B20b · pure parser, 0.25–0.5 lane-day.** The #584 item 5 false stop came from a caller-side grep. At a2641ecd, tools/release_flow.py checks hosted CI results and runs neither pytest nor pyright. The funded Python entry point is `tools.release_flow.parse_tool_summary(tool, rc, text)`. Call it directly with captured output. It returns "failed" for nonzero rc. At rc 0 require exactly one final count line for the named tool. Zero pyright errors or positive pytest passes with no failures/errors yield "passed". Positive errors or failures yield "failed". Missing, unrecognized or multiple final summaries yield "unknown". The helper runs no commands and has no release-flow caller.

| Proposed test | Given | When | Then |
|---|---|---|---|
| `tests/communication/package/test_lead_output_contract.py::test_two_files_two_lines` | valid reviews a and b, scores 95 and 91, all counts zero | review summary a b | rc=0, lines=["a SCORE 95 SAFETY 0 PRE 0 EDGE 0","b SCORE 91 SAFETY 0 PRE 0 EDGE 0"] |
| `tests/communication/package/test_lead_output_contract.py::test_second_review_invalid` | valid a, malformed b | review summary a b | rc=2, stdout empty |
| `tests/communication/package/test_lead_output_contract.py::test_empty_findings` | framed review score 95 with SAFETY none | review summary r | stdout="r SCORE 95 SAFETY 0 PRE 0 EDGE 0\n", rc=0 |
| `tests/communication/package/test_lead_output_contract.py::test_mixed_findings` | score 89, numbered safety and bulleted pre-existing and edge | summarize r | stdout="r SCORE 89 SAFETY 1 PRE 1 EDGE 1\n", rc=0 |
| `tests/communication/package/test_lead_output_contract.py::test_pyright_zero_at_column_zero` | Column-zero summary from #584 | `parse_tool_summary("pyright", 0, "0 errors, 0 warnings, 0 informations")` | `"passed"` |
| `tests/communication/package/test_lead_output_contract.py::test_pytest_summary_with_failures` | Captured output | `parse_tool_summary("pytest", 0, "3 failed, 10 passed in 1.2s")` | `"failed"` |
| `tests/communication/package/test_lead_output_contract.py::test_missing_tool_summary` | Captured output | `parse_tool_summary("pyright", 0, "")` | `"unknown"` |
| `tests/communication/package/test_lead_output_contract.py::test_pytest_nonzero` | Captured output | `parse_tool_summary("pytest", 1, "10 passed in 1.2s")` | `"failed"` |
| `tests/communication/package/test_lead_output_contract.py::test_pytest_equals_delimiters` | pytest delimiters | `parse_tool_summary("pytest", 0, "===== 10 passed in 1.2s =====")` | `"passed"` |
| `tests/communication/package/test_lead_output_contract.py::test_two_summaries_unknown` | two final count lines | `parse_tool_summary("pytest", 0, "10 passed in 1.2s\n3 failed in 0.5s")` | `"unknown"` |
| `tests/communication/package/test_lead_output_contract.py::test_review_score_out_of_range` | otherwise valid frame with SCORE: 101/100 | summarize | rc=2, reason=review_format_invalid |
| `tests/communication/package/test_lead_output_contract.py::test_malformed_review` | unframed text claims a score | review summary r | rc=2, reason=review_format_invalid, accepted_scores=0 |
| `tests/communication/package/test_lead_output_contract.py::test_release_writer_doc_fixture` | approved release cross-check procedure | read the named section of docs/release-workflow.md | literal instructions contain “one writable effort lane per SAFETY fix”, “attach the original review”, “independent recheck” and “the lead does not edit source” |

### Characterization

One test-only package replays four in-flight modules against a2641ecd. Each feature owner reviews any changed inline expectation with the feature diff.

| Module under tests/communication | Capture | Required observation |
|---|---|---|
| package/test_ask_refactor_contract.py | lane/b23, 2ce38fc3 | Preserve request replay, output bytes and provider start count. |
| adapters/test_native_delivery_characterization.py | lane/b24, 2b562e50 | Preserve launch argv, event order, terminal proof and drain errors. |
| package/test_release_flow_characterization.py | lane/b25, 68d81e67 | Preserve ordered remote effects, state bytes and publish count. |
| bridge/test_orphan_settlement_characterization.py | lane/b29, fef6153b | Pin false release when the Job Object is missing until B07, then require the durable hold. The 16 post-TTL variants started zero providers. |

### B27 test-isolation

**Hermetic lightweight test fixtures.** All 9,656 items in the a2641ecd collection inherit tmp_path_factory, including arithmetic-only tests.
**Lane** · P1 · M · standard review of test isolation · no scheduling prerequisite. Hand tests/conftest.py to B03 after the pilot.

**Owned files** · `tests/conftest.py`, `tests/communication/package/test_test_environment_isolation.py`.

Characterize injected config, environment, default markers and real store isolation first. An earlier restricted run of test_failed_cpu_reads_stay_unknown_when_no_core_count_is_available stopped at tests/conftest.py:84 (WinError 5). Run that node (tests/communication/diag/test_diag_plan_load.py:88) with a failing base-directory spy so the baseline reproduces even where allocation succeeds. Remove the three unconditional autouse edges to tmp_path_factory in _isolate_config_home, _isolate_lead_dirs and _isolate_probe_cache. Request real directories lazily when the respective I/O helper is invoked. Inspect the remaining transitive fixture closure. A node with tmp_path or tmp_path_factory gets config home under getbasetemp(); all others get the absent path `Path(tempfile.gettempdir()) / f"peerhub-absent-{os.getpid()}-{n}"` for a worker-local monotonic n. Verify absence, advance n on collision, never mkdir that path. Disk-writing cases must declare the real fixture. The reported 9,654 − 4,414 = 5,240 is the upper bound before subtracting factory-only consumers. On a2641ecd collection gives 9,656 nodes, 4,414 tmp_path, 17 factory-only and 5,225 candidates. Publish the same partition after the pilot. Keep live/canary grant handling and genuine disk/ACL tests on capable runners. Compare node IDs, outcomes and allocation counts before extending.

**Rejected alternative.** Replacing tmp_path in DB or permission tests with mocks would discard the behavior under test.

**Acceptance.** Pilot pure nodes pass with getbasetemp forced to fail; no user data read, no new skips and same eligible node multiset after excluding new characterization pins. Publish new tmp fixture closure count and before/after median.

| Proposed test | Given | When | Then |
|---|---|---|---|
| `tests/communication/package/test_test_environment_isolation.py::test_closure_rule` | nodes with tmp_path, factory-only dependency, and neither after the split | exercise config setup | base_directory_calls=[1,1,0]; first two config homes under base, third path still absent at teardown |
| `tests/communication/package/test_test_environment_isolation.py::test_pure_case_without_temp` | tests/communication/diag/test_diag_plan_load.py::test_failed_cpu_reads_stay_unknown_when_no_core_count_is_available, getbasetemp raises | execute | rc=0, base_directory_calls=0 |
| `tests/communication/package/test_test_environment_isolation.py::test_user_config_poisoned` | real config sentinel would change default quota | execute pilot | sentinel_reads=0 |
| `tests/communication/package/test_test_environment_isolation.py::test_disk_fixture_stays_real` | two independent SQLite test stores | write first | second_store_records=0, shared_paths=0 |
| `tests/communication/package/test_test_environment_isolation.py::test_coverage_unchanged` | baseline and candidate collections minus new pins | compare | missing_ids=[], extra_skips=0 |

### B30 library freeze

**P2 · S · standard review.** Stop new feature work in the 26 gate-listed M2/M3 modules outside the four-root closure measured in [options](02-analysis.md#options-and-direction). B30 is the sole roadmap writer of `docs/STATUS.md` and owns the freeze scope entry; current consumers, tests and compatibility remain supported. The five reached M2 modules stay in the active path. Reopen a frozen module only for a named consumer and a failing acceptance case, a compatibility obligation or a security/correctness defect. No release slot for speculative capabilities or deletion. Verify the 19/12 module inventory against `tests/continuity/test_m2_m3_exit_gates.py::test_the_gate_module_lists_name_only_real_extension_modules_and_never_the_m1_modules` and the existing import-graph gate. The freeze is a planning decision, with no runtime TDD or public API change.

`tests/continuity/test_library_freeze_docs.py::test_status_matches_unreached_modules` computes the transitive import closure from the four roots in 02, subtracts it from M2_MODULES ∪ M3_MODULES and parses the marked frozen-module section of docs/STATUS.md. Given this baseline, the computed and documented sets are identical, cardinality=26 and duplicate names=[]; a missing or extra name fails.

### I00 public integration

**Lane** · P1 · S per slot · public contract review. **Owned files** · `peerhub/cli/app.py:46–58` (registration and main dispatch for show/review; monitor remains nested via register_monitor_parser), `peerhub/cli/ask_cmd.py` hooks, `docs/implementation/command_inventory.json`, `tests/golden/cli/help/`, `tests/communication/architecture/test_arch_extension_graph.py`, `tests/continuity/test_m2_m3_exit_gates.py`, changed canonical pins and `tests/communication/package/test_integration_manifest.py`.

**Integration order.** B19a show (`test_show_full`), B08 hint (`test_incomplete_hint_report_only`), B18 receipt (`test_golden_success`), B20a review (`test_two_files_two_lines`), B07 hold receipt (`test_compact_hold_has_action`), then B07 override (`test_override_missing_store`). Include B02’s compact fact and denial hint with the first ready ask hook after `test_tool_denied_recipe` passes. Exercise each through the public parser. Skip a slot whose gating test is pending, record it as unrun, and return when the fixture passes.

**Store dispatch.** In `cli/app.py::main` add show and the nested monitor orphan-override to `store_command`. Extend the missing-store check across default, explicit and env paths for orphan-override before either preview or apply. For show run `report_missing_store` even for explicit --db and PEERHUB_DB, then open the selected SQLite database read-only (mode=ro) so a disappearance between check and open cannot create it. Map disappearance on first open to 5. A changed generation during an established read gives 1 / scope_changed. I00 tests show and orphan-override through main.

**Seam** · Feature owners deliver module callable, parser flags/aliases, gate classification and normal-entry assertions. I00 maintains a reviewed per-slot manifest keyed by command path with allowed before/after help lines and flag sets, affected modules/import edges, inventory entries and pin IDs. Empty sets mean no expected delta. I00 connects each hook once after its owner’s tests are ready.

**Done per slot** · Capture parent help and inventory, integrate the public hook, regenerate, compare against the manifest, run normal CLI, both architecture/continuity gates and changed pins. Record candidate hash, pass/unrun status and actual diff; hand files to next owner after review. A broad help-golden refresh could mask removal of a public option.
**TDD** · `tests/communication/package/test_integration_manifest.py::test_help_golden_diff_contains_only_listed_flags`: given --full approved for show ask and an unlisted --debug added to show ask, compare parsed parent/candidate help by command path; unexpected=[("show ask","--debug")], missing=[], gate_rc=1. `tests/communication/package/test_integration_manifest.py::test_declared_help_delta_passes`: given only the approved show ask flag, compare both versions; unexpected=[], missing=[], gate_rc=0.

## Phase D packages

The included and owner-gated rows of the [Phase D intake](01-requirements.md#phase-d-intake--7-december-2026) are grouped into packages. The base is `93cc9113` (v0.31.0). Proposed test names describe future work.

- Each PeerHub package adds its own `changelog.d/<id>.md` fragment.
- CI-only packages merge on green exact-SHA CI.
- D1 and D10 (release tooling) each get one independent review from a family other than the writer's: ag.neon when G is admissible. When G is not admissible, the review waits for G-5H to refill. One contingent cc.deepthink start is budgeted after the C-7D reset at 22:00 KST on 8 December.
- Held packages (D9a, D10) start no work before M1 (09:00 KST, 8 December).

**Shared-file reservations.** One writer per file. A file shared across packages is passed on in the order given.

| File | Owner, in order |
|---|---|
| `tools/release_ci.py`, `docs/requirements.md` | D1, then D10 |
| `tools/live_gate.py`, `tests/tools/test_live_gate.py` (new) | D1 |
| `tests/communication/package/test_release_ci.py` | D1, then D10 |
| `peerhub/extensions/ask.py` (cc-rules preflight), `tests/communication/adapters/test_cc_rules.py` | D2 |
| `tests/conftest.py`, `tests/communication/package/test_cx_scratch.py`, `tests/communication/package/test_compact_ask.py` | D3 |
| `tests/communication/adapters/test_native_delivery_characterization.py`, `tests/communication/bridge/test_orphan_settlement_characterization.py` | D4 |
| `tests/communication/package/test_release_flow_characterization.py` | D4, then D10 |
| `tools/release_flow.py`, `tests/communication/package/test_release_flow.py` | D10 |
| `peerhub/extensions/diag_instructions.py`, `tests/communication/diag/test_diag_instructions.py`, `docs/adapters/evidence/instructions/` (new). `~/.gemini/GEMINI.md` is read only. | D9a |
| `docs/adapters/evidence/tool-probe/ag-plan.json`, `ag-writable.json` | D9b (merged in PR #721) |
| `docs/adapters/evidence/tool-probe/cc-read-only.json` (new), `cc-writable.json` | D13 (after C-7D reset, 8 Dec 22:00 KST) |
| `peerhub/extensions/adapters/ag.py`, `AGENTS.md`, `peerhub/config_data/model-defaults.toml`, `docs/model-profiles/`, `tests/communication/package/test_tool_routing.py` | D12 |
| workspace-env `workspace/.claude/hooks/` and `workspace/.claude/settings.json` | D7. See the envsync order below. |
| `peerhub/core/monitor_groups.py`, `peerhub/extensions/monitor_read_model.py`, `peerhub/extensions/monitor_system.py` (new), `peerhub/extensions/lead_sessions.py`, `peerhub/extensions/profile_stats.py` (aggregation helper), `peerhub/cli/monitor_system_view.py` (new), `peerhub/cli/monitor_leads_view.py`, `peerhub/cli/monitor_legend.py`, `peerhub/cli/monitor_compact.py`, `peerhub/cli/monitor_alert_view.py`, `peerhub/cli/monitor_sections.py`, `docs/monitor.md`, `tests/communication/diag/test_monitor_system.py` (new), `tests/communication/diag/test_monitor_frame_golden.py`, `tests/communication/fixtures/monitor/*.json` | D11. No other Phase D unit touches these. `core/load_limits.py` is read-only. |
| `changelog.d/<package>.md` | Each package owns its own fragment. |
| `docs/design/roadmap-2026-12/*.md` | lead (D8) |

### D0 tracker hygiene

**Lane** · lead · no peer start. Close the 22 close-candidates, each with a comment naming its evidence row. Parked items get a pointer to their register entry. #620, #629 and #676 close only when their packages deliver. **Acceptance** · every closed issue links its evidence.

### D1 release fixes

**Lane** · P1 · S · cx.effort writer · one independent review.

**Decision.** `find_candidate_run` takes `root: Path | None = None`, which defaults to `Path.cwd()`, and forwards it to `find_reusable_candidate`. `main()` passes the root it resolved the topology from. `tools/live_gate.py:49` compares against `ALIASES.get(peer)`. D1 adds both tests to R-release-live-observation and to the release provenance row in `docs/requirements.md`.

| Proposed test | Given | When | Then |
|---|---|---|---|
| `tests/communication/package/test_release_ci.py::test_find_candidate_run_uses_candidate_root` | The candidate root has the topology; the cwd is another directory | `find_candidate_run(root=candidate)` | The topology is checked against the candidate, and the run is returned |
| `tests/tools/test_live_gate.py::test_alias_peer_matches_subject_ref` | A canonical `subject_ref` row, and the peer given as its alias | Select rows | The row is selected |
| `tests/tools/test_live_gate.py::test_canonical_peer_still_matches` | The same row, and the canonical peer | Select rows | The row is selected |

### D2 cc rules lstat

**Lane** · P2 · XS · cx.effort · CI only. **Decision.** `ask.py:316` uses `lstat()`. **Test** · `tests/communication/adapters/test_cc_rules.py::test_dangling_symlink_counts_as_present`. It skips when the host cannot create a symlink and runs on Linux CI.

### D3 cx scratch qualification

**Lane** · P1 · S · cx.effort writer plus one writable-grant qualification ask · CI only.

**Decision.** With `PEERHUB_TEST_SCRATCH` set, `pytest_configure` points the basetemp at the scratch child before any `getbasetemp()`, and the batch temp directories in `test_compact_ask.py` use `tmp_path`. Adapter provisioning stays parked as B03b.

**Tests.** Add `tests/communication/package/test_cx_scratch.py::test_basetemp_is_under_scratch_child`. On the real cx grant, with the parent passed through `--add-dir`, the scratch set and `::test_fixture_uses_scratch_child` must return rc 0. A failed qualification evaluates the B03b trigger once and does not loop.

### D4 tape hardening

**Lane** · P2 · S · cx.effort · CI only (tests only). There is no code dependency. The release tape records `release_flow` argv, while D1 changes only `release_ci` selection, which has no caller in `release_flow.py`. D10 later re-pins the tape for its new ref deletion.

**Decision.** Fix #689 items 1–3: literal ordered argv per kind, the whole timeout tuple, and full release argv using `return_bytes` and `fail_at_ordinal`. Recheck item 4 against the B07 flip in #699.

**Tests.** Add `test_native_delivery_characterization.py::test_timeout_event_tuple` and `test_release_flow_characterization.py::test_release_tape_full_argv`. Neither may import `SPECS`.

### D5 plan-mode evaluation

**Lane** · P2 · read-only cx.effort ask, at most 2 KB. The lead records the decision under this heading (D8).

**Questions.**

- Which store writes an ask needs.
- Whether a scratch or store-free variant keeps the receipt, the replay and duplicate-start protection.
- The read-only mode of each peer.
- Whether plan mode admits the command without widening its allowlist.

**Acceptance.** Either a build estimate with `tests/communication/package/test_plan_mode_ask.py::test_store_free_ask_writes_no_store_rows`, or a close reason.

### D7 handoff hook (workspace-env)

**Lane** · P2 · S · cx.effort · CI only.

**Decision.** A SessionStart hook with matcher `clear` reads `_inbox/tmp/lanes/handoff.md`.

- When the file is at most 12 hours old and not yet consumed, the hook prints it, up to 2 KB, and records its hash as consumed. Claude Code's own cap is 10,000 characters.
- When the file is older or already consumed, the hook prints nothing.
- The hook's fallbacks in `context_budget.py:62-63` become 150000/180000, matching row 103.
- The owner still types `/clear` and one resume word.

**Envsync order.** The writer edits only the source copy, `workspace-env/workspace/.claude/`, on its own branch. The lead rebases that branch on the latest envsync commit before merge and runs no session-close between dispatch and merge. The next session start applies the merged copy.

**Tests** (in `workspace/.claude/hooks/`):

- `test_handoff_inject.py::test_clear_injects_fresh_handoff_once`
- `::test_stale_handoff_is_skipped`
- `::test_missing_handoff_prints_nothing`
- `::test_oversized_handoff_is_truncated_with_marker`
- `test_context_budget.py::test_fallbacks_match_150k_180k`

### D9a ag loaded paths (#605, from M1)

**Lane** · P2 · S · three ag.standard G probe starts on the probe layout, then a cx.effort writer · CI only.

**Analysis.** The methods and the proof rule are in the [scoring section](02-analysis.md#phase-d-scoring).

**Read-only observation.** Nothing outside the workspace is written.

- The probe layout (outer/repo/sub, with sentinel AGENTS.md and GEMINI.md) lives in workspace scratch.
- For the global `~/.gemini/GEMINI.md`, the lead picks one distinctive existing line by reading the file. The probe is asked to quote its instruction line that starts with that line's first words, and the evidence records only a match boolean.
- If the file is absent, or no line is distinctive, the global scope is recorded as unobservable. There is no write fallback.

**Evidence.** Record `docs/adapters/evidence/instructions/ag-1.5.25.json` with the method, the tokens seen, redacted paths (home becomes `~`, the workspace becomes `<ws>`), and `global_line_match` as true, false or unobservable. No global file text is stored.

**Decision for each outcome.** `candidate_scan` at `diag_instructions.py:200` is derived from `method == AG_METHOD`, so `AG_METHOD` stays the documented-discovery scan. An evidence-backed result uses a new constant, `AG_OBSERVED_METHOD`.

| Outcome | `diag_instructions.py` change |
|---|---|
| Loaded paths are seen in the log or stream | `AG_OBSERVED_METHOD` names the field. Confidence is `exact`, and the candidate scan is not shown. |
| Sentinel echo or global-line match only | `AG_OBSERVED_METHOD = "sentinel echo"`, confidence `unverified`, with the observed files and agy 1.5.25 |
| Unobservable | No change: `unverified` after a scan, `unknown` when no scan ran (`:538`). The lead files an upstream feature request for a headless loaded-path field. |

**Tests** (`tests/communication/diag/test_diag_instructions.py`):

- `::test_ag_method_follows_evidence_for_installed_version`. Given evidence for 1.5.25 with 1.5.25 installed, the method comes from the evidence. With 1.5.26 installed, the row falls back to `documented discovery`: `unverified` when the scan ran, `unknown` when it could not.
- `::test_evidence_stores_no_global_file_text`. For the global path, the evidence file holds only the match boolean and the redacted path.

### D9b ag tool cells (#686, closed out for G)

**Lane** · P2 · XS · two G starts, one per ag grant · merged in PR #721.

**Result (agy 1.5.25, `ag.standard`; 2026-12-06 baseline rows in `ag-writable.json` and `ag-plan.json` on peerhub 0.30.7; 2026-12-07 `scratch` and `gh_executable` reruns in PR #721 on peerhub 0.31.0, `tools/tool_probe_evidence.py`).**

- `ag-writable`: **7/7 qualified**. `scratch` passed via `python -m pytest test_probe_scratch.py` (nonce read back, host saw the same file; agy allow list denies `python -c` and plain script runs; no allow rule changed). `gh_executable` returned rc 0 with `GH_CONFIG_DIR` set to an empty workspace folder.
- `ag-plan` (read-only): **6/7**. `scratch` `child_failed` (`mkdtemp` raised `FileNotFoundError` errno 2, expected for a read-only grant); `gh` returned rc 0. Compare: cx-read-only and cx-writable scratch were denied; cc-writable scratch and `gh` were denied.
- The 3P cells remain open, waiting for `3P-7D` (resets 10 Dec 09:23 KST).

**Routing re-evaluation.** B27 (#698), B30 (#697), B03a (#700) and B06a (#701) already merged with X authors, so none is re-routed.

**What qualification unlocks.**

- **(a) Deferred B06a ag wording (D12, owner-gated).** Unlocks `peerhub/extensions/adapters/ag.py:43` (`AgSpec.brief_tools`), `AGENTS.md:33`, and the G-grant ag cards in `peerhub/config_data/model-defaults.toml`, which B06a gated on both ag observations; 3P card wording (`ag.sonnet` and unprobed 3P bindings) remains conditional until the #686 3P cells pass. **Gate decision (recommended):** the `ag-plan` scratch failure does **not** block that gate, because a read-only grant must not write and the cx read-only cell is also unqualified on scratch. The rendered ag plan brief must then state that scratch is unavailable.
- **(b) Qualified G writer seats.** `ag.standard` (`gemini-4-hydrogen-low`, writable) is qualified for Phase D packages inside `-w`. Per the installed-grant contract ([05-contracts.md:23](05-contracts.md#b01a-installed-binding-observations)), an observed complete sequence under one binding cannot qualify a different grant, provider or model, so `ag.effort` and other unprobed ag models remain unqualified for writing.

### D12 deferred B06a ag wording (#676 / #701 follow-up, owner-gated)

**Lane** · P2 · XS · `ag.standard` (`gemini-4-hydrogen-low`, G) writer, 2 starts · V runs `render_model_profiles --check` · CI only. Designed and held pending the owner decision on `ag-plan` scratch (`child_failed`, errno 2).

**Decision.** Apply the static ag replacements specified under [B06 tool-routing](#b06-tool-routing) for the qualified G bindings (`AgSpec.brief_tools` at `peerhub/extensions/adapters/ag.py:43`, `AGENTS.md:33`, and the G-grant ag cards in `peerhub/config_data/model-defaults.toml`), keeping 3P wording (`ag.sonnet` / 3P cells) conditional until `3P-7D` readmits and #686 3P probes pass. Pin `"scratch unavailable"` for the plan grant in the rendered ag plan brief. Regenerate `docs/model-profiles/`.

**Tests.** Update `tests/communication/package/test_tool_routing.py` to expect the qualified ag literal, G cards and conditional 3P wording (`test_ag_card_has_no_toolless_override`, `test_ag_brief_literal`, `test_ag_brief_reads_no_files`), add `tests/communication/package/test_tool_routing.py::test_ag_plan_brief_states_scratch_unavailable` pinning `"scratch unavailable"` in the rendered ag plan brief, and verify `python -m tools.render_model_profiles --check`.

### D13 cc tool cells (#676)

**Lane** · P2 · XS · two `cc.standard` probe starts (admitted after the C-7D reset at 8 Dec 22:00 KST; `cc` is on hold until then), then one `cx.effort` (X) or `ag.standard` (G) evidence edit and one cross-family review · CI only.

**Decision.** Close the remaining `cc` gaps under #676 (and update #676's closure condition to require D3, D12, D13 and #686 3P cells):

1. **cc read-only probe.** Route the seven [B01a controls](05-contracts.md#b01a-installed-binding-observations) through `cc` read-only (`peerhub ask --fresh --class other`), plus the read-only sentinel check (disposable `probe-fixture.txt` sentinel `A` unchanged and source digest unchanged). Record the result in reserved `docs/adapters/evidence/tool-probe/cc-read-only.json`.
2. **cc writable denials.** `cc-writable.json:82` (`scratch`, `Bash python -c`) and `:100` (`gh_executable`, `Bash gh --version`) recorded approval denials. Apply narrow permission rules per the [cc adapter recipe](../../adapters/cc.md#headless-cc-peers-readtest-allow-rules) (e.g., narrow prefix rules for the probe's `python -c` scratch check and `gh --version` in `.claude/settings.local.json`), rerun those two cells through `cc` writable, and update `docs/adapters/evidence/tool-probe/cc-writable.json`. If the narrow-rule remedy still fails, record an owner-accepted limitation in `cc-writable.json` and `docs/adapters/cc.md` instead of widening permissions.
3. **Evidence edit and review.** The probe asks run through `cc` (the binding under test); the evidence JSON edit is X-authored (`cx.effort`) and reviewed cross-family by G (`ag.standard`), or G-authored and reviewed by X.

**#676 peer × grant matrix.** Every peer × grant is accounted for below. Excluded API bindings (`ga`, `oa`, `ca`) have no mapped pool and their text transports have no local workspace tool execution contract ([02-analysis.md:297](02-analysis.md#documentation-drift)).

| Peer × grant | Status | Owning package / disposition |
|---|---|---|
| `cc` writable | Partial (`scratch`, `gh` denied at `cc-writable.json:82,100`) | **D13** (narrow-rule remedy + rerun, or owner-accepted limitation) |
| `cc` read-only | Missing (no probe artifact) | **D13** (`cc-read-only.json` + sentinel check) |
| `cx` writable | Partial (`scratch` errno 13; `tests/conftest.py:206` `getbasetemp()`) | **D3** (plus `B03b` parked) |
| `cx` read-only | Partial (`scratch` `CreateRestrictedToken` error 87; `05-contracts.md:25`) | **`B03b`** (parked) |
| `ag` writable (`ag.standard`) | Qualified 7/7 (`0.30.7` baseline + PR #721 `0.31.0` rerun) | **D9b** (closed out; unlocks **D12**) |
| `ag` plan (`ag.standard`) | 6/7 (`scratch` `child_failed` errno 2, expected read-only) | **D9b** (closed out; **D12** owner-gated on `"scratch unavailable"`) |
| `ag` 3P (`ag.sonnet`, `ag.opus` writable & plan) | Missing (`3P-7D` at 0%, reset 10 Dec 09:23 KST) | **Parked E4** (`appendix-conditional.md`) |
| `ga`, `oa`, `ca` | Excluded (no mapped pool; API text transports only) | Excluded (`02-analysis.md:297`) |

**Acceptance.** `cc-read-only.json` records all 7 B01a controls and sentinel `A` / source digest unchanged; `cc-writable.json` records passing `scratch` and `gh_executable` reruns under narrow rules (or a documented owner-accepted limitation), reviewed cross-family.

### D10 release follow-ups (#620 items 1 and 5, #629 item 3, from M1)

**Lane** · P1 · S · cx.effort writer after D1 and D4 · one independent review.

**Decision.**

- **Item 1.** After the receipt is bound, `release_flow` deletes `refs/heads/rel/ci-<sha>` only when the ref's SHA equals the recorded head. A failed delete warns and never blocks publish.
- **Item 5.** A test pins that `expected_before=None` accepts a dispatch run only for main-push callers.
- **#629 item 3.** Add the route tests in `test_release_provenance_routes.py` (14 at `93cc9113`) to R-release-candidate-report-provenance. Nit 3 is checked and needs no change: `verify_required_cases` is live (`tools/ci_platform.py:785`, `:835`, `:1095`).
- **Tape.** Re-pin the release tape for the new delete call.

| Proposed test | Then |
|---|---|
| `tests/communication/package/test_release_flow.py::test_ref_retired_after_bound_receipt` | One DELETE at the matching SHA; publish rc 0 even when the DELETE fails |
| `::test_ref_kept_when_sha_differs` | No DELETE |
| `tests/communication/package/test_release_ci.py::test_expected_before_none_is_main_push_only` | A dispatch run is accepted without a push record only on the main-push path |

#### #620 item 4 · resume dispatch marker (parked B14b)

**Status.** Parked under E6 / `B14b` (`appendix-conditional.md`); execution opens only when a duplicate candidate dispatch is recorded.

**Design.** Record a durable dispatch marker keyed by `(candidate_sha, workflow_id, dispatch_attempt_id)` with initial state `pending_dispatch` before invoking GitHub workflow dispatch, then settle it to `dispatched` (binding `run_id` when visible) after dispatch returns. Both crash windows reconcile on resume without creating a duplicate run or dropping the only dispatch:

- **Crash Window 1 (after marker write, before dispatch).** On resume, a `pending_dispatch` marker with no matching run in the GitHub run list (checked after the bounded visibility window for `created_at >= marker.created_at`) is reconciled as an unstarted attempt: retire the stale `pending_dispatch` marker, write a fresh `pending_dispatch` marker, and perform the single missing workflow dispatch.
- **Crash Window 2 (after dispatch, before marker settlement).** On resume, a `pending_dispatch` marker triggers a run-list query by `candidate_sha` (including `queued` and `in_progress` runs with `created_at >= marker.created_at`, polling within the bounded visibility window if not yet listed). Once the matching run is found, settle the marker to `dispatched` with its `run_id` and perform zero additional dispatches.

**Acceptance** (`tests/communication/package/test_release_ci.py`):

- `::test_resume_skips_dispatch_when_durable_marker_present`: given a settled `dispatched` marker for the candidate SHA with no run yet visible in the run list, resuming `release_flow` performs zero additional workflow dispatches.
- `::test_resume_reconciles_crash_before_dispatch`: given a `pending_dispatch` marker from a simulated crash before `workflow_dispatch` and an empty run list after the visibility window, resuming `release_flow` performs one workflow dispatch and settles the marker to `dispatched`.
- `::test_resume_reconciles_crash_after_dispatch_before_settlement`: given a `pending_dispatch` marker from a simulated crash after `workflow_dispatch` succeeded, resuming `release_flow` finds the matching run (waiting out the visibility window if needed), settles the marker to `dispatched` with its `run_id`, and performs zero additional workflow dispatches.

### D11 monitor dashboard (#720)

**Lane** · P2 · M · cx.effort writer, three cycles · CI only (not a release, safety or data-loss path). There is no registry row: #720 is a request, not a standing rule, so pinning tests carry it.

**Decision.** Use the [sources](02-analysis.md#720-data-sources) only:

- **`system` group.** Add it to `core/monitor_groups.py`. It carries version, RAM free/total, CPU and disk.
  - Live watch takes a non-blocking `psutil.cpu_percent(interval=None)` sample per refresh, and the first frame shows `?`.
  - One-shot and `--json` frames take the 0.25 s `CPU_SAMPLE_SECONDS` sample.
- **Lead token facts.** `lead_sessions` keeps cache read, cache write and output as separate fields instead of summing them into `ctx`. All three are the latest assistant turn's usage, the same record `ctx` reads; they are not session sums, because the reader sees only the last `LEAD_TAIL_BYTES` (256 KB, `lead_sessions.py:29`, read at `:313`). Session-start tokens are the usage of the first assistant turn. A bounded head read (first 64 KB, once per transcript, cached by session id) finds it; past the bound the cell shows `?`. `cli/monitor_leads_view.py` renders the cells.
- **TOKENS strip.** Per profile over the 24 h window, from `ask_measurements` through `_usable_rows_cached`: binding model, in, out, cache-read share bar, cache write, hit rate, uses and fresh-in. Hit is asks with cache read > 0 over window asks. The source of `u<n>` is a per-session count (`reuse_count + fresh_count`), so per profile `uses` is window asks ÷ fresh asks: the mean asks per session, rounded.
- **Section order.** `monitor_legend.py` and `monitor_compact.py` apply the [priority order](02-analysis.md#720-data-sources). The verdict line in `monitor_alert_view.py` gains the version at its right end.

**Decision on the default.** `system` joins `GROUP_DESCRIPTIONS` and `DEFAULT_GROUPS` (`core/monitor_groups.py:21`), so plain `peerhub monitor` and `--group all` (`cli/monitor.py:73`) both carry it; in JSON it is an additive key. The monitor schema stays at its 2.0 baseline, and the store schema is untouched. The rendered frame shows the SYSTEM band only when the height budget admits it after the verdict, ALERTS and POOLS. Otherwise the version stays on line 1 and the RAM state folds into the verdict.

Mockup, rich style (`●` and `·`; `--style plain` swaps in ASCII), at most 100 columns. The POOLS rows are unchanged from today, so PACE and EXH/RESET still render when they fit.

```text
 OK · 2 running · 1 lead · min quota 41% cx X-7D ok                    PeerHub 0.31.0 · 11:15+09
 SYSTEM RAM 6.6/32G free [####|.................] ok   CPU 33% [#####......|..] warn 80%
        DISK 260/1900G free [###...................]
 POOLS  (unchanged: bar, LEFT, STATE, PACE, MARGIN, EXH/RESET, FAMILY)
 RUNNING ● 4m cx.effort lead7 s-ab12 a-91f2 W
 RECENT ● ok 3m cx.effort lead7 s-ab12 R u3 62k/6% c91% "reply"
        usable 24h (failed/asks, in/ok): cx.effort 98% 1/52 1.9M
 LEADS  lead7 busy 3m ctx 61% [######....] opus-5.5 cache r/w 2.1M/90k out 41k start 38k
 TOKENS 24h  model        in     out   cache read        wr    hit    uses fresh-in
   cx.effort gpt-6.2-sol  35.0M  120k  [#########.] 91%  1.2M  47/52  u3   3.0M
```

**Tests** (`tests/communication/diag/test_monitor_system.py`, new):

| Test | Given | Then |
|---|---|---|
| `::test_system_band_bars_and_floor_tick` | 6.6 of 32 GB free, CPU 33%, disk at 86%, version 0.31.0 | Three bars; the RAM tick sits at 6 GB and the state is `ok` (no `!` above the floor); the version is on line 1 |
| `::test_live_cpu_sample_never_blocks` | Watch mode, no prior sample | CPU `?` and no blocking `cpu_percent` call |
| `::test_one_shot_and_json_take_the_short_sample` | A one-shot frame and `--json` | `cpu_busy_pct` comes from one 0.25 s sample |
| `::test_default_groups_include_system` | Plain `monitor --json`, no `--group` | `groups.system` is present |
| `::test_psutil_error_renders_unknown` | psutil raises `psutil.Error` | RAM and CPU show `?`; the rest of the frame is unchanged |
| `::test_tokens_strip_from_ask_measurements` | Fresh and resumed cc, cx and ag asks with cache fields, and a ga ask without them | Binding model, in/out, read share, write, hit `9/10`, ga `?`, `u<n>`, fresh-in from `mode == fresh` only |
| `::test_lead_cache_and_output_kept_apart` | A Claude transcript with cache read, cache write and output | LEADS shows the latest turn's values separately, and `ctx` is unchanged |
| `::test_lead_session_start_from_bounded_head` | A transcript over 256 KB whose first assistant turn is in the first 64 KB, and one whose first turn lies past it | `start` shows the first turn's usage; the second shows `?`; the head is read once per session |
| `::test_sections_cut_by_priority` | A 24-row terminal | The verdict, ALERTS, POOLS, SYSTEM and RUNNING stay; TOKENS drops first, then LEADS |
| `::test_json_all_includes_system` | `--group all --json` | `groups.system.data` has `version`, `ram_free_gb`, `ram_total_gb`, `cpu_busy_pct`, `disk_free_gb`, `disk_total_gb` |

`test_monitor_frame_golden.py` and the fixture JSONs are regenerated once. The golden churn is reviewed as an order-only diff, and any other byte change fails the review.

### #681 follow-up queue (owner gate)

The design-only ask (D6a) was dropped in r2. This text is the design:

- `ask --queue` stages a follow-up in the store and spends no quota.
- The next PeerHub call on that stream delivers the staged messages in order as one turn, after a clean terminal.
- A tainted or uncertain turn delivers nothing, and the receipt says so.
- Staged messages can be listed and cancelled.
- Delivery with no PeerHub process is out of scope.

**Proposed tests.**

- `tests/communication/package/test_followup_queue.py::test_staging_spends_no_quota`
- `::test_delivered_once_after_terminal`
- `::test_not_delivered_after_uncertain`

The build estimate is 2–6 lane-days. The owner decides whether to fund it or park it as B33.
