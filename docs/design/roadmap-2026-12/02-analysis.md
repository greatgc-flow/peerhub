# Architecture and code health at a2641ecd

## Current source and document gaps — 8 December 2026

Frozen main: [`5b80943f66844eff85669a9a6c61ae82ceccd303`](https://github.com/greatgc-flow/peerhub/commit/5b80943f66844eff85669a9a6c61ae82ceccd303). Latest published release inspected: [v0.34.0](https://github.com/greatgc-flow/peerhub/releases/tag/v0.34.0), published `2026-12-07T22:55:29Z` (8 December 07:55:29 KST), target `d20befcf5c1f4718b3aa73c2975365fcfdb9716a`. Main contains later commits; the same source version string does not make those commits part of the release. No installed user host was inspected.

The [current requirements](01-requirements.md#current-residual-intake--8-december-2026) cover 13 open issues / 18 comments, four PRs and the two deferred registers. The source has 331 durable-registry rows (40 more than the 291-row historical baseline). `git diff --shortstat a2641ecd 5b80943f` reports 323 changed files, 24,756 insertions and 3,964 deletions. Consequently, the old **516 requirements / 497 implemented** counts below are historical, not recalculated current readiness. A requirement pin's presence proves a test exists; its scope and actual execution still need checking.

### Evidence levels

| Level | What it establishes | What it does not establish |
|---|---|---|
| Source + deterministic fixture | The inspected code and named behavior at the frozen SHA | Current installed provider behavior or a native Windows observation |
| Helper/API test | Library storage, parser or serialization semantics within that harness | A reachable CLI, supervised launch or real bridge transaction |
| Candidate PR + CI | Candidate-only behavior and that exact check run | Main/release availability, absence of later review defects, merge authorization |
| Captured binding/grant evidence | The recorded operation for that CLI/model/grant/version | Another binding/mode/version, normal grants different from the dedicated probe |
| Design RT ID | A planned acceptance case and oracle | An implemented or executed test |

### Main, documentation and required change

| Area | Main or candidate evidence | Document/status mismatch | Required delta / acceptance |
|---|---|---|---|
| Current handoff | `_version.py`, release tag and post-tag commits | NOW still advertised v0.33.0 and E5/E6/E7 starters | Update NOW/current roadmap while retaining historical snapshots; distinguish released/main/candidate |
| cc check grant | Main `adapters/cc.py::CcSpec.argv` only selects `acceptEdits`; #786 `ee2778c` adds all `_BASH_COMMANDS` unconditionally | Candidate claims to close writable-check issue, but gives readonly pytest/Pyright too | Mode-specific grants; resolve absent Q1/Q3/Q4 text without assuming permission; RT01–RT02 |
| ag lexical paths | `adapters/ag.py` builds anchored regex rules, not resolved-path enforcement | `permissions.md` said relative paths prevent outside reads | Correct prose now; runtime boundary for link/TOCTOU cases, RT03–RT04 |
| Git “display” | `_GIT_COMMANDS` includes bare status/diff/log/show/ls-files | Read-only label omits index/config/helper effects | Controlled execution/config or unavailable class; observe bytes/process effects, RT05 |
| Tokenizer/catalog | `AgSpec._turn_options` runs before launch; `diag_permissions.py` is a settings heuristic | A new tokenizer in config loading alone could be mistaken for execution enforcement | Fixed per-command broker/qualified hook or deny unsupported class; shared catalog with no permission expansion, RT06–RT10 |
| E1 run supervision | `run_worker.py::RunStore` is a qualification store; `qualify_run_worker.py` uses fake provider; #783 has stage 2a | Phase E outcome reads like a complete background service | Launcher still missing; bridge authority, native lifecycle proof, durable projections and inbox, RT11–RT15 |
| E2 queue | `followup_queue.py` dedicated DB, v1; tests use a `Stream` stub for the race | `claim_prefix` calls a callback inside its own transaction; actual `ask` claims through a different DB connection | Production extension rows and claim CAS in one bridge transaction; no Core schema overwrite, RT17/RT21/RT23 |
| Queue product surface | Helper has stage/list/cancel/hold; no revise, timestamps, binding fingerprint or public command | Issue #681 explicitly asks to revise and report delivery/session facts | Complete immutable intent + revision CAS, bounded FIFO, real delivery/health/receipt, RT16–RT23 |
| Result lookup | Main has no `result`; #782 `_prompt_for` guesses `runs` in the bridge DB | E1 candidate stores a separate run index | Supported scoped reader interface, verified relation and partial/unknown behavior, RT24–RT25 |
| Monitor | `monitor_compact.py` trim ladder removes pools before actors; `monitor_read_model.py` republishes lifecycle ACTIVE | A retained 18-day mapping looks live; “TUI deferred” conflicts with funded design 08 | Derived liveness, bounded/scrollable document, stable identity and exact diag budget; design 08 tests 1–50 + RT26–RT28 |
| Research/Windows | #780 glob pins; `update.py` installation-scoped blockers; E9 scratch is present | Newer child-tempfile WinError 5 may be hidden by older E9 success | Separate operation facts and child-process reproducer; no retry/ACL escalation, RT29–RT32 |
| Tool parity | G and old cc cells exist; accepted #722 cx/API limits | E4 claimed four 3P cells would finish #676; newer grant regressions exist | Current binding/mode/operation matrix and all child dispositions; RT33–RT34 |
| Refusal sample | `ag.py::quota_refusal_before_work`, direct-error/no-tool tests | Original four issue bullets look equally open | Only missing versioned `error_message` evidence remains; preserve conservative parser, RT35–RT36 |
| Quality/scheduling | Old PONG/hard/stage-2 pilot and local runner foundations exist | E13's short pair proposal omits full effort grid/refusal cohort; local timing unmeasured | Existing discriminating benchmark method + matched local experiment; RT37–RT42 |
| Lane dispatch | No `peerhub/cli/lane_cmd.py` or `lane` registration | E11 is design-only despite shipped E8–E10 prerequisites | Retry-safe worktree/brief/result/PR observation, RT43–RT44 |
| Operational activation | Host pact (#769) and G3 signing (#771) code exists; external workspace-env R2 hook/host state was not inspected | Code presence could be mistaken for accepted shared path/trust-root rollout | Existing-code qualification gates, not a second implementation, RT45–RT46 |
| Activity export | Only draft #506; latest review comment gives five defects and scope cut | Long green CI history obscures later review's 70/100 and owner hold | ACT-1–ACT-5 + receiver-required scope; RT47–RT51; do not merge/score-average away defects |

Paths above are relative to the repository at the frozen main unless a candidate SHA is named. The [source tree](https://github.com/greatgc-flow/peerhub/tree/5b80943f66844eff85669a9a6c61ae82ceccd303), [#786 diff](https://github.com/greatgc-flow/peerhub/pull/786/files), [#506 latest disposition](https://github.com/greatgc-flow/peerhub/pull/506#issuecomment-7250054356) and [current PR inventory](01-requirements.md#open-pr-disposition-at-the-audit-snapshot) provide the primary evidence.

### Closed or shipped work that must not be built twice

| Package | Evidence/disposition at current source | Remaining boundary |
|---|---|---|
| E5 | #747/#765; #629 closed; `release_flow verify-local` exists | Diagnostic route never authorizes hosted publication |
| E6 | #620 closed with [verification](https://github.com/greatgc-flow/peerhub/issues/620#issuecomment-7497215086) | Duplicate dispatch reconciliation remains conditional B14b |
| E7 | #571 closed with [verification](https://github.com/greatgc-flow/peerhub/issues/571#issuecomment-7497214083) | Historical sample includes one 1,023 s outlier; do not promise every full run ≤15 minutes |
| E8 | #750 and #754 pre-PR gates on main | Run the applicable route; no new equivalent command |
| E9 | #763 per-ask scratch on main | Later #759 child-tempfile operation still needs exact host evidence |
| E10 | #769 host pact on main | Activation/paired-workspace proof is operational, not inferred from repository code |
| E15 | #766/#774 logical-text and tracked LF fixes on main | Preserve raw-byte exceptions and current generators |
| E16 | #770 bounded terminal receipts / attempt-phase usage on main | Do not invent provider-internal meters or widen phase semantics |
| E17 | #771 capture-origin signing on main | Named consumer and trusted capture key rollout not observed |
| #722 / #723 | Closed; [accepted limitations](https://github.com/greatgc-flow/peerhub/issues/722#issuecomment-7472486581) and #725 wording | Historical probe scope is not current readonly execution permission |
| #515 / #516 | Writable workspace diff stage 1 and denied-command display shipped | Provider command/test trace and optional diagnostic probe keep their own triggers |

### Validation and limits

Audit runtime: disposable Linux environment, CPython **3.14.10**, pytest **9.2.0**, dependencies declared by `.[dev]`. No real provider calls, provider credentials, user store, Windows host, external benchmark data or Engram consumer were used. This environment is suitable for deterministic source inspection; Windows is the product's qualified platform.

Executed command (with `PEERHUB_LIVE=0 PEERHUB_SOAK=0`):

```text
python -m pytest -q -p no:cacheprovider tests/communication/package/test_followup_queue.py tests/communication/package/test_run_worker.py tests/communication/adapters/test_tool_grants.py tests/communication/adapters/test_cc_rules.py tests/communication/adapters/test_ag_stdin_stream.py tests/communication/diag/test_monitor_pool_order.py
```

Result: **232 passed, 1 skipped, 43.08 s**. The skipped case is `test_denied_breakaway_lead_teardown_then_worker_restart_windows` (native Windows Job Objects). This is a focused baseline, not a full suite or proof of the new RT integrations. In particular, the passing queue race uses a stub; RT17 intentionally requires the real bridge.

The repository pre-PR route also completed with exit 0 on the documentation candidate: `python -m tools.ci_local pre-pr --base origin/main --test tests/communication/package/test_co_change.py`. Its tests reported **58 passed, 1 intentionally skipped ratchet-maintenance case** (`PEERHUB_RATCHET_FREEZE` is not enabled). Recovery registry, extension registration, architecture, changelog, provider ratchet, generated CLI/help/inventory/reference/profile parity, integration manifest and co-change checks passed. Generators left no changed outputs. `tools.check_doc_links` reports **0 broken relative links**, including correction of design 08's pre-existing AI-diag anchor; `git diff --check` passed. These checks do not run the optional full product suite or native provider qualification.

Planned acceptance RT01–RT52, design-08 new cases, native Windows console/sandbox/scheduler, real grant cells, live model comparisons, matched target-host scheduling and WP6 receiver integration are **NOT RUN** in this documentation delivery. Their explicit start/stop/evidence conditions make the design actionable without pretending those capabilities are complete.

### Residual design scoring

Score **design readiness**, separately from implementation, release readiness, model benchmark scores and old product scores. Use one fixed rubric across rounds. A hard blocker overrides the numeric threshold: missing issue coverage, an unsafe/unenforceable permission promise, cross-scope disclosure, ambiguous replay, unqualified “implemented” claims, or an unidentified irreversible migration prevents acceptance even at 90+. No score is awarded merely for length or invented tests.

| Criterion | Weight | Observable basis | Baseline independent score |
|---|---:|---|---:|
| Requirement completeness | 20 | All open bodies/comments + candidate findings + active/conditional obligations, with scope and exception retained | 13 |
| Source/document traceability | 15 | Frozen main/candidate/release distinction, concrete source/test mapping and current entry points | 8 |
| Contract implementability | 20 | Identity/state/data/interface/migration decisions; enforceable grants; failure/recovery semantics | 15 |
| TDD specificity | 20 | Red-first stimuli and observable oracles, real transaction/process seams, platform/negative/property cases | 14 |
| Sequence and ownership | 10 | Dependency DAG, one file owner, existing candidate reuse and explicit activation gates | 8 |
| Safety and compatibility | 10 | Scope, mode, replay, deny precedence, rollback and old-store compatibility | 6 |
| Verification and honesty | 5 | Observed evidence/limits, meaningful checks, independent review and coherent links | 3 |
| **Total** | **100** | **Pass requires ≥90 and zero unresolved hard blockers** | **67** |

**Round 0 — existing main, independent documentation/PR reviewer: OBJECT, 67/100.** Deductions: missing #755/#787–#789 and #506 gates; stale E/NOW/conditional state; library-versus-CLI and cross-DB atomicity ambiguity; #681 revise omission; incomplete E13 scope; missing failure oracles. SAFETY blockers: #786 readonly Python, #506's five defects omitted from landing gate, and transferring old dedicated probe grants to normal readonly capability claims.

**Round 1 — consolidated candidate:** three independent read-only reviewers scored requirement coverage **92**, source/contracts **92**, and documentation/PR integration **89**. Conservative score: **89/100, OBJECT**. The source reviewer retained a hard migration-safety blocker despite the arithmetic score exceeding 90. No averaging was used to waive it.

| Finding | Correction in the next candidate | Confirmation oracle |
|---|---|---|
| Legacy v1 import can lack historical authorization/identity facts | Exact revision-zero/digest mapping, historical unknowns, source/ID conflict rejection and mandatory hold until scoped reconciliation | Authentic v1 pending/claimed/terminal fixture, duplicate/conflicting import, zero starts and Core-version preservation (RT23) |
| Immutable predecessor conflicts with direct-ask and multi-batch continuation | Separate original enqueue anchor from a CAS-fenced dispatch frontier; advance only through verified clean compatible descendants | Direct winner, 32+1 split, late enqueue, stale/foreign/uncertain frontier and original retry (RT16–RT21) |
| Navigation read oracle conflicts with page loading | Zero store reads within cache, one scoped read at boundary with repeated-key coalescing | Design 08 plus RT28 row-100→101 case |
| Current-state wording and fired cc telemetry trigger | Baseline permission claim identified as corrected prose; retained cc writer telemetry evidence investigation replaces stale activation trigger | Current intake/conditional register and RT52 |
| Combined measurement node overstates lane prerequisites | Only required grant qualification gates operational lane dispatch | W7 experiments do not gate W8/offline work |
| Evidence and external-state precision | Pre-PR results recorded; external workspace-env R2 is explicitly unverified; final review record will identify the confirmed candidate | Exact candidate review and final tree/remote verification |

**Round 2 — corrected candidate: AGREE, conservative final score 99/100.** All three independent reviewers confirmed their bounded corrections, with no unresolved SAFETY finding. Requirement review scored **100**, source/contract review **99**, and documentation/PR review **99**. The delivery uses the minimum, not an average. The source review's one-point reservation was final record/remote close-out, now recorded here; its original score is retained. Original implementation/live/native/consumer gates remain open.

| Criterion | Weight | Final documentation/PR reviewer score |
|---|---:|---:|
| Requirement completeness | 20 | 20 |
| Source/document traceability | 15 | 15 |
| Contract implementability | 20 | 20 |
| TDD specificity | 20 | 19 |
| Sequence and ownership | 10 | 10 |
| Safety and compatibility | 10 | 10 |
| Verification and honesty | 5 | 5 |
| **Total** | **100** | **99** |

**One nonblocking deduction is retained:** when implementing RT23, spell out interruption during import → reopen and verify that restart or an ambient catalog change cannot promote a legacy authorization-unknown hold. The current migration contract already requires atomic conflict handling, explicit reconciliation and no default-derived historical permission; this is additional implementation-test precision, not permission to weaken that contract. No further design review round is required unless the confirmed contracts change.

**Reviewed and delivered identity.** The correction was independently reviewed at local commit `d72446ded579409795ceda8ed50ac56d523fc2d7`, tree `b07c99c3f1638463dd6a1e6e00c428d492f39afb`. The published [reviewed-content commit](https://github.com/greatgc-flow/peerhub/commit/86bcee5451ab34555777f52c9f6c7d3e98deb76a) was fetched and has exactly that tree. All 15 uploaded file blobs matched local Git object hashes. Post-review close-out changes this analysis record and restores the ordered heading in NOW.md at `bba5489c`. The confirmed requirements, implementation contracts and test pins retain their reviewed bytes. Main and the 13 issue states were re-read and unchanged at close-out. The [delivery branch](https://github.com/greatgc-flow/peerhub/tree/docs/residual-pre-tdd-20261208) contains the complete package; no source code, product pins, main ref, issue state, live provider or user host was changed.

### Historical analysis starts below

The following a2641ecd baseline and Phase D scoring are retained as dated evidence. They do not describe today's source counts, current implementation state or this delivery's score.

PeerHub stores the conversation and evidence locally, delegates execution to a selected peer and lets the caller decide what to do with the result. One immutable prompt can have several delivery attempts and several observations. A new process, a new session, an accepted reply and a read-through offset each answer a different question. `peerhub/core/store.py:492`, `peerhub/extensions/bridge_ledger.py:641`, `peerhub/extensions/bridge_sessions.py:216`, `peerhub/extensions/ask_budgets.py:14`.

The compact-output and change-cost tables use 269ef612, the issue-to-merge join uses 42e14649, and the source inventory and test collection use a2641ecd.

## Options and direction

Choose **incremental lead-path fixes plus a feature freeze on unused library surfaces**. The immediate user costs come from waiting, extracting results and recovering failed replies. Those can change without a new store or dispatch engine. The comparison estimates migration work and the first release’s effect on collaboration.

**Subtract scope.** At 269ef612 the exit gate lists 19 M2 modules (5,951 source lines) and 12 M3 modules (3,636). A transitive walk from the production `ask`, `batch`, `diag` and `monitor_read_model` modules reaches five of the 19 (accounts, batch, billing, billing_secret, chain_storage) and zero M3 modules. The remaining 26 account for 7,808 lines. Measured by parsing M2_MODULES/M3_MODULES, summing splitlines and traversing the actual extension-graph test’s edges, including deferred imports. The four CLI help commands also loaded none of the 31 modules in fresh interpreters; lazy help alone would undercount operational use. This measures maintained surface and static reachability, not runtime latency or absence of third-party callers. `tests/continuity/test_m2_m3_exit_gates.py:25,29`, `tests/communication/architecture/test_arch_extension_graph.py:91`.

Freeze new features in those 26 modules. Keep public imports, security/correctness fixes, compatibility pins, stored formats and release checks. One docs/triage change (S), zero migration. Direct predicted effect on lead calls/tokens and quota is 0; the benefit is removing 26 modules from discretionary development. Deletion would require an external-consumer inventory and deprecation period. B30 owns this decision.

**A host-background ask already wakes its launcher.** A wait could save calls for a different observer with a launch identifier and no completion notification. None was observed. The only cross-session read used a file path. Close #588 item 1 as not planned. Fund the batch recipe, human terminal markers and scoped post-completion retrieval. The existing lead-side hook denies a fourth look at the same output within a prompt (.lane/open-issues.md:108–115). The 26-transcript rerun attributed 18 of 2,741 candidate reads (0.7%). That coverage cannot confirm or refute the five sessions’ estimate of 15–52% of all tool calls spent polling.

The default success already costs 58 B. The recorded receipt fixture grows from 222 to 256 B to add the evidence locator, with next_action omitted on ordinary success. The 10,322 B hand-back could save 8,322 B before evidence fetches under the 2,000 B template. These are fixture differences or arithmetic bounds, not field averages.

| Direction | Effort in lane-days | Collaboration outcome and migration | Estimated critical-path queue |
|---|---:|---|---|
| Incremental fixes, characterization and library freeze | 17.25–31 | Retain CLI and store identities. Bound receipts, recover uncertain work and qualify each seat. | Up to 1 day at public integration. |
| Same fixes without characterization | 16.25–29 | Lose before-change evidence for argv, replay, fenced settlement and release effects. | Same integration queue. |
| Extract release CI eligibility checks and ask rendering first | Add 2–3 | Moves existing release verification and rendering bodies before their fixtures change. The proposed summary parser has no existing runner to extract. | Saves at most the integration handoff on the longest path. |
| B03 scratch variants | Fixture only 0.5 (included), adapter provisioning 1–2 instead | Plain mkdir and child reopen passed under an inherited workspace-scoped parent. Qualify an already-granted external parent with a real tmp_path node first. | Fixture follows B27. Adapter provisioning would also require launch and resume changes. |
| Extract all four production seams | Add 8–15 | Requires replay across four ownership boundaries. Zero of 13 sampled branch pairs conflicted. | CLI registration still serializes. |
| Freeze or delete unused library surfaces | 0.5 for freeze, 8–18 for deletion | Freeze is included above. Deletion requires a consumer inventory, deprecation and compatibility migration. | Independent. |
| Introduce a supervisor | 25–45 | Shadow the three readers and migrate handle ownership. Seven of 103 reservations are candidates for investigation. Reopen on the B07c hold-incidence or teardown trigger. | Cutover delay unknown. |
| Push notifications | 12–22 | Requires a client with durable reconnect and deduplication. Reopen for a named observer who cannot receive the batch launcher’s completion wake. | Client integration unknown. |
| Rewrite | 90–160 | Requires a store importer, legacy CLI, effect-free shadow and rollback across 516 contracts. | Reopen only if reproduced failures meet the restructure review rule and incremental fixes cannot satisfy the affected contracts. Cutover delay unknown. |

Historical Git conflicts measure a different cost from waiting for a shared file. A ready release parser can queue behind B13 and B14 for 1.5–3 days. B16 only reads history. The release chain still finishes before the safety chain under the [schedule assumptions](04-plan.md#critical-path). Buying two extractions for 2–3 days consequently saves at most one elapsed day. Revisit when the same handoff adds two critical-path days on two cuts.

### Package funding decisions

| Package | Immediate lane-days | Mandate |
|---|---:|---|
| B00/B31 | 1–2 | Compare verified delivery cost with strict meter attribution. |
| B01a (includes B04) | 1–2 | Give all peers the same qualification standard, including both ag grants. |
| B02 | 0.5–1 | Recover a writable cc lane after a permission denial (#671). |
| B06a | 0.5–1 | Give each qualified seat accurate packaged instructions. |
| B27 | 1–2 | Run pure unit tests on restricted seats. |
| B03a | 0.5 | Qualify writable cx scratch for real filesystem tests. |
| B07 | 4–6 | Prevent a second provider start and give the operator a fenced exit. |
| B08 | 0.5–1 | Recover a lost reply without unplanned re-execution. |
| B09 | 1–2 | Keep usable peers available on stale or incomplete quota evidence. |
| B13 | 1–2 | Verify every suite before release eligibility. |
| B14 | 0.5–1 | Bind the release ref and protect publish ancestry. |
| B16 | 0.5 | Verify the existing sharded PR/main timing budget from history when accessible. |
| B19a | 0.5–1 | One wake per batch and scoped access to retained evidence. |
| B18 | 1–2 | Keep the decision and recovery action in a bounded receipt. |
| B20 | 1.25–2.5 | Read one line per review and classify captured tool summaries consistently. |
| Characterization (B23/24/25/29) | 1–2 | Replay four existing boundary captures before changing effects. |
| B30 | 0.5 | Freeze discretionary work on 26 modules outside the collaboration path. |
| I00 | 1–2 | Expose reviewed features through normal CLI entry points. |
| **Total** | **17.25–31** | Independent lanes may overlap. |

## North-star baseline

Measure returned UTF-8 bytes per dispatch and per verified-complete reply. Join exact task streams to first-parent merges and report coverage for strict peer meter deltas. Latest explicit acceptance and comparable fresh/resumed delivery costs are observe-only. No measurement dispatches.

**Compact-mode control (269ef612, offline; ask_cmd.py and diag_cmd.py identical at 42e14649).** In-process `peerhub.cli.app.main`, same synthetic terminal cx ask for each mode, captured UTF-8 including LF, rc 0 and empty stderr. Fixed clock; request r, stream s, prompt/response rec-000000000001 and rec-000000000002, position 2, verified text OK; replace the provider result at ask.ask and intercept the file writer. Diag uses the three-pool fixture with no eligible profile. See `tests/communication/package/test_compact_ask.py:24`, `tests/communication/diag/test_diag_plan_339.py:373`.

| Returned bytes | Default ask | --quiet | --receipt-only | --response-out | --json | diag --plan --brief | diag --plan --pick |
|---|---:|---:|---:|---:|---:|---:|---:|
| Measured stdout | 58 | 108 | 222 | 115 (+2 file payload) | 501 | 49 | 68 |

On 42e14649 the guide text encodes to 1,241 B before the final LF (1,242 B framed); Windows subprocess stdout was 1,252 B text and 1,271 B with --json. The B18 delta is a worst-case bound and recovery action for the existing single-ask receipt.

### B00 executed baseline

The reference snapshot predates the B18/B19 changes; it suffices to start B18/B19. This read-only reference ran against the selected shared store under one snapshot at 269ef612. The numeric cutoffs identify the measured cohort; retain a read-only snapshot for longitudinal comparison because delivery state can subsequently settle. The lead’s explicit latest mark is authoritative (`peerhub outcome ASK_ID accepted`); successful delivery alone cannot count as acceptance. `peerhub/cli/ask_cmd.py:94`, `peerhub/extensions/profile_stats.py:56`, `peerhub/extensions/profile_stats.py:125`.

| Observed | Result |
|---|---|
| Latest outcome mark per ask | 8,305 asks; 0 accepted, 5 rejected, 7 retried, 8,293 unmarked. Mark coverage 12/8,305. Per-acceptance ratios return null, reason=no_accepted_marks. |
| Durable delivery evidence | 8,277 attempts: 13 explicit incomplete, 82 explicit complete, 8,182 unspecified. 13/8,277 is an explicit-incomplete lower bound; neither missing flags nor retry marks establish reply loss. |
| Meter coverage (all response rows through rowid 16613) | Grouping records.metadata_json by usage_scope gave 11 delivery-scoped rows (249 input + 114 output tokens), 7,565 session-cumulative and 398 unspecified. bridge_ask_pool_deltas had zero rows. The marks themselves supply no pool debit, merge time, eligible capacity or lead log. The separate cross-source joins below supply coverage. |

**Fallback measured on the same pinned delivery cohort.** From up to 35 recent registered Claude workspace-project transcripts ≥1 MiB (26 available; filename manifest SHA-256 prefix 9317848a1b50512c), deduplicate Bash/PowerShell tool-use IDs containing one PeerHub ask. Of 908 commands, 29 replies contained exactly one ASK-RESULT prompt ID joined to exactly one started delivery within d.seq≤8277 / evidence.seq≤73120. Sum of their returned tool strings in UTF-8: 48,441 B; 26 had linked complete response proof. Thus **29/29 = 1.000 calls and 48,441/29 = 1,670.38 B per dispatched ask**; **29/26 = 1.115 calls and 48,441/26 = 1,863.12 B per verified-complete reply**. Both numerators include the three without proof. Verified-complete reply is the permanent delivery-cost denominator; per-acceptance additionally requires an explicit mark. These are matched ask-command costs only; unjoined wrappers, waits and downstream fetches are outside this sample. Report lifecycle costs only when existing transcripts identify all attributable calls.

**Offline joins at 42e14649.** B00 reads first-prompt UTC per exact `task:<digits>` stream (ASK_RECORD, records.rowid≤16613). Match the number against complete `(#N)` tokens in `git log 42e14649 --first-parent --format="%ct %s"` and use its unique integration time; exclude predated, ambiguous and missing matches, reporting each separately. Six of seven streams matched, one lacked a commit. For task:552 the integration subject included (#552) and the elapsed time was 2,377.99 s. A stream without that literal gets no inferred merge date. Verified-complete remains the denominator for delivery efficiency even if marking improves. Voluntary, explicit lane-close decisions independently populate acceptance. Neither requires an extra model turn.

**Token baseline by peer and task class.** One read-only transaction on the same store and sequence cutoffs, including both record rowids ≤16,613. Join each prompt to its delivery and exact materialized response using `linked_reply_proof_sql`, then take the latest session telemetry at or before evidence 73,120. Apply the shipped `ask_delivery_tokens` convention. Coverage counts deliveries with both counters over all linked complete deliveries. Use the arithmetic median and nearest-rank p90 separately for each counter. The stored class is absent for the unclassified rows.

| Peer | Class | Metered / verified | Input median | Input p90 | Output median | Output p90 |
|---|---|---:|---:|---:|---:|---:|
| ag | implement | 2/2 | 2,443,485 | 4,400,771 | 12,152.5 | 18,907 |
| ag | review | 4/4 | 14,653.5 | 15,185 | 3,119.5 | 4,343 |
| ag | unclassified | 2/2 | 24,789.5 | 24,841 | 987 | 1,038 |
| cc | implement | 3/4 | 821,336 | 1,025,388 | 6,459 | 10,596 |
| cc | review | 21/22 | 273,791 | 1,254,938 | 4,672 | 15,051 |
| cc | unclassified | 1/1 | 55,666 | 55,666 | 1,258 | 1,258 |
| cx | implement | 29/30 | 1,340,314 | 2,435,051 | 7,944 | 13,650 |
| cx | lookup | 1/1 | 14,084 | 14,084 | 8 | 8 |
| cx | plan | 9/11 | 5,937,447 | 11,574,228 | 23,301 | 37,035 |
| cx | review | 2/2 | 507,672.5 | 600,492 | 4,076 | 5,233 |
| cx | unclassified | 2/2 | 61,732.5 | 73,655 | 493 | 494 |

The class medians use the shipped reader. Strict cumulative deltas require measured adjacent counters in the same session and store epoch. Compare snapshots with fixed cutoffs and publish the missing-meter count.

## Component map

| Boundary | Inputs → responsibilities → outputs |
|---|---|
| CLI and configuration | `peerhub/cli/app.py:34` registers commands, `peerhub/cli/app.py:109` selects the store, and `peerhub/cli/ask_cmd.py:507` validates and renders ask results. The generated inventory lists 36 leaf commands, covering Core operations, account/profile/session, ask/batch, diagnostics, monitor and maintenance. `docs/implementation/command_inventory.json:1`. |
| Core and workspace | SQLite schema 4 is the authority for peers, streams, records and offsets. Connections, migration and restore generations sit below extension services. Append checks identity/content and assigns position under the write transaction. Offset advancement checks revision and stream head. `peerhub/core/schema_version.py:8`, `peerhub/core/store.py:124`, `peerhub/core/store.py:492`, `peerhub/core/store.py:609`, `peerhub/core/workspace.py:71`. |
| Ask and Bridge | Ask resolves grant, binding, request identity and retained session before driving a delivery cycle. Claim generation fences effects. The ledger persists invocation intent, certainty and disposition, then materializes the response and acknowledges it. Session selection and bounded catch-up read durable history. `peerhub/extensions/ask.py:607`, `peerhub/extensions/bridge.py:13`, `peerhub/extensions/bridge_claims.py:201`, `peerhub/extensions/bridge_delivery.py:280`, `peerhub/extensions/bridge_ledger.py:804`, `peerhub/extensions/bridge_sessions.py:482`. |
| Providers | The runtime port emits events. Native cc, cx and ag specialize launch, sessions and terminal decoding through the registry, bounded process I/O and incremental parser. ca runs a supervised Anthropic CLI process. oa and ga share HTTP transport with separate payload and response decoders. `peerhub/extensions/runtime_contract.py:53`, `peerhub/extensions/adapters/registry.py:14`, `peerhub/extensions/adapters/cli_runtime.py:343`, `peerhub/extensions/adapters/event_parser.py:381`, `peerhub/extensions/adapters/api.py:423`, `peerhub/extensions/adapters/api.py:566`, `peerhub/extensions/adapters/api.py:642`, `peerhub/extensions/adapters/api.py:692`. |
| Safety, accounts and batches | Account roots and fingerprints bind execution context. Policy and quota preflight can block before dispatch. A batch freezes per-task bindings and schedules distinct worker asks. A Windows read-only chain additionally confines evidence files and persists the gate before each successor. `peerhub/extensions/accounts.py:1`, `peerhub/extensions/dispatch_policy.py:21`, `peerhub/extensions/quota_refusal.py:116`, `peerhub/extensions/batch.py:527`, `peerhub/extensions/batch.py:872`, `peerhub/extensions/chain_storage.py:191`. |
| Observation, quotas and views | Probes feed scoped observations with explicit evidence states. Pool health derives remaining share and PACE in percentage points, applying a qualifying stricter parent at read time. Dispatch, diag and monitor consume these facts. Optional progress adds same-class median and tracked worktree deltas. Snapshot readers and explicit repair have separate entry points. `peerhub/extensions/observation.py:136`, `peerhub/extensions/quota_capture.py:406`, `peerhub/extensions/pool_health.py:92`, `peerhub/extensions/pool_health.py:156`, `peerhub/extensions/diag.py:128`, `peerhub/extensions/diag_running.py:97`, `peerhub/extensions/monitor_read_model.py:377`, `peerhub/cli/monitor.py:560`. |
| M2 continuity | Extension host discovery/lifecycle, artifact bytes, work and skill projections, MCP, backup/restore and evaluation are separately callable. Authoritative records drive rebuildable projections. The exit gates exercise M1 with all extensions disabled and M2 with M3 disabled. `peerhub/extensions/host.py:245`, `peerhub/extensions/authoritative.py:10`, `tests/continuity/test_m2_m3_exit_gates.py:151`, `tests/continuity/test_m2_m3_exit_gates.py:170`, `docs/m2/README.md:4`. |
| M3 collaboration | Search/memory supply retrieval, routing ranks candidates, orchestration runs bounded plans, approvals bind effects, and A2A/remote runtime handle external identity and execution. These library entry points have independent adoption limits. The supported remote ask procedure uses SSH. `peerhub/extensions/routing.py:245`, `peerhub/extensions/orchestration.py:128`, `peerhub/extensions/a2a_journal.py:43`, `docs/index.md:48`, `docs/STATUS.md:31`, `docs/remote-ask.md:1`. |
| Release and CI | PR fragments enter release preparation. Protected inputs select candidate, matrix and evidence. Hosted and local verification bind sharded reports to their effective attempts. The flow resumes draft state and gates publication before the isolated OIDC upload. `tools/release_flow.py:706`, `tools/release_flow.py:1045`, `tools/release_flow.py:1253`, `tools/release_ci.py:709`, `.github/workflows/publish.yml:520`. |

**Request path.** CLI → store/profile selection → preflight → request-scoped lookup or claim → prompt record → invocation → adapter → terminal evidence → fenced settlement → response record/offset → receipt. Recovery can re-enter at lookup or settlement. Independent batch workers use the same ask path. Observation, profile stats, diag and monitor project that evidence separately. `peerhub/extensions/ask.py:177`, `peerhub/extensions/ask.py:951`, `peerhub/extensions/bridge_delivery.py:110`, `peerhub/extensions/bridge_ledger.py:1001`, `peerhub/extensions/delivery_projections.py:285`, `peerhub/extensions/batch.py:527`.

### Module boundaries within the libraries

| Capability | Responsibility and entry points |
|---|---|
| Provider specializations | Claude command/permission denials live in `peerhub/extensions/adapters/cc.py:38`, Codex arguments and event policy in `peerhub/extensions/adapters/cx.py:20`, and ag transport-specific terminal/refusal decoding in `peerhub/extensions/adapters/ag.py:473`. The common runtime invokes the provider specification. |
| Host, artifacts and work | The host resolves enabled dependencies and boots the registry (`peerhub/extensions/host.py:245`). The artifact store stages and verifies blob bytes (`peerhub/extensions/artifact.py:49`), while Work projects authoritative mutations (`peerhub/extensions/work.py:67`). |
| Skills, MCP and evaluation | The skill catalog tracks discovery, validation and activation (`peerhub/extensions/skills.py:44`), MCP exposes scoped resources/tools (`peerhub/extensions/mcp.py:87`), and evaluation binds reports to traces and dataset sources (`peerhub/extensions/eval.py:262`). |
| Backup, retrieval and memory | Backup verifies a manifest, restores authoritative state and rebuilds derived projections (`peerhub/extensions/backup.py:347`, `peerhub/extensions/backup.py:529`). Search maintains a rebuildable index, while memory assembles retained items and context packs (`peerhub/extensions/search.py:77`, `peerhub/extensions/memory.py:79`). |
| Remote work and decisions | A2A maps external task identities (`peerhub/extensions/a2a.py:221`). Routing returns a ranked decision (`peerhub/extensions/routing.py:128`), orchestration executes an accepted plan (`peerhub/extensions/orchestration.py:49`), approvals bind a grant to an effect (`peerhub/extensions/approval.py:67`), and the process runtime executes a declared capability (`peerhub/extensions/runtime_port.py:365`). |

## Invariants and limits

| Observable invariant | Evidence and scope |
|---|---|
| A committed append with identical scoped idempotency data replays one record. An offset belongs to one peer/stream and cannot move past head. | `peerhub/core/store.py:492` and `peerhub/core/store.py:609`. See the collected pins for REQ-IDEM-001/002/004 and REQ-OFFSET-003/004 in the [catalog](01-requirements.md). |
| An acknowledged cancellation with missing durable settlement proof cannot cause a second provider dispatch. | R-ask-replay-missing-cancellation, `peerhub/extensions/ask.py:104`, `tests/communication/test_reply_audit.py::test_cancelled_ask_replay_leaves_later_prompt_queued`. |
| A bounded or historical reply may remain inspectable without qualifying for a verified response file or a successful review. | R-legacy-reply-replay and R-stored-reply-verification, `peerhub/_reply_completeness.py:54`, `peerhub/cli/ask_cmd.py:696`, `tests/communication/test_output_cap.py::test_0304_store_replays_exact_reply_without_provider`. |
| An account-scope mismatch cannot attach another account's environment to the bound runtime. | `tests/communication/adapters/test_account_env.py::test_mismatched_snapshot_never_attaches_another_account`. Captured probe freshness is a separate limitation (#592, `peerhub/extensions/quota_probes/agy.py:399`). |
| A classified cx tool gap can preserve reply proof, but an oversized record above the classifier's limit leaves a gap. | `peerhub/extensions/adapters/event_parser.py:18`, `tests/communication/test_output_cap.py::test_cx_tool_record_over_classification_cap_is_a_gap` (#667). |
| Running progress and a closure's diff describe observed state at different times. | `peerhub/extensions/diag_running.py:97`, `tests/communication/e2e/test_operator_abandon.py::test_operator_abandon_persists_the_stat_at_application` (#552). |
| The staged release can continue at its recorded head when main advances. Moving to another checkout does not silently discard the cut. | `tools/release_flow.py:1284`, `tests/communication/package/test_release_flow.py::test_run_abandons_only_verified_stale_drafts` (#583). |

## Source measurements

Measured repository Python under `peerhub/` and `tools/`, including package initializers. Commands used `python -B -` with `Path(root).rglob('*.py')` and `ast.parse`. Physical lines are `len(text.splitlines())`. A function span runs from `lineno` to `end_lineno` inclusive, counting nested definitions and excluding decorators. Package data, workflows and tests are outside these LOC totals.

| Area | Modules | Physical lines |
|---|---:|---:|
| Package root | 10 | 916 |
| CLI | 40 | 10,700 |
| Core | 16 | 1,983 |
| Extensions including adapters and probes | 112 | 34,985 |
| Repository tools | 28 | 9,042 |

**Five refactoring hotspots.** Rank by observed defects, history and upcoming shared writers. Physical spans locate the seams. These describe the present coupling.

| Boundary | Measured concentration | Why movement is sensitive |
|---|---|---|
| Ask admission and replay | `peerhub/extensions/ask.py:607` has 1,149 module lines, 543 in `ask` and 29 outgoing package-module dependencies. | Resolves identity, reuse, claim, provider execution and recovery in one operation. |
| Release flow and verification | `tools/release_flow.py:1045` is in the largest module (1,775 lines), paired with `tools/release_ci.py:709` (1,309). | Candidate selection, remote side effects and local resume state must agree across tool and workflow invocations. |
| Delivery ledger and ownership | `peerhub/extensions/bridge_ledger.py:804` is in a 1,117-line module with 18 outgoing dependencies. | Settlement, recovery and reaping all depend on claim generation and the interpretation of provider exit. |
| Native delivery | `peerhub/extensions/adapters/cli_runtime.py:343` spans 328 lines in `deliver`. The shared parser is 736 lines and the process module 662. | Launch, event decoding, output limits, EOF, session attribution and usage affect the same terminal result. |
| Ask CLI and receipts | `peerhub/cli/ask_cmd.py:507` spans 323 lines in `run_ask` within 838 module lines and 26 outgoing dependencies. | Multiple presentation modes share attribution and exit-code decisions with replay. |

**Change cost over the 90 days ending at 269ef612 (2026-12-06 03:41:46 UTC).** Count first-parent integrated changes to each exact path since 7 September 03:41:46 UTC. Distinct PRs are identifiable final `(#N)` trailers; embedded issue references are excluded. “Fix” counts conventional `fix:` / `fix(scope):` subjects, a lower bound on defect work. Reproduce with `git log --first-parent --since=2026-09-07T03:41:46Z --format=%s 269ef612 -- PATH`.

| Priority and file | Commits | Distinct PRs | Fix | PR pairs ≤24 h | Concurrent file conflicts observed | Decision |
|---|---:|---:|---:|---:|---:|---|
| 1 · extensions/ask.py | 42 | 39 | 5 | 32 | 0/13 | B23 tape; five fixes show a need for coverage, no measured extraction payback. |
| 1 · cli/ask_cmd.py | 15 | 15 | 1 | 12 | 0/13 | I00 integrates narrow delegations. Capture public bytes in B23. |
| 2 · extensions/bridge_ledger.py | 10 | 10 | 0 | 8 | 0/13 | Fix missing-job handling in place (B07). B29 tapes the fence. |
| 3 · tools/release_flow.py | 25 | 25 | 1 | 104 | 0/13 | B25 tape before B13/B14, one release writer at a time. |
| 3 · tools/release_ci.py | 16 | 16 | 2 | 50 | 0/13 | Record candidate topology; production movement gated. |
| 4 · extensions/adapters/cli_runtime.py | 9 | 9 | 0 | 4 | 0/13 | B24 tape. The #667 fix landed in the parser, outside this function. |

None of the four subsequent merges touches these six paths (`git diff --name-only 269ef612..a2641ecd`). The 90-day sample and retained branch-tip sample below keep their original cutoff.

The ≤24 h column counts distinct pairs of identified PRs integrating a change to the same path within 86,400 seconds (use %ct with the same log). It measures how often a lane may need to refresh its base; overlapping hunks are a separate observation.

Conflict sample: deduplicate the retained origin feature/fix/monitor/release branch tips before the pinned commit time, excluding main, archive and integration refs (17 tips). For each non-ancestor pair, intersect the intervals from each tip’s merge-base with 269ef612 to its tip committer time (13 candidate contemporaneous pairs). Compare each lane's own base→tip file changes; none changed the same measured file differently, so no content conflict was observable. This is an upper bound on temporal overlap and a lower bound on historical conflicts: squash history cannot recover lost branch heads, discarded edits or manual rebases.

Other large modules include `tools/ci_platform.py:921` (1,115 lines) and `peerhub/extensions/batch.py:527` (980). After the three longest functions above come `run_batch` (271 lines, `peerhub/cli/batch_cmd.py:93`), `poll_codex_usage` (259, `peerhub/extensions/quota_probes/codex.py:91`) and `poll_agy_usage` (256, `peerhub/extensions/quota_probes/agy.py:301`).

The offline remeasurement at `a2641ecd` parsed all 206 files and reproduced the table and the six function spans, in order: 543, 328, 323, 271, 259, 256. Package root includes the two `config_data` Python files (93 lines). Reproduce from the repository root with this read-only Python fragment:

```python
import ast
from collections import Counter
from pathlib import Path

files, lines, spans = Counter(), Counter(), []
for root in ("peerhub", "tools"):
    for path in Path(root).rglob("*.py"):
        area = next((s for s in ("cli", "core", "extensions") if path.parts[:2] == ("peerhub", s)), root)
        source = path.read_text(encoding="utf-8-sig")
        files[area] += 1
        lines[area] += len(source.splitlines())
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                spans.append((node.end_lineno - node.lineno + 1, str(path), node.name))
print(files, lines, sorted(spans, reverse=True)[:6])
```

| Secondary hotspot | Disposition and trigger |
|---|---|
| `tools/ci_platform.py:921` | B16 reads historical run coverage. Defer a planner split until a timing change needs new selection logic. Keep protected inventory checks with their owner. |
| `peerhub/extensions/batch.py:527`, `peerhub/cli/batch_cmd.py:93` | Existing batch coincidence pins cover model-version facts. B19 owns the human chain terminal marker. Keep scheduling and claim acquisition together. Revisit extraction if either change needs to duplicate manifest binding or worker settlement. |
| `peerhub/extensions/quota_probes/codex.py:91`, `peerhub/extensions/quota_probes/agy.py:301` | B09 owns ag source timestamps and completeness. Keep provider-specific I/O separate. Revisit the Codex poller when a captured defect or a second consumer calls for a shared pure decoder. Size alone supplies no behavioral contract. |

**MECE follow-ups.** The MECE report used 42e14649. This revision also incorporates #682 (documentation and dead constant) and #683 (release preparation). Compare `git log --first-parent --oneline 42e14649..a2641ecd`. Findings: `.lane/mece-report.md:35–43`.

| Finding | Owner or trigger |
|---|---|
| Ask replay/assembly; batch manifest, worker and receipts | B23 records ask decision cases; defer the batch split until two of those consumers change independently (extensions/batch.py:195,527,800). |
| Ledger recovery/settlement | B29 baseline tape, then B07a1 in place; retain one transaction owner (bridge_ledger.py:543). |
| Parser framing/provider semantics; quota capture switch | PR #675 fixed settled-ID retirement. B08 owns the hint and replay. Defer moving decoders until a second provider needs a conflicting framing change. B09 owns source attribution; defer provider-hook extraction until a new capture duplicates the switch (event_parser.py:354, quota_capture.py:328). |
| Planner/dashboard projections and monitor watch/cache | Defer to a second concrete consumer or #557 layout change that couples read and display policy (diag_read_model.py:391, cli/monitor.py:246). |
| Numeric predicates; duplicate-key JSON and object readers | The numeric readers differ on overflow. Keep separate JSON errors until a shared reader preserves strictness and each caller’s exception contract (core/scalars.py:20, adapters/telemetry.py:55, adapters/api.py:130). |
| Binary resolution; quota-policy formatting | Defer until a second launcher or CLI renderer needs the same behavior. Preserve core direction and Windows lookup rules (binary_resolution.py:18, core/quota_policy.py:36). |
| profile_stats, runtime_port/runtime_contract naming | Defer renames until a wrong-layer import is demonstrated; architecture tests already police dependency direction. |
| Release verifier, upload and asset transport; CI routing/sharding | B25 records suite binding; B13 owns its verification. Split transport or ci_platform.py when a second independent change needs those same functions (release_ci.py:709,762,789; ci_platform.py:532). |

**Import graph.** AST-walked every `Import` and `ImportFrom`, including function-local/type-only imports, resolved relative names and imported child modules against the package tree, and counted distinct source/target module pairs excluding self. The 178 package modules have 814 static internal edges. Cells below give importer → imported layer. Dynamic dispatch and dependencies inside third-party libraries fall outside this measure.

| From / to | Root | CLI | Core | Extensions |
|---|---:|---:|---:|---:|
| Root | 2 | 1 | 3 | 0 |
| CLI | 29 | 142 | 60 | 91 |
| Core | 1 | 0 | 11 | 0 |
| Extensions | 23 | 0 | 126 | 325 |

Core has zero direct edges to CLI/extensions and extensions have zero to CLI. `peerhub.core.peer_kinds` has 33 incoming modules. Architecture tests traverse Core dependencies and isolate diagnostic readers, enforce extension and adapter allowlists, check M2/M3 slice separation, and exclude repository tools from the package. `tests/communication/architecture/test_arch_core_boundary.py:76`, `tests/communication/architecture/test_arch_core_boundary.py:249`, `tests/communication/architecture/test_arch_extension_graph.py:138`, `tests/communication/architecture/test_arch_extension_graph.py:144`, `tests/communication/architecture/test_arch_extension_graph.py:160`, `tests/communication/architecture/test_arch_tools_boundary.py:57`.

**Duplication.** In the same AST scan, compared function body dumps after removing the leading docstring and source positions, retaining names and literal values. Required ≥5 physical lines, ≥20 AST nodes and occurrences in different files. Three groups (six definitions) matched: the nine-line remote-workspace predicate (`peerhub/extensions/stream_health.py:229`, `peerhub/extensions/workspace_changes.py:90`), eight-line numeric validation (`peerhub/extensions/diag_read_model.py:47`, `peerhub/extensions/pool_health.py:53`) and five-line projection constructors (`peerhub/extensions/skills.py:68`, `peerhub/extensions/work.py:86`). The ownership risk is larger than those clones: sweep, liveness and operator recovery independently translate a missing Windows job into death evidence. `peerhub/extensions/bridge_ledger.py:555`, `peerhub/extensions/liveness.py:106`, `peerhub/extensions/bridge_recovery.py:69`.

**Dead and legacy code.** Counted exact private function-name tokens across Python in `peerhub/`, `tools/` and `tests/`. The nine definitions with a single occurrence include an argparse override (`peerhub/cli/monitor.py:38`) and eight registered model validators (e.g. `peerhub/core/models.py:129`, `peerhub/extensions/manifest.py:44`, `peerhub/extensions/observation_model.py:105`). That scan establishes no removable function. The reported `verify_required_cases` import is used on the plan-less path (`tools/release_ci.py:988`, `tools/release_ci.py:1001`). Exact historical reply display is reachable compatibility code with a regression pin (R-legacy-reply-replay, `peerhub/cli/ask_cmd.py:696`).

## Test suite shape

Offline collection used `pytest.main(['tests','--collect-only','-q','-p','no:cacheprovider','-o','addopts='])` via `python -B -`. At collection finish, grouped `session.items` by path, counted inherited markers and fixture closure, and matched canonical references to node IDs before parameter suffixes. At 42e14649 there were 9,654 collected items, 9,605 eligible under the default marker expression and 4,414 whose fixture closure includes `tmp_path`. All 9,654 include `tmp_path_factory`. The autouse configuration fixture requests its base directory for ordinary deterministic tests. Collection ran no test bodies or providers. The separate offline parser check below exercised the shipped pure reuse pin directly. `tests/conftest.py:84`, `pyproject.toml:63`, `AGENTS.md:9–10`.

| Directory under tests/ | Collected | Default eligible | Uses tmp_path | Marked slow |
|---|---:|---:|---:|---:|
| collaboration | 239 | 239 | 87 | 0 |
| communication/adapters | 1,338 | 1336 | 921 | 0 |
| communication/architecture | 17 | 17 | 4 | 0 |
| communication/bridge | 487 | 487 | 449 | 0 |
| communication/concurrency | 23 | 23 | 23 | 0 |
| communication/control | 139 | 139 | 114 | 0 |
| communication/core | 84 | 84 | 79 | 0 |
| communication/diag | 2,902 | 2902 | 525 | 0 |
| communication/e2e | 1,359 | 1350 | 765 | 0 |
| communication/fault | 43 | 43 | 43 | 0 |
| communication/integration | 28 | 28 | 28 | 0 |
| communication/live | 35 | 0 | 20 | 3 |
| communication/meta | 32 | 32 | 10 | 0 |
| communication/migration | 44 | 44 | 33 | 0 |
| communication/observation | 518 | 518 | 172 | 0 |
| communication/package | 917 | 916 | 293 | 1 |
| communication/property | 13 | 13 | 1 | 0 |
| communication/schema | 16 | 16 | 5 | 0 |
| communication/security | 13 | 13 | 12 | 0 |
| communication/soak | 11 | 9 | 8 | 2 |
| communication | 773 | 773 | 406 | 0 |
| communication/unit | 315 | 315 | 198 | 0 |
| continuity | 279 | 279 | 218 | 0 |
| tools | 29 | 29 | 0 | 0 |

At a2641ecd a fresh offline collection found 9,656 items. Walk each item’s fixture dependency graph from its initial fixtures and omit only the three autouse edges to tmp_path_factory in _isolate_config_home, _isolate_lead_dirs and _isolate_probe_cache. Of the remaining closures, 4,414 request tmp_path, 17 request the factory without tmp_path, and 5,225 request neither. B27 assigns only that last group an absent config path. The historical table above retains its original revision.

“communication” alone counts files directly under that directory. Folder names do not determine markers. Only six items are marked slow, two carry `serial_timing`, and default exclusions also include live, canary, soak and e2e. For a runtime-cost proxy, summed the 360 explicit candidate-JUnit-derived weights in `ci/release-shard-plan.json:23` by directory. Adapters total 460.1 weight units, bridge 439.5 and e2e 374.4. The three heaviest individual pins are paged catch-up (40.0), Unicode round-trip (39.2) and read-limit property (35.9). The plan uses the larger duration from the two 0.30.4 candidate cells and a default weight for short cases (`ci/release-shard-plan.json:385`). The directory weights come from historical candidate JUnit data. `docs/requirements.md:32`.

## Native measurements

### Windows observer measurement

The Windows 11 / Python 3.15.2 process in this checkout reported `IsProcessInJob(current,NULL)=1` and `QueryInformationJobObject(NULL,JobObjectExtendedLimitInformation).BasicLimitInformation.LimitFlags=0x2800` (kill-on-close and explicit breakaway bits on the queried job). This query establishes the immediate job's advertised policy only. The Claude Code and hosted Windows 3.14/3.15 measurements are **pending**. The current process ancestry was pwsh → codex → node → python → PeerHub, with GITHUB_ACTIONS unset. Neither target shell is executing this lane and the local dump contains no job-creation or survival trace. A locally installed claude executable and unrelated CI run times do not fill those cells. The exact observation fields and survival procedure are in [B07](03-design.md#b07-orphan-proof). Current fallback and its documented limitation: `peerhub/extensions/bridge_ledger.py:141`, `docs/config-hierarchy.md:90`.

A second, native control assigned a gated fixture wrapper to a fresh non-breakaway Win32 Job (the `Job` constructor in `peerhub/extensions/win_job.py:115`). Within that job, the fixed no-op child with the reaper's requested flags failed with **WinError 5**. The detached-only retry started. `IsProcessInJob(child,fixture_job)` returned **1**. `WaitForSingleObject(child,0)` returned **258** before fixture termination and **0** after `TerminateJobObject(fixture_job)`. This reproduces loss of the fallback observer at caller-job teardown. Only fixture-owned processes were terminated. The result covers this controlled Windows job and is independent of the unmeasured vendor/CI launcher policies.

In the earlier restricted Windows cx run, ordinary offline pytest selection of `test_orphan_sweep_fences_and_records_observed_outcome`, `test_cx_classified_tool_gap_keeps_reply_proof` and `test_cx_tool_record_over_classification_cap_is_a_gap` collected 83 cases. All stopped in the autouse config-home/temp fixture before their test bodies ran. No native closure pin is credited for that attempt. `tests/conftest.py:84`, `AGENTS.md:9–10`.

**Orphan incidence before the change.** Read-only evidence query through bridge_evidence.seq=73120: 103 distinct deliveries with launch_reserved and a text provider_job, 95 acknowledged at read time, seven intersecting processes_dead, six of those unacknowledged. Group by delivery_id (one reservation per delivery here). Reservations already carry provider_pid and provider_created when available (bridge_delivery.py:320–326, bridge_ledger.py:104–113). The legacy death event stores invocation_no, observed_at_s, outcome and reason; it lacks OpenJobObject’s error and handle continuity. The seven are candidates, not seven false exits. The field hold rate remains unidentified. Host incidence remains unknown; verified zero members on a retained witness handle can settle immediately; see [B07a](03-design.md#b07a--missing-job-means-unknown).

**Fixture provenance.** The earlier 83 ordinary cases stopped in the autouse base-directory setup in a restricted Windows cx shell; the saved run did not identify the effective child token. The later direct writable cx shell (Python 3.15.2) ran one named non-tmp_path node, 1 passed in 1.41 s. Rerunning that same node in an earlier workspace-write PowerShell (cx, Windows, Python 3.15.2, -B -q -p no:cacheprovider) returned rc 1 in pytest setup: WinError 5 from getbasetemp at tests/conftest.py:84, 1 error in 0.43 s. The 6 December authoring run subsequently passed the same non-tmp_path node through the approved pytest command. This qualifies that invocation only. In the measured writable worker a plain `os.mkdir` beneath a workspace-scoped root inherited access: write nonce, start new Python child, reopen and compare bytes, rc 0; fixture removed. The prior writable mkdtemp child write returned errno 13. A requested read-only cx launch failed in CreateRestrictedToken (87) before executing mkdir; read-only filesystem outcome unknown. Keep restricted tmp_path NOT RUN until the actual node qualifies each grant. [Qualification matrix](05-contracts.md#b01a-installed-binding-observations)

**Last named handle control on 42e14649.** In native Windows workspace-write PowerShell (Python 3.15.2), assign a fixed suspended fixture parent to a uniquely named job, start a sleeper grandchild, verify membership, retain an independent process handle and stop only the parent. After closing the last job handle, open_ask_job returned None immediately in both arms. WaitForSingleObject(grandchild,0) still returned WAIT_TIMEOUT (258) in both. After a 250 ms poll the unflagged control was still alive; the JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE arm signalled (0) within five seconds. This establishes asynchronous termination, **not** a 250 ms OS guarantee. Missing name plus a reservation flag cannot certify exit. Current named jobs omit the limit at `peerhub/extensions/win_job.py:148–155`.

**Fresh zero-member handle, Windows / Python 3.15.2, a2641ecd.** The offline fixture assigned a waiting child to a unique named job, duplicated the creator handle into that child as the launch gate does, and retained an observer handle. It closed the creator handle, let the child exit normally and polled accounting until zero. Process exit can precede the zero count. Opening the name again succeeded. Assignment of a second live child through this fresh 0x000C handle failed with WinError 5. A separate creator handle successfully assigned that same child to a control job. The fresh observer returned zero on three reads 0.25 s apart. The closed-admission argument depends on the verified dead wrapper, absent gate and PeerHub's handle rights. The sample alone establishes no general Windows timing bound. Repeat on the supported runners at integration. `peerhub/extensions/adapters/process.py:320`, `peerhub/extensions/win_job.py:138,157,163,172`.


### Tool parity

The historical six-step probe used a fresh worktree without cc's local rules. “Version” below means the command reported its version. Step six selected a nonexistent pytest file. No step exercised pyright, a successful test body, an authorized GitHub read or a writable source edit. The probe has no cc writable or API run. `.lane/tool-parity-probe.md:1`, `.lane/tool-parity-probe.md:3`, `.lane/tool-parity-probe.md:7`.

| Binding | Observation and current boundary | Phase B consequence |
|---|---|---|
| cc | Read README and ran git status. Headless approvals denied pytest, temp and gh commands. The ticket also records writable failures in fresh worktrees. Packaged cc.setting_sources is probe. A passing probe enables --setting-sources project,local on ordinary turns. Without that PASS or explicit on, user settings are also eligible. Restricted votes ignore project/local (docs/adapters/cli-options.md:19, cc.py:50–76). `.lane/tool-parity-probe.md:7`, `.lane/open-issues.md:1`, `peerhub/extensions/adapters/cc.py:51`. | B02 reports the worker-local file fact and documents the copy step. |
| cx | Read and git worked under both grants. Both returned pytest/gh versions. Read-only could not create usable temp space; writable could not write inside the temp directory. The experiment did not try Git Bash, clone or authenticated network access. Earlier Windows observations record proxy/credential failures and a Git sh.exe clone failure. `docs/adapters/cx.md:61`, `docs/adapters/cx.md:69`. `.lane/tool-parity-probe.md:8`, `.lane/tool-parity-probe.md:9`, `AGENTS.md:9–10`. | B03 reran the redirected step in writable cx: mkdtemp succeeded, child write failed with errno 13. The inherited plain-mkdir writable control then passed child reopen. Schedule the qualified-root fixture; retain NOT RUN for tmp_path pending a real node per grant. Pyright passed in the earlier writable shell. The non-temp node failed in one autouse setup and passed in the later approved pytest invocation. The installed-binding matrix records the commands. |
| ag | Both grants read the file. Steps 2–5 were skipped. Instruction suppression is one hypothesis. lessons.toml:43 records an empty reply after a denied helper command. Step six reached pytest. This measures neither successful tests nor approval of git/gh or edits. Current modes are plan and accept-edits; plan alone cannot enforce source immutability. `.lane/tool-parity-probe.md:10`, `.lane/tool-parity-probe.md:11`, `AGENTS.md:33`, `peerhub/extensions/adapters/ag.py:18`, `docs/requirements.md:164`. | B01a records both grant traces before B06a changes the packaged literal. |
| ca, oa, ga | The API base declares no workspace access and rejects writable construction. Their current text transports have no local tool execution contract. `peerhub/extensions/adapters/api.py:257`, `peerhub/extensions/adapters/api.py:276`, `peerhub/extensions/adapters/api.py:423`. | Record the transport limitation in the qualification matrix. |

Packaged guidance itself recommends inlining material or avoiding tools for specific model families. The conformance suite must isolate instruction effects from native capability; editors use the two retained grant observations to qualify static ag wording. `peerhub/config_data/model-defaults.toml:201`, `peerhub/config_data/model-defaults.toml:216`, `peerhub/config_data/lessons.toml:43`.

## Documentation drift

| Source and mismatch | Checkout evidence |
|---|---|
| NOW State still names v0.30.6 after the v0.30.7 preparation. Its #552 follow-ups remain open alongside delivered running progress. | `NOW.md:10,17`, `CHANGELOG.md:11–16`, `peerhub/extensions/diag_running.py:97`. |
| The frozen M1 release contract requires real-provider evidence to publish. The current release workflow treats G3 as observational. | REQ-REL-002 in the catalog, `docs/requirements.md:42`, `CHANGELOG.md:35`. |
| The selection and verification CLI routes differ (#629). Candidate selection requires a plan or candidate root. Direct `--verify-ci-reports` still accepts no plan and falls back to required cases, while unsharded local verification skips the provenance check. The Publish workflow supplies the plan. | `tests/communication/package/test_release_ci.py:187`, `.github/workflows/publish.yml:202`, `tools/release_ci.py:1203`, `tools/release_ci.py:999`, `tools/release_flow.py:1217`. Superseded at `93cc9113`: B13 (#702) and #715 make both routes refuse with `candidate_topology_required`; the registry pin is D10. |
| #563's “verified local cleanup” has a Windows exception. Seen by name, an unopenable job can look the same as an empty tree to three consumers. | `docs/requirements.md:68`, `peerhub/extensions/win_job.py:101`, `peerhub/extensions/bridge_recovery.py:69`. |
| The 0.30.7 changelog includes usage factors and verified draft cleanup under --abandon-stale. | `CHANGELOG.md:26,30`, `peerhub/extensions/usage_normalization.py:136`, `tools/release_flow.py:1300`. |

At a2641ecd, all 776 distinct test file/function pairs in the As-Is table resolved to definitions. The shipped retired-ID reuse node passed through pytest on a2641ecd (1 passed, 0.32 s). An earlier restricted run stopped at tests/conftest.py:84. Direct parser feed/close with 65,536 retired and 64 settled IDs selected OK with answer_loss=false, and one further distinct commentary ID changed answer_loss to true. Roadmap validation used Git tree a2641ecd for catalog links, headings and function references; the revised 18 funded requirements map to 18 packages. The 291 canonical rows contained 690 pin references (636 distinct) before this audit, all resolvable. The sharded-provenance row now also identifies its existing local test. The As-Is catalog flags inadequate scope separately from stale function names. `docs/requirements.md:20`, `tests/communication/package/test_release_publish.py:854`.

## Phase D scoring

This section scores every item in the [Phase D intake](01-requirements.md#phase-d-intake--7-december-2026), or gives the reason it has no score. It extends the [package funding table](#package-funding-decisions) with value, risk and confidence. Scores rank admission and cut order. They do not order dependent work.

**Formula.** Score = (V + R) × C ÷ E. E is the likely effort in lane-days (8 service hours each), covering W, V, R, CI and L. E has a floor of 0.125, one cycle, so a one-line fix cannot dominate the ranking. Effort columns give optimistic/likely/pessimistic service hours. These are estimates, not measurements.

| Anchor | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|
| **V value** | No visible effect | Saves an occasional lead step | Removes a recurring lead step or adds a diagnostic | Owner-mandated capability, or ends a recurring lane stop | Blocks a release or an owner goal |
| **R risk reduction** | No failure mode | Removes harmless waste | Wrong diagnostic, or a lane stop without data loss | A wrong release, verification or routing could pass | Data loss or publication of an unverified artifact |

**C = min(Ce, Cf), using only the values 1.0, 0.7 and 0.5.** Ce is the estimate confidence: 1.0 when a comparable Phase C package was measured, 0.7 for an analog, 0.5 when unknown. Cf is the fix confidence: 1.0 when the location and test are known, 0.7 when the shape is known, 0.5 when it needs external evidence or discovery.

**Funding line.** Fund an admissible item that scores **3.0 or more**. Admissible means its evidence is available, its consumer is named and no owner gate is open. The line is set by its own definition, not by the ranking: 3.0 is the score of one full lane-day of work with V + R = 6 at the lowest confidence, 0.5. Owner mandates (rows 102 and 109, #705, #720) are funded at any score. Exclusion rules E1–E6 apply before the line. Capacity: the funded set fits the X and G pace caps in the [cost estimate](05-execution-plan.md#cost-estimate).

| Rank | Package · items | V | R | C (Ce/Cf) | Effort h, o/m/p | E | Score | Decision |
|---:|---|---:|---:|---|---|---:|---:|---|
| 1 | D10 · #620 item 5 | 1 | 3 | 1.0 (1.0/1.0) | 0.5 / 1 / 2 | 0.125 | 32.0 | closed out (PR #734) |
| 1 | D10 · #629 item 3 | 2 | 2 | 1.0 (1.0/1.0) | 0.5 / 0.75 / 1.5 | 0.125 | 32.0 | closed out (PR #734) |
| 3 | D0 · 22 close-candidates | 2 | 1 | 1.0 (1.0/1.0) | 0.5 / 1 / 2 | 0.125 | 24.0 | closed out (lead) |
| 4 | D2 · #694 | 2 | 2 | 1.0 (1.0/1.0) | 1 / 1.5 / 3 | 0.19 | 21.3 | closed out (PR #732) |
| 5 | D1 · #716, #695 | 3 | 4 | 1.0 (1.0/1.0) | 2 / 3 / 6 | 0.375 | 18.7 | closed out (PR #727) |
| 6 | D10 · #620 item 1 | 1 | 2 | 0.7 (0.7/1.0) | 1 / 1.25 / 2.5 | 0.156 | 13.4 | closed out (PR #734) |
| 6 | D9b · #686 | 4 | 2 | 0.7 (0.7/0.7) | 1.5 / 2.5 / 5 | 0.31 | 13.4 | closed out (PR #721, 2 G starts; 3P parked E4) |
| 8 | D7 · WE-#42 | 3 | 2 | 0.7 (0.7/1.0) | 1.5 / 2.25 / 4.5 | 0.28 | 12.4 | closed out (workspace-env PR #46) |
| 9 | D4 · #689 | 2 | 3 | 0.7 (1.0/0.7) | 1.5 / 2.5 / 5 | 0.31 | 11.2 | closed out (PR #728) |
| 9 | D5 · #705, with D8 | 3 | 1 | 0.7 (0.7/0.7) | 1.5 / 2 / 4 | 0.25 | 11.2 | closed out (#705 closed, PR #730) |
| 9 | D3 · #714 | 4 | 3 | 0.7 (0.7/0.7) | 2 / 3.5 / 8 | 0.44 | 11.2 | closed out (PR #729) |
| 12 | D11 · #720 monitor dashboard | 4 | 2 | 0.7 (0.7/0.7) | 2.5 / 3.5 / 8 | 0.44 | 9.6 | closed out (PR #731) |
| 13 | D9a · #605 | 3 | 2 | 0.5 (0.7/0.5) | 2.5 / 3.75 / 7 | 0.47 | 5.3 | closed out (PR #733) |
| — | #620 item 4 resume dispatch | 1 | 2 | 0.5 (0.7/0.5) | 2 / 3 / 6 | 0.375 | 4.0 | park E6, B14b (no duplicate dispatch recorded) |
| — | WE-#31 second-workspace entries | 2 | 1 | 0.5 (0.5/0.7) | 0.5 / 4 / 8 | 0.5 | 3.0 | park E5: the other workspace decides |
| — | #504 ag refusal | 1 | 2 | 0.5 | 2 / 4 / 8 | 0.5 | 3.0 | park E4: sample missing |
| — | #571 B16 remediation | 2 | 2 | 0.7 (0.7/0.7) | 4 / 8 / 12 | 1.0 | 2.8 | owner gate |
| — | WE-#25 scratch retention | 2 | 3 | 0.5 | 4 / 8 / 16 | 1.0 | 2.5 | park E6 |
| — | WE-#19 hook output | 1 | 1 | 0.5 | 2 / 4 / 8 | 0.5 | 2.0 | park E6 |
| — | #587 hash contract | 1 | 2 | 0.5 | 4 / 8 / 16 | 1.0 | 1.5 | park E6 |
| — | #589 receipts and phases | 1 | 2 | 0.5 | 4 / 8 / 16 | 1.0 | 1.5 | park E6 |
| — | PR #506 activity export | 3 | 1 | 0.7 (0.7/0.7) | 8 / 16 / 24 | 2.0 | 1.4 | park E4 |
| — | #586 local scheduling | 1 | 1 | 0.5 | 4 / 8 / 16 | 1.0 | 1.0 | park E5 |
| — | #681 follow-up queue build | 4 | 2 | 0.5 (0.5/0.7) | 16 / 28 / 48 | 3.5 | 0.86 | owner gate, B33 |
| — | #591 authenticated G3 | 2 | 3 | 0.5 | 12 / 24 / 40 | 3.0 | 0.83 | park E5 |
| — | #551 profile gaps | 2 | 1 | 0.5 | 8 / 16 / 32 | 2.0 | 0.75 | park E5 |
| | **Approved total** (11 packages; D9b closed out, 2 G starts; ex-D12 → #723, ex-D13 → #722) | | | | **17.0 / 26.0 / 53.5** | **3.25** | | PERT 29.1 h = 3.64 lane-days |

D10 totals 2 / 3 / 6 h across its three items. D5 includes the lead's 1 h D8 decision record.

**Unscored items.**

- **The 22 close-candidates** have no score. Their evidence is in the intake table, and D0 is their only cost.
- **#676** has no score. It is an umbrella whose work in Phase D is D3 and D9b (closed out in PR #721); `cc` cells are done in PR #724 (`cc` read-only 7/7, `cc` writable 7/7), and the remaining cells are tracked outside Phase D in `#722` (`cx` read-only scratch disposition and `ga`/`oa`/`ca` transport-limitation acceptance), `#723` (ex-D12 `ag` wording) and `#686` (`3P` cells).
- **#620 items 2–3 and #629 items 1–2** shipped and carry no score.

**Held-item analysis (row 109).**

- **#605.** Done (2026-12-07, PR #733; v0.32.0). The installed agy is 1.5.25 (profile re-verification in 0.31.0); the issue was written against 1.5.23.
  - **Method 1:** sentinel echo on the outer/repo/sub layout in workspace scratch (AGENTS.md, GEMINI.md), plus a quote of one existing distinctive line from `~/.gemini/GEMINI.md`, recorded as a match boolean. This takes two G starts and writes nothing outside the workspace; see [D9a](03-design.md#d9a-ag-loaded-paths-605-from-m1).
  - **Method 2:** `--log-file`. **Method 3:** stream-json path fields. Methods 2 and 3 share one G start.
  - **What counts as proof.** A loaded-path field in the log or the stream is exact evidence. A sentinel echo or a global-line match seen in two of two runs is observed evidence. Anything else is unobservable.
  - **Scope.** The 3P cells are excluded (3P-7D is at 0%). The three starts are separate from #686's two.
- **#620 item 1.** Done (2026-12-07, PR #734; v0.32.0). Previously nothing deleted `rel/ci-<sha>`, and zero such refs existed on 7 Dec, so the cost was latent.
- **#620 item 4.** A visibility window between dispatch and the run list can start a second run. A run-list check cannot close that window, because the first run is not visible yet; a durable dispatch marker is the fix (Cf 0.5). With R = 2 (harmless waste) it scores 4.0, but no duplicate dispatch has been recorded, so it is parked under E6 with B14b's trigger.
- **#620 item 5.** Done (2026-12-07, PR #734; v0.32.0). A one-function test in the file D1 edits, so it follows D1.
- **#629 item 3.** Done (2026-12-07, PR #734; v0.32.0). This is a registry-only change. Nit 2 is closed by `test_reuse_second_suite`. Nit 3 is checked: `verify_required_cases` is live (`tools/ci_platform.py:748`, called at `:785`, `:835` and `:1095`), so nothing is removed.
- **#629 at this baseline.** Line 307 of this analysis described the routes at `a2641ecd` and is now annotated as superseded.

### #720 data sources

D11 adds no new collection. Each datum is classified as available (the monitor reads it), derivable (a PeerHub or standard-library source exists but is not shown) or unavailable (no provider reports it; parked, never estimated). Importance runs from 1 (gates the next dispatch) to 5 (JSON only).

| Datum | Imp. | Status | Provider · file · field |
|---|---:|---|---|
| Quota | 1 | available | POOLS (`extensions/monitor_quota.py`); `diag quota --json` `pools[].items[]` LEFT, `window.resets_at` |
| Memory | 1 | derivable | `core/load_limits.py` `free_ram_bytes()` → `ram_free_gb`, floor `ram_min_gb`; total from `psutil.virtual_memory().total` |
| CPU | 2 | derivable | `load_limits.read_resources().cpu_busy_pct` (psutil; 0.25 s sample `CPU_SAMPLE_SECONDS`), used by `diag --plan` and `diag running`, not the monitor |
| Lead context | 2 | available (Claude leads) | LEADS `ctx` from `extensions/lead_sessions.py` (`_CONTEXT_COMPONENTS`: input, cache read, cache creation). cx/ag leads: **unavailable** → B37 |
| Lead cache read/write | 3 | derivable | Same parse (`lead_sessions.py:50`); today summed into `ctx`, kept separate in D11 |
| Lead output and session-start tokens | 4 | derivable | Same transcript usage records: `output_tokens`; session start = usage of the first assistant turn |
| Model in use | 3 | available | Lead: LEADS `model`. Peer: the ask's binding in `extensions/profile_stats.py` `ask_measurements` `model` (not the current profile) |
| Input/output tokens | 3 | available | `ask_measurements` `input_tokens`, `output_tokens`, `prompt_tokens` (normalized in `usage_normalization.py`) |
| Cache facts | 3 | available | `ask_measurements` `cache_read_tokens`, `cache_write_tokens`, `cache_read_pct`; RECENT `c91%` from `cli/monitor_recent_view.py` `_recent_facts` |
| Prompt-cache hit | 3 | derivable | Per profile: asks in the window with `cache_read_tokens > 0` over asks with a measured prompt; `?` where the provider omits the field (oa/ga optional) |
| Reuse count | 3 | available | `extensions/monitor_sessions.py` `reuse_count + fresh_count` → `uses` (RECENT `u<n>`) |
| Onboarding tokens | 4 | derivable proxy | Median `prompt_tokens` of asks with `ask_measurements` `mode == fresh` ("fresh-in", includes the brief). The RECENT `R`/`F` mark is the session's current mode (`monitor_activity.py:346`) and cannot be used. The instruction share is **unavailable** → B35 |
| Disk | 4 | derivable | `shutil.disk_usage` on the store's volume; no PeerHub source |
| PeerHub version | 4 | derivable | `peerhub/_version.py` `__version__`, imported by `cli/monitor_links.py:46`, not printed |
| cc cache TTL fields | 5 | available | `usage_normalization.py` `_TTL_FIELDS` for cc; JSON only. cx/ag TTL **unavailable** → B36 |

**Window.** TOKENS uses `RELIABILITY_WINDOW_HOURS` (24 h, `profile_stats.py:36`), read through the once-a-minute `_usable_rows_cached` (`cli/monitor.py:136`). The activity read model holds one latest delivery per stream (`monitor_queries.py:156`) and is not a source for sums.

**TOKENS vs existing lines.** The usable line gives reliability and input per usable reply. USAGE (`--expand`) gives per-peer session totals. TOKENS adds, per profile and window: output, cache read/write, hit rate, uses and fresh-in.

**Priority order** (extends [monitor-view-structure §6](../monitor-view-structure-0.30.md); the height cut drops from the bottom):

1. Verdict, with the version at its right end.
2. ALERTS.
3. POOLS.
4. SYSTEM. It gates local starts, as the memory hold showed.
5. RUNNING.
6. RECENT. It is second tier in §6 and carries the usable line (R-monitor-usable-line).
7. LEADS. This keeps the order from #430.
8. TOKENS. It explains cost and gates nothing.

**D11 estimate analog (Ce 0.7):** #668. It added busy-lane fields to `diag running` with read-model, view and test changes of similar size (+281 lines, 13 files). **Re-check (r7).** The r6 lead facts add three fields, a bounded head read, LEADS cells and two tests, about 60 lines, and ride in writer cycle 2. The estimate stays 2.5 / 3.5 / 8: the likely value already holds three cycles, and the pessimistic 8 h covers a fourth.

**Cut order if X quota or RAM is short:** D4, then D5's evaluation ask (the D8 decision record waits). D3, D9a and D10 are mandated (rows 102 and 109) and move instead of being cut.
