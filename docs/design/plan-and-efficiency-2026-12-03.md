# Release plan and token efficiency (2026-12-03)

Status: draft (owner rows 58–64). See the [release workflow](../release-workflow.md), [0.30.5 release path](release-path-0.30.5.md) and [loop review](loop-review-2026-12-03.md).

## 1. Decisions needed from the owner

1. **0.30.6 timing.** If Spike B exceeds eight minutes dispatch-to-green, allow a one-cut re-baseline or hold? Both recommend the exception if correctness gates pass. Keep 11–15 minutes as the production comparison.
2. **Profile delta and API spend.** Approve the checked cc 2.1.335 delta and eight promotions or hold? Keep ca/oa/ga availability-only or fund benchmarks? Both recommend approval and availability-only until demand.
3. **Live quota.** Approve or defer #564, #551 and optional flag probes? Both recommend #564 during 0.30.5 and #551 after 0.30.6 with fresh pool evidence. Budget flag probes separately.
4. **Draft #506.** Keep it pending native receiver validation or retire and archive it? Both recommend keeping it.
5. **Reply extraction.** Start with stored-record retrieval or add file sinks too? Astra recommends retrieval first. Neon recommends both.
6. **ag startup.** Choose a fix after reproduction or preselect cache/backoff changes? Astra recommends tracing before choosing. Neon recommends a quick trace followed by the cache/backoff fix.
7. **Sessions.** Keep checkpoint-based resets and the current turn guard or add early triggers? Astra recommends safe-boundary resets and measured pilots. Neon recommends stage clears, a 50–60% trigger, a lean preset and earlier peer advisories.
8. **Efficiency checks.** Pilot advisory comparisons or adopt numeric triggers now? Astra recommends a narrow advisory pilot. Neon recommends the broader warning set in §6. Both limit hard caps to explicit contracts.
9. **CLI bundling.** Keep 0.30.7 orphan-only or add efficiency CLI work? Astra recommends isolation. Neon isolates #563 in the release plan and proposes bundling in the efficiency reply. Use isolation pending disposition.

## 2. Release plan

| Order | Scope and expected tier | Gate |
|---|---|---|
| 0.30.5 closeout | Tier 3 bootstrap, #569 with #561/#564 | Green PR CI → squash → prepare merged SHA → candidate and both legacy cells with parity → opted-in G3 and #564 probe → staged hosted dry run → publish, clean exact-version install and wheel/tag match. |
| 0.30.6 | Tier 1 profile data, first production fast path. G updates cc 2.1.335, defaults revision and eight PONGs. | Spike B first. Clean-config effective bindings, alias check, generated views, owner approval and zero protected-path merges since 0.30.5. Frozen-head evidence, push reuse, staged hosted verification, flip and exact-version availability. |
| Controls PR | Guarded Tier 0 if classified. #567/#568/#559, #562 parity retirement, shard/cache tuning. | Guarded integration gate. Retire legacy after both parity results. Require both G4 cells, trusted test selection and candidate/verifier root separation. |
| 0.30.7 | Tier 3 fast path expected. Isolated #563. | Agreed design, caller death before/after dispatch, reaper death/fallback sweep, PID reuse, pre-effect gate, timeout evidence and claim release. |
| 0.31.0 | Tier 3 fast path expected. #557 view model, column layout, format/theme registry and presentation fixes. | Preserve goldens through migration. Review visible fixes next and adaptive interactive default separately. Keep deterministic piped output. |
| 0.31.1 | Tier 3 fast path expected. #552 items 2–4, #551 preview, #504 on fixture proof and completed Q data. | Busy-lane, scope, recoverable termination and provider-free preview tests. Reclassify assembled diff. |

Four PyPI cuts after .5. Classify cumulatively from the last published tag and check fast-path protected bytes against the integration base. Ordinary PR plus fresh post-merge evidence is the ineligibility or base-move fallback. Failed checks or review hold the cut.

**Spike B.** Exercise fast-forward, push reuse, staging and hosted dry verification, protected-change rejection, ordinary fallback and zero duplicate matrices. Time queue, dispatch-to-green, push reuse, dry verification and flip separately. Spike A measured ~12 min plan-to-merge. Spike B has no PyPI publisher. Measure frozen-head-to-PyPI through exact-version availability on production .6. If rehearsal exceeds eight minutes dispatch-to-green, get owner disposition first.

**Controls.** H1 binds pinned-main verifier code to explicit candidate data roots, allowlists OS/Git environment for the base classifier and checks both G4 cells at the same attempt in `verify_dry_run`. Pin hostile inherited env, missing/skipped/duplicate/wrong-head jobs and divergent catalogs. Align push-health prose, bound polling and paginate (30 s/100 proposed). Keep REST/tag/GraphQL duplicate discovery. H2 compares cached seven serial shards with cached 4×`-n 4` or 6×`-n 2` per cell. Match tests, weights and PR load. Require exact union, serial parity and repeat greens in both cells. Prefer fewest jobs meeting eight minutes. Pin soak config and independently verify shard/oracle selection with trusted exclusions.

### Lanes

`P` = `tests/communication/package/`. `cli` and `extensions` are under `peerhub/`. Lead owns Git and shared release files, including version, CHANGELOG, NOW, STATUS, requirements, release-workflow and CONTRIBUTING. One writer per path.

| ID | Scope | Owned paths or outputs | Start | Overlap | Seat | Estimate |
|---|---|---|---|---|---|---|
| R | .5 closeout | Release state/receipts | Now | S, G, E, D1–2, H1–3 | Lead | 60–90m elapsed |
| S | Spike B | Probe repository/receipt | .5 controls assembled, capacity | R waits, G, E, D1–2, H1–3 | Lead | 30–50m |
| G | #551 promotions | `peerhub/config_data/model-defaults.toml`, `docs/model-profiles/*` | .5 branch head | R, S, E, D1–2, H1–3 | ag.standard, cx.effort + ag.effort review | 20–30m |
| E | Refusals and #504/#515/#516 fixtures | Redacted workspace packet | Now | R, S, G, D1–2 | Lead extracts, ag.effort reviews | 15–25m |
| D1 | #557 design | Monitor design, read-only | Now | R, S, G, E, D2, H1–3 | cx.deepthink + ag.deepthink | 20–30m |
| D2 | #563 design | Timeout design, read-only | Now | R, S, G, E, D1, H1–3 | cx.deepthink + ag.deepthink | 25m |
| H1 | Publish/floor/dry-run/polls | `tools/release_{evidence,ci,flow}.py`, `publish.yml`, P release tests outside H2 | .5 branch head | R, S, G, H2–3, D1–2 | cx.effort | 35–45m |
| H2 | Selection/parity/shards, #559 hook | `ci.yml`, `soak.yml`, `ci/release-shard-plan.json`, `tools/ci_platform.py`, `P/test_{ci_workflow,release_shards}.py` | .5 head, retire after parity | R, S, G, H1, H3, D1–2 | ag.effort | 45–75m |
| H3 | #559 recipe/inventory | `P/test_lead_loop.py`, doc text to lead, tool hunk to H2 | .5 head | R, S, G, H1–2 | ag.standard | 30–40m |
| O | #563 | `extensions/{ask,process_tree,bridge_ledger}.py`, adapters `{process,api}.py`, timeout policy tests | D2 agreed | .6/Controls CI, M1–2, B1 | cx.effort, ag/cx.deepthink review | 60–120m |
| M1 | #557 model/layout/theme | `cli/monitor_{model,layout,theme}.py`, `cli/quota_format.py`, layout tests | D1 agreed | Controls/.7 CI, O, B1 | ag.effort | 45–60m |
| M2 | #557 migration and view fixes | `cli/monitor_{sections,format,views,snapshot}.py`, `cli/view.py`, other diag tests | M1 | .7 CI, O, B1 | cx.effort, ag/cx.deepthink review | 60–120m |
| B1 | #552, #551 preview, conditional #504 | `cli/{ask_cmd,batch_cmd,diag_cmd}.py`, `extensions/{batch,workspace_changes}.py`, conditional `adapters/ag.py` and tests | Fixtures/CLI now, rebase termination on O | O, M1–2, .31.0 CI | ag.effort + cx.effort, disjoint paths | 45–75m |
| Q | #551 xhigh/high, regex rerun, effort grid | Benchmark records, defaults and cards after G | .6 and quota opt-in | M1–2, B1 | Lead + opted-in seats | Quota-dependent |

**Order and serial work.** #569 and verified .5 → Spike B accepted and G → H1–3 → O → M1 then M2 → B1. Lead serializes main pushes, merges, freeze/prepared writes, G3 and publish across cuts. Within a cut G3 can overlap CI after preflight, first review pass and opt-in. One large Windows wave under the observed 20-job ceiling. Two fresh cross-family frozen-head reviews may overlap. Require mean ≥80 and zero functional defects.

**Branches.** Keep `main`. Squash #569 on green and delete `rel/0.30.5` after verified publication. Keep draft #506 and `feat/activity-export-v1-20261128` pending receiver proof or owner retirement. Before deleting temporary refs/worktrees, check head, integration, dirt, liveness, PR/runs and pending release use. Cancel both superseded frozen PR runs.

### Open issue dispositions

| Issue | Disposition and close proof |
|---|---|
| #504 | E pins agy 1.5.20 argv/stream evidence for `result.error` and `error_message`. Ship in .31.1 only if contiguous no-tool refusal is proven. Gaps, unknown, tool work and incidental text stay uncertain. |
| #506 | Keep draft. Native WP6 ingest/restart selects scope. Pin reply-to scope, cursor heads, provenance, explicit `--db` and alias lineage. |
| #524 | Open until versioned cx per-call usage is distinguishable from turn totals. Preserve null meanwhile. |
| #551 | G, offline analysis of 11 refusals, API policy, .31.1 same-versioned-model/effective model-pool-state-age preview and Q benchmarks/grid. Test alias, workspace override and stale evidence across ask, manifest and `--to`. Close after all dispositions. |
| #552 | .31.1 in-flight health/elapsed/activity/commit-diff facts, `--touches` dirty overlap and terminate-keeps-worktree with diffstat. Close after formally deferring items 1/5 on restart durability/changelog contention. |
| #557 | .31.0 migration then retire `group_lines`, #553 bounded/deduped JSON, one pool table, G-7D/context and model provenance, #544 alert list/open. Close on goldens, property and presentation tests. |
| #559 | Controls: prose classifier, short unique temp root and cleanup inventory in `ci_platform.py`/CONTRIBUTING. Pin guarded prose, longest fixture and dirty/live retention. |
| #561 | .5 package/publish proof for items 1–5, 7 and temp flake. Record manual-editor race limit. |
| #562 | Close after rehearsal, production timing/disposition and legacy parity retirement. |
| #563 | Close on isolated .7 and orphan/process-identity gates above. |
| #564 | .5 settlement and tracked scan. Close on posted live two-process deadline and stream-health result. |
| #567 | Controls: older candidate passes with main-only new ID, missing candidate ID fails. |
| #568 | Controls: candidate deselection fails shard and oracle checks. Preserve normal exclusions. |

E uses redacted in-workspace fixtures for #515 cx command/result and #516 ag denials. After two weeks of class-tagged asks, report Slice E coverage and pool cost. Mark outcomes at triage. Measure three binding refreshes.

## 3. Token efficiency

Lead-session settings, the `orchestrator-check` lesson and its measurements: [orchestrator check](orchestrator-check-2026-12-03.md).

### Where tokens go

Count first-pass content by type and extra rounds/status reads separately. Resume and fan-out multiply work.

| Cost | Exposure and measurement |
|---|---|
| Instructions and brief | Guide ~1.3 KB, roles ~2 KB, lead fixed overhead ~40k. Review briefs referenced 61–145 KB diffs plus replies. Packet-only votes concentrate input in the brief. |
| File reads | Tool-enabled impl/review and lead hunk reads. Single read-only reviews: cx 534k–1,758k input, ag 115k–1,923k cached, cc 143k–1,758k. Read share unknown. |
| Other tool results | Command output, test tails, CI logs. One contaminated suite cost a 13-minute rerun. Per-tool token share unknown. |
| Reasoning | Provider and effort drive hidden work. Sample input/output per ask: cx.deepthink 5,129k/25k, cx.effort 2,775k/14k, cx.astra review 1,842k/9k, ag.neon review 1,134k/27k. Hidden attribution incomplete. |
| Reply and intake | Lead read ~30 replies of 5–25 KB, including two ~9 KB evidence-free deliveries. |
| Extra asks | Five review rounds, three potentially avoidable. Started failed consults spent 50k–1,241k apiece. Parse errors spent zero provider asks. |
| Status reads | Text plan 1.6 KB vs JSON 15.6 KB. One 40m watcher at 3s vs 60s is ~800 vs ~40 intervals. Direct human monitoring consumes zero model input. |

cx.effort reported ~4.92B input across 1,774 asks, ~97% cache reads. PeerHub shapes packet, seat and display. Providers control context, cache and internal tool output. Track lead bytes, peer tokens and pool points separately. [Peer efficiency](peer-efficiency-2026-11-29.md)

### Ranked fixes

Astra’s final order with Neon’s implementation details. `CLI slice` means scoped work after 0.30.6. Preserve §2 cuts pending §1. Paths use the lane abbreviations above.

| Rank and release | Fix and implementation point | Regression, siblings and measurement |
|---|---|---|
| 1 · Lead now | First finding names invariant, siblings and negative test. Send frozen fix delta/proof to objector. [Reviewer role](../roles/reviewer.md) | Two affected entries require two fixes. Cover single, batch and release reviews. Measure rounds/input per closed finding and reopens. |
| 2 · Lead now, CLI slice | Resolve seat in `adapters/common.py::ProviderSpec`. Render evidence intent and legal reads. Validate via `extensions/ask.py`, `batch.validate_tasks` and `diag_permissions._ag`. Use `cli_runtime.py` tool events. | cx shell, ag file tool, cc and API. Pin untrusted ag workspace, forbidden commands, empty packet vote, confirmed zero vs unknown events, aliases/resume/manifest/`--to`. Count rejects, evidence-free deliveries and retry input. |
| 3 · Lead/docs now | Name symbols, ranges and targeted pytest nodes in briefs. Quiet flags `-q --tb=short --no-header -p no:cacheprovider`. Authorized log wrapper returns exit/counts/failing IDs/omissions/locator. Bind full suite to clean SHA/config/attempt. | Pin late failures, collection errors, interruption, read-only fallback and stale SHA across lead/impl/review. Measure input, rerun minutes and missed failures. [CONTRIBUTING](../../CONTRIBUTING.md) |
| 4 · CLI slice | Opt-in bounded `ask_cmd._print_final_result`/`run_ask` and `batch.run_batch`/`render_text`. Status/cause, locator, bytes, blockers, denials, scope/changes and omissions. Separate stderr. | Unicode 50 KB trailing OBJECT, warning, exact fetch, empty/uncertain/replay and mixed failure. Preserve exit and four-key `--final-only`. Measure displayed lead bytes and parse/fetch steps. [Commands](../commands.md) |
| 5 · Lead now, CLI slice; B1 pool preview in .31.1 | Literal ordered UTF-8 via `ask_cmd.read_ask_prompt`, `batch_cmd.register_batch_parser` and `batch.targets_manifest`/`parse_manifest`. Preview bytes/fan-out/class/seat. `guide.render_guide` uses `TASK_CLASSES`, `report_ask_parse_error` preserves parser cause. | Pin path resolution, backslashes, multibyte >24–25 KB advisory, joined 1 MiB cap, conflicts, missing peer/class and manifest/`--to` parity. Keep guide cap and safety warnings. Count repair turns, bytes and class/seat cost at equal recall. |
| 6 · Lead now, optional .31.x | Wait on local process/durable batch result and one `gh run watch --interval 60`. For disconnect use `diag_cmd` plus optional owner-filtered `diag_running.running_report`/`format_running`. | Failed task with zero leases, dead worker/live lease, unknown owner and hosted failed/cancelled exit across PR/publish. Count polls, REST calls and ingested bytes. |
| 7 · .31.1 scope facts, later .31.x | Persist baseline-relative observations via `workspace_changes.snapshot`/`changes`/`scope_breach` and ask replay. Forward writable `expect_paths` via `batch.parse_manifest`/`default_argv_builder`. Add `stream_health` delta and verified `event_parser.py` or CI/JUnit digests. | Dirty baseline, untracked/binary/rename, partial→unknown, stale SHA/attempt, omitted path, legacy replay and invocation without result. Cover ask/batch/handoff. Count duplicate checks and lead-read bytes. |
| 8 · Lead now, runtime slice after trace | Check pool/load. Trace `ask_cmd._wait_for_ask_resources` vs `ag_transport._detect_ag_transport` and `common.cached_cli_version`. Reconcile mid-turn uncertainty before retry. | Saturated single/batch, executable change, failed pre-start probe and post-start quota. Include `load_limits.py`. Measure false holds, lockout time and duplicate starts. |
| 9 · Offline now, CLI slice | Wire UTC `[since, until)` via `profile_cmd.py` to `profile_stats.ask_measurements`/`aggregate_profile`. Reuse `input_per_usable`, add p50/p90. Later add prompt bytes, task key, ag thinking and validated deduplicated tool counts. | Boundary once, binding exclusion, missing vs zero, truncation and duplicate events. Cover stats renderer, budgets, adapter telemetry and replay. Measure §6 outcomes and coverage. |
| 10 · After .6, separate quota | `tools/cli_option_probe.py` tests one eligible option at a time via `launch_option_cohorts`, starting with existing cc/cx probe flags. | Pin argv/env, eligibility and fresh/resumed canaries. Compare input/cache/denials/acceptance/continuity at equal work. Smaller stdout proves a display saving. |

## 4. Orchestration friction

§3 supplies the fix guides and tests.

| Incident and class | Prevention and expected saving |
|---|---|
| C1 · Brief construction | Seat-specific briefs now, generated preamble/evidence check via rank 2. Two evidence-free asks. |
| C2 · CLI usage | Rank 5 guide/parse fixes for two invalid classes and earlier missing peer. Saves dispatch repairs. |
| C3 · Provider sandbox | Rank 2 trusted `-w` and legal commands preflight. Keep inputs in grant and expose known denials. Avoid replacement streams after `python -c` or out-of-root denials. |
| C4 · Capacity/quota | Rank 8 screens host/pool and traces startup (100% CPU, 3.5 GB free). Reconcile third-party mid-review quota uncertainty. Avoid tested startup failures. |
| C5 · Hosted capacity/quota | Rank 6 watcher plus bounded/paginated release tooling. Observed 5,000/h exhaustion. Measure before choosing any low-budget threshold. |
| C6 · Lead shell tooling | File writer or quoted heredoc, rank 5 file joining. Avoid corrupt backslashes and reruns. |
| C7 · Process/worktree | Rank 3 frozen checkout. Saves the observed 13-minute rerun. |
| C8 · Lead shell tooling | Rank 4 separate channels, batch/receipt and exact fetch. Two parser failures. |
| C9 · Review method | Rank 1 sibling sweep. Up to three avoidable rounds in this case. |
| C10 · CLI usage | Rank 5 help shows repeated `--expect-paths PATH`; rank 7 writable batch list. Pin three valid flags, bare extras rc 2 and stderr error. One dispatch repair. |

## 5. Session strategy

**Measured.** cx D in thousands: input 6,424 → 8,215 → 13,901, cached 6,289 → 8,027 → 13,468, output 42 → 51 → 63. ag I cached 2,431k and 1,958k separately, then 2,792k → 5,406k. ag B cached 1,575k → 4,750k. cx input includes cached reads, ag excludes them. Turn totals sum work across calls.

Lead ran ~10h with one compaction. Of ~400k context, 315.9k messages (79%), ~40k fixed (including 9.2k unused MCP and 7.5k skills), 11.6k free and 33k compaction buffer. Active ~355k was mostly cache-eligible. Checkpoint and restart at the next safe boundary.

### Orchestrator

- **Intake.** Keep raw replies/transcripts, CI logs, full diffs, test tails and plan JSON in records/artifacts. Read a text plan at dispatch, rank 4 receipts and specific blockers/hunks. Test a last-line objection and mixed failure. Track displayed bytes and message growth.
- **Lifecycle.** In [collaboration handoff](../collaboration.md), checkpoint at stage boundaries or before an expected result exceeds free context. Clear after verified checkpoint, restart for a different launch preset, compact mid-step when re-entry costs more. Pilot unused MCP/skill removal. Track fixed/peak context, compactions, re-entry time and needed tools.
- **Re-entry.** Read NOW and private ledger (goal, grants, base/frozen SHA, lane/batch/task/stream IDs, run/attempt, locators, objections, decisions, outstanding effects, next action). Reconcile exact run/draft, batch result, stream health and `diag running` liveness. Test dispatch/draft interruption against durable receipts before retry. Track rereads and duplicate effects.

### Peers

- **Resume** same objective, effective binding, store, workspace and authority for implementation, small clarification or focused confirmation with the objector. Sync uses work binding. **Fresh** one-shots for independent first review/vote/lookup, binding/grant changes, contradictory briefs or mechanical work after deep reasoning. Validate before launch and keep one writer per worktree.
- Check health each time. OK permits delta, DRIFTED needs committed/dirty verification, HEAVY prompts handoff or `--allow-heavy`, TAINTED/uncertain requires reconciliation. Inspect at the second fix round. Update [configuration hierarchy](../config-hierarchy.md) for `ask._refuse_heavy_resume` (default 12 resumed asks, enforced). `stream_health`/`session_receipts.py` show advisory idle age and validated cc/ag context with cx null. Test threshold, override, missing context and advice across ask/resume/batch. Neon’s pilot signals are 2–3 turns, 5M turn input, 120k last call, and idle 5–10 vs 15–30 min. TTL is unknown.
- **Handoff.** Lead verifies local ≤2 KB `stream_health`/`health_line` and `workspace_changes.inspect_paths` projection. Include goal, grant/binding, accepted facts, SHA pair, committed/dirty paths with omissions, open findings, test attempts, IDs and next action. Pass via query file. Pin dirty unchanged HEAD, missing baseline, stale attempt, legacy and path cap across direct/batch with zero provider calls. Track idle, cache, total input/time through acceptance, orientation and reopens. Preserve pointers for missing facts.

## 6. Token checks in the workflow

| Placement | Owner and check | Failure action |
|---|---|---|
| Before, issue intake | Lead freezes comparable scope, binding/class/effort/mode, whole-task budget including retries and baseline snapshot. | Record missing data and task mix. |
| Each PR and candidate | CI pins deterministic failure visibility, known defect recall, launch options and promised caps (guide ≤1600 B, bounded receipt overhead ≤1 KB once specified). Large valid plans keep warnings. | Gate blocks merge on failure. |
| After, close and next intake | Lead compares ordinary stored asks in disjoint UTC `[since, until)` windows. Owner sets thresholds/trade-offs. | <20 comparable finished tasks or <80% token coverage in either window → inconclusive. Inspect case mix/outliers. Reproduced loss → issue, frozen fixture, CI pin, release and remeasure. |

Measure input per usable and per accepted task including retries/reviews, p50/p90 input, output, cache share, p50 wall time, token coverage, pool points per usable where observable, rounds and reopens. Report accepted/adjudicated and adjudicated/finished, with `usable_pct` as an upper bound. Track lead bytes/polls separately. Astra’s later warning is >25% input per usable or >5 pp acceptance loss. Neon proposes >20% input per accepted/usable, >40% output, >10 pp cache/coverage loss or >5 pp acceptance/usable loss. Advisory only.

Start with one `profile stats --class review --json` baseline plus lead bytes/rounds through acceptance. Add windows and p50/p90 from stored data, zero live quota or migration. [Feedback loop](../feedback-loop.md)

## 7. Remaining disagreements

| Choice | Positions and settling test |
|---|---|
| Reply sinks | Astra retrieval first, Neon adds `--reply-file`/`--out-dir`. Compare steps, displayed bytes and parse failures on a 50 KB trailing OBJECT with warnings. Pin sink traversal and exact UTF-8 if piloted. |
| ag startup | Astra chooses after reproduction. Neon proposes 24h size/mtime cache, one retry and skipping busy-CPU backoff. Replay load, changed binary and true probe failure across ask/batch. Compare false holds and duplicate starts. |
| Sessions | Astra uses checkpoint/headroom. Neon adds stage/50–60% clears, lean preset and earlier peer advisories. Compare peak context, missed IDs and matched total cost/time at equal acceptance. |
| Rank and bundling | Neon ranks waiting fourth, metrics seventh, evidence tenth, and defers flag probes. Astra puts receipt/file inputs fourth/fifth and keeps probes tenth. Compare accepted-task savings. Classify the CLI bundle and test path overlap before any scheduling change to isolated .7. |
| Empirical warnings | Replay Neon’s broader and Astra’s narrower §6 rules on matched and low-coverage windows. Compare true and false alerts. |
| Shards | Astra starts with seven. Neon expects uncached seven serial shards to miss eight minutes (~44 min serial cell work plus setup/merge). Compare cached A/B as in §2. If neither passes, obtain a measured owner re-baseline. |
