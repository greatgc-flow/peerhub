# Delivery decisions · 6 December 2026

## Current delivery order — 8 December 2026

This is the active implementation sequence for the [current intake](01-requirements.md#current-residual-intake--8-december-2026). Earlier Phase B/C/D schedules below are historical capacity assumptions, not a current quota allocation. This delivery updates **documentation only** on `docs/residual-pre-tdd-20261208`; runtime changes, issue closure, live qualification and release remain future work under their existing gates.

### Dependency and ownership plan

| Slice | First action / implementation boundary | Prerequisite | Single file owner and integration gate |
|---|---|---|---|
| W0 · Evidence and claims | Finish current intake, source/candidate comparison, permission limitation wording and design review | Frozen main and all issue comments | Documentation lead; RT52; ≥90 design score and no hard blocker |
| W1a · cc immediate fix | Rework existing #786 to keep Python writable-only; resolve unrecorded gh/mode exceptions | Exact-head re-review; no catalog required for the narrow correction | Adapter owner: `cc.py`, its tests/docs; RT01–RT02; fresh safety review and green exact-head CI |
| W1b · ag enforcement proof | Prove a qualified per-command boundary, path containment/effect limits and existing denial corpus | W0; versioned runtime interface available | Grant owner: `command_grants.py` if added, broker, `ag.py`, grant tests; RT03–RT07. If no enforceable route, keep strict classes unavailable and report that feasibility limit |
| W1c · Catalog | Implement schema/overrides/parity/denial only over qualified semantics | W1b interface frozen; W1a mode contract preserved | Same policy owner; adapters consume its public interface; RT08–RT10; no competing hard-coded new source |
| W2a · Run inbox candidate | Refresh #783, fix reported manifest/effect proof failures, freeze scoped run-reader and bridge invocation interface | Current main and independent review findings | Worker owner: `run_worker.py`, `run_cmd.py`, run tests; RT11/RT15. Keep stage 2a distinguishable from a functioning provider launcher |
| W2b · Production worker | Wire actual provider launch through existing ask/bridge, process identity and reconciliation | W2a interface; existing host pact semantics | Same worker owner; RT12–RT14; Windows supervised-lifetime proof gates operational default |
| W3 · Follow-up product | Extend main helper with revision/receipt/migration plus joint queue/bridge transaction; wire CLI and direct-ask settlement | W2a contracts; W2b for detached end-to-end delivery | Queue owner: queue SQL, `followup_cmd.py`, integration tests. Only bridge integrator edits shared `ask.py`/claim/settlement seams; RT16–RT23 |
| W4 · Result reader | Adapt #782 to E1 supported reader, fix known Pyright errors, reuse verified-response proof | W2a run-ID contract; prompt/reply subset may precede W2b | Result owner: `job_views.py`, result tests; RT24–RT25; no guessed schema or duplicated bridge validation |
| W5 · Monitor | Execute existing design-08 A/B/C/D/E/F sequence; preserve source facts and released compatibility | W0; A/B/C ordering is local to design 08 | Owners exactly as [design 08](08-monitor-tui.md#work-packages-and-gates); RT26–RT28 and its 50 cases. H host capture remains post-release, as already decided. Status after #793: A and B done, C partial (tests 1–5 done), D, E and F open; see [status on main](08-monitor-tui.md#status-on-main-2026-12-08-after-793--w5) |
| W6 · Windows/research | Keep shipped safeguards; reproduce remaining child-tempfile case; separate capability/fallback facts | Approved target host for native operation; W1 interfaces if changing grants | cx/capability owner: `cx.py`, relevant runtime/scratch/briefs, tests; RT29–RT32; no global ACL/sandbox change |
| W7 · Qualification/measurement | Four 3P cells, refusal trace, model/effort evaluation, matched local scheduling | Exact grant versions, real admission and applicable live authorization; measurement cohorts available | Evidence operator/scorer, no source ownership overlap; RT33–RT42. Never run benchmark load concurrently with its matched measurement window |
| W8 · Lane integration | Safe worktree setup, role/grant brief, run/result/inbox and PR observation | W2b/W3/W4; E8/E9 code; activated E10 pact | Lane owner: `lane_cmd.py`, lane tests/playbook; RT43–RT45. No new implicit push/merge authority |
| W9 · Conditional consumer work | G3 trusted rollout or #506 scope-reduced producer/receiver qualification | Named consumer/operator; ACT gates for activity | Existing package owners; RT46–RT51. Zero automatic implementation allocation until trigger is met |

No reviewer edits an implementation file. A shared-file reservation is released after integration or hand-back, not after a passing unit test. The integrator owns `cli/app.py`, generated help/command inventory, recovery registry, product requirements, architecture/exit-gate registries and shared bridge seams; serialize those edits across W2/W3/W4/W8. Worktrees/branches start from a refreshed, recorded main SHA and never overwrite another active branch. This design branch does not replace #782/#783/#786; it supplies their missing contracts and remaining gates.

```mermaid
flowchart TD
    A["W0: reviewed requirements"] --> B["W1: enforced grants"]
    A --> C["W2: run contract and worker"]
    A --> D["W5: monitor packages"]
    C --> E["W3 and W4: queue and result"]
    E --> F["W8: lane integration"]
    B --> G["Required grant qualification"]
    G --> F
```

The diagram shows the main dependencies; its qualification edge covers only grants actually required by the chosen W8 binding. W7's model/scheduling experiments and W9 do not block W8, offline queue or monitor development. W1b feasibility comes before catalog implementation because an advisory tokenizer is not a security boundary. W2b host qualification gates default detached operation; it does not prevent deterministic storage/CLI development. Design-08 host capture has its own previously accepted post-release timing and is not conflated with E1's pre-activation host gate.

### Decisions, gates and facts still needed

| Item | Resolved plan decision | What remains to be observed before activation/closure |
|---|---|---|
| Queue transactions | Production queue state shares bridge writer transaction; run index is a reconciled projection | Actual file-backed race/crash outcomes and migration/compatibility pins |
| Revision semantics | CAS with preserved FIFO and original request identity; immutable enqueue anchor is separate from verified dispatch frontier | CLI contract/inventory and RT16–RT20 executed |
| Read-only cc | No pytest/Pyright by default; preserve #784 | If Q1/Q3/Q4 intentionally changes scope, record exact decision and compatibility consequence before implementation |
| GitHub permissions | Excluded from new default catalog; dedicated probe grants do not transfer | A dated, scoped owner exception and per-adapter conformance if normal asks gain gh |
| ag strict enforcement | Fixed qualified broker/hook or unavailable capability | Installed native enforcement and bypass/TOCTOU proof; unsupported route stays explicitly blocked |
| E1 default detached operation | Existing row-101 foreground fallback stays until supervised proof | Native Windows lead teardown/restart receipt and operator registration |
| Host pact | Existing E10 code is reused | Two owners accept shared path/caps/pause semantics; observed concurrent reservation results |
| #686 | Only four 3P cells remain; G complete | Measured headroom/readmission; the recorded 10 Dec 09:23 KST reset is not a guarantee; scoped live authorization |
| #676 | Close only the current operation/mode matrix with accepted exceptions | Dispositions for #784/#787–#789/#755 and #759 child-process case as well as #686 |
| Model/scheduling findings | Existing preregistered method, no ranking from saturated/unknown cells | Comparable raw evidence, uncertainty/measurement limits, no private benchmark material in public Git |
| Activity | Single-stream receiver-required scope and all five review findings | Named receiver and independent exact-head qualification; no receiver existence inferred from an old PR body |
| Real G3 rollout | Existing signing code and observational semantics retained | Named consumer and operator-owned trust root, with verified rollout receipt |

These are implementation/evidence gates, not requests to stop the authorized analysis task. Preparation, contract detail and offline checks proceed now. No operational live call, user-host mutation, merge or publication is performed by this documentation delivery.

### Definition of ready and definition of done

**Ready for an implementation slice:** its I/RUN/ACT requirement IDs and RT cases are named, a single writer owns every file, dependencies have a versioned interface, the allowed operations/environment are known and the red-first fixture can run without real provider quota. A genuine live/native question has a minimal separate reproducer and an explicit blocked status.

**Done for an implementation slice:** red or already-pinned baseline is recorded, source and relevant regression cases pass, generated artifacts/requirements/docs are coherent, `tools.ci_local pre-pr` reports every gate, current hosted Windows/Python checks are green, and required safety/data-loss review has no open blocking finding. A live/native/consumer item is done only with its own exact evidence. A failed or unavailable gate is not converted to “passed” by reducing the score denominator.

**Design delivery completion:** all 68 issue atoms, nine cross-package requirements and five ACT findings are traced; old closed work is reconciled; reviewers score ≥90 with no open hard blocker; docs checks and the scoped source baseline are recorded; branch and remote commit are verified. Preserve one concise NOW handoff. No auto-closing keywords are used for unresolved issues in the design PR.

### Historical delivery record starts below

The older phase decisions, provider seat choices, time/cost estimates and quota schedules retain their original context. They are not current capacity observations and do not authorize new calls or merges.

The owner funded 18 packages for 17.25–31 engineering lane-days. The [execution plan](05-execution-plan.md) is the operating document for lane briefs, ownership, batch gates, review, verification, quota and handoff. Deferred work has one trigger per entry in the [parked register](appendix-conditional.md).

## Critical path

Use the [forward/backward pass and resource-constrained schedule](05-execution-plan.md#schedule-and-resource-proof) for predecessors, float, merge order and completion forecast. B13 and B14 shipped in v0.31.0. The 8 December hold now gates execution of #605, #620 and #629 only ([Phase D](05-execution-plan.md#phase-d-execution-plan)).

## Owner decisions

| Open question | Default |
|---|---|
| Does an audit consumer require authenticated G3 evidence under #591? | Keep G3 observational and leave #591 open pending a named consumer. |
| Which additional installed seats may incur live qualification cost? | Use existing offline controls until the owner authorizes the binding and grant. |

## Decision log · round 21

- Owner decision, 2026-12-06. Execute Plan U with all implementation authored on X. Defer live qualification probes to [#686](https://github.com/greatgc-flow/peerhub/issues/686), removing their two starts and the B01a/probe slot.
- Drop lead-turn token cost, status-read matching, wake classification, automated restructure_trigger, parallelism scoring and pool-overlap classification. Manual review may reopen restructuring after two corroborated post-fix failures in 100 comparable asks.
- Drop token-payback scenarios and crossover estimates. No measured saving supports the conversion. Acceptance and the fresh/resume comparison are observe-only.
- Drop writer-window labels and the separate B26 predicate-cleanup project. Production moves require a recorded boundary cost.
- Close #588 item 1 for the current launcher. Keep the batch guide, terminal markers and scoped show. The parked register holds the independent-observer trigger.
- Consolidate B00/B31, B01a/B04 and the four characterization captures. Reduce B07 health reporting to one count. Keep B14 ref creation and the validator assertion. Park #620’s expected_before suggestion until a caller outside main-push needs the exception. The reduced package touches ref creation and validator assertions.
- Preserve the owner’s 8 December holds on #605, #620 and #629. All other deferred work has a single entry in the [parked register](appendix-conditional.md).

## Decision log · round 22

This is the Phase D revision of 7 December 2026, at `93cc9113` (v0.31.0), revised as r2 after the round 1 independent review (cc.fable, 59/100) and owner ledger rows 108–109, as r3 after round 2 (84/100), as r4 after round 3 (92/100), as r5 to add the owner's #720, and as r6 after a fresh round 5 review (88/100). It is laid out in the [intake](01-requirements.md#phase-d-intake--7-december-2026), [scores](02-analysis.md#phase-d-scoring), [packages](03-design.md#phase-d-packages) and [schedule](05-execution-plan.md#phase-d-execution-plan).

- **Funding.** D0–D5, D7, D8, D9a, D10 and D11 are funded: 26.0 likely service hours, 3.25 lane-days (PERT 3.64).
  - Critical path with an on-time kickoff (by 13:45 Monday): M1 → D9a, finishing Tue 12:45.
  - Critical path with a slipped kickoff, which is expected: D1 review → cap-held D9a probes → D9a, finishing kickoff + 7.0 h (Tue 16:00 for a Tuesday 09:00 start).
  - Band B serialized finish: Thu 10 Dec 09:45.
- **Dispositions.** 47 items: 12 included, 3 owner-gated, 22 close-candidates and 10 parked.
  - Holds are schedule constraints only (row 109): #605 is D9a, and #620 items 1 and 5 plus #629 item 3 are D10. All of these execute from M1.
  - #620 item 4 is parked under E6 (no duplicate dispatch recorded; score 4.0), not by the hold.

**Owner decisions.** The recommended option comes first. The lead applies the default without a reply, except where a fired trigger needs the owner's answer.

| Question | Default (recommended) | Alternative |
|---|---|---|
| Close the 22 close-candidates with evidence comments? | Yes, as D0 | Hold them for a second evidence review. |
| Live G cost for #686 (D9b): 2 starts, finishing the #691 ag cells (round 21 question, G grants only) | Authorize. It scores 13.4 under row 102. | Keep #686 open until the owner names the binding and grant. |
| #681 follow-up queue build, 2–6 lane-days, score 0.86 | Park it as B33. The design text stays in 03-design. | Fund the build now. |
| The B16 remediation trigger fired (#571: 1,023 s, and PR runs at 1,253, 1,189 and 966 s) | **Owner answer required.** The recommendation is to re-arm the trigger at two eligible overruns in one 20-run sample, since remediation scores 2.4. The register keeps the original trigger until then. | Fund remediation, 0.5–1 lane-day. |
| #591 authenticated G3 evidence | Keep the round 21 default and park it as B32. | Fund a signed capture now. |
| WE-#31 envsync entries for the second workspace | Offer them to that workspace's lead at the next pact contact (row 107). | Add them in this workspace now. |

**r2 changes** (round 1 required fixes):

| Fix | Change |
|---|---|
| 1 Held issues | #605 is now D9a and #620/#629 are D10, each with requirement rows, scores, analysis and design. M1 gates execution only. Line 7 no longer holds B13/B14. |
| 2 D1 → D4 | Dropped, since `release_flow.py` never calls `find_candidate_run`. The real edges are D1 → D10 (shared files) and D4 → D10 (release tape). The path and PERT were recomputed. |
| 3 Resource path | Leveled ES/EF/TF columns added. D5 starts at hour 0, D8 follows its verdict, D7 runs before D2, and the three-writer cap is derived from RAM. |
| 4 Memory hold | Bands A/B/C, a recovery rule, a wait-estimate rule and a serialized forecast added. |
| 5 Evidence | Registry citations by row ID. #585 is moot (PR #581 closed unmerged). WE-#31 is parked. WE-#24 is E1/E2/E3. #571 is partial. #562 cites all three findings. Node IDs are tied to the `dda02e70` release CI. |
| 6 #676 / #686 | #676 stays open as the umbrella. #686 is owner-gated D9b, scored under row 102. A new G disposition was added. |
| 7 Scoring | All 46 items have a score or a reason. V and R have anchors, and C = min(Ce, Cf). E has a floor. The funding line is now 3.0. |
| 8 D7 scope | Stale skip, the 150K/180K fallbacks, the handoff path and the envsync order added. |
| 9 Reservations | Test files, `docs/requirements.md`, `changelog.d`, D9a/D9b/D10 files and the C fallback budget added. |
| 10 Cost | Starts itemized by unit, the observed Phase C debit, reset times, row 108 rounds and G-7D debit added. |
| 11 Plan score | Parallelism dropped. Kickoff and owner-gate criteria added, with −1 per gap. The score is now 77. |
| 12 NOW.md | A reconciliation table was added to the intake, and five deferred entries were added to the register. |
| 13 B16 | The original trigger was restored, and the decision was moved to the owner. |
| Exclusions | The D6a ask and the parallelism criterion were dropped. The WE-#24 re-measurement is E3. #620 item 4 is excluded by score. |

**r3 changes** (round 2 required fixes):

| Fix | Change |
|---|---|
| 1 Kickoff-dependent path | Both regimes are given, with their critical paths, floats and finishes. The switch is at m = 3.25 (13:45 Monday). The slipped regime is the expected one. |
| 2 Band cap | V runs, reviewers and probes now count as processes. Band A is ≥ 12 GB for three peers plus one V. The witness was re-staggered to stay within the cap, and D9b runs after D9a's probes. |
| 3 RAM samples | Real sample times recorded (6.6 GB at 11:15). Band C is named as the current expectation. |
| 4 #620 item 4 | Parked under E6 with B14b's trigger. The funding line is defined independently, and C is snapped to 1.0, 0.7 or 0.5. All rows were rescored. |
| 5 Evidence | B10 removed from the register. #623 is E1. The `verify_required_cases` sentence is corrected, and nit 3 is recorded as checked. |
| 6 D9a | A named sentinel window with backup, restore and hashes, and no other ag ask until the restore. The restore is pinned by an evidence test. `AG_OBSERVED_METHOD` keeps `candidate_scan` intact, and the fallback covers `unverified` and `unknown`. `test_release_ci.py` is reserved to D1, then D10. |
| 7 PERT and cost | PERT is labeled per path, and merge bias is stated as ignored. The X debit uses the whole span: 0.12 pp per ask over 177 asks, so 0.25 is a 2× allowance. The two cc.fable rounds are booked as incurred, and cx.astra counts only rounds actually run. |
| 8 Plan score | Gaps re-applied: 23/30 (77). |
| Exclusion | The `verify_required_cases` removal was dropped from D10. |
| Trivial | X3 now runs D2 before D7. |

**r4 changes** (round 3 required fixes):

| Fix | Change |
|---|---|
| 1 D9a write | The sentinel write and the backup/restore are dropped. The probe quotes an existing distinctive line of `~/.gemini/GEMINI.md`, and the evidence keeps only a match boolean, so nothing outside the workspace is written. The test now pins that no global file text is stored. |
| 2 G rates | G is booked at the store-measured upper bounds: 5.7 pp of G-5H and 1.4 pp of G-7D per ask (0.53 pp of G-7D on average). The admission check uses 5.7 pp. |
| 3 Leveling | D4 moves to X3 at hour 0. The switch is now at 14:30 Monday. The on-time finish is fixed at Tue 12:45, and the slipped finish is K + 6.25 h. The one-for-one statement is corrected, and D9b sits on G, then X2, everywhere. |
| 4 Plan score | Rescored to 25/30 (83): critical path 5, quota 5, risk 3. Kickoff (3) and owner gate (4) need events, not edits. |
| Trivial | The README says r4. The on-time D10 optimistic value respects M1 (6.0 h). Three cc.fable rounds are booked as incurred. |

**r5 changes** (owner request #720):

| Area | Change |
|---|---|
| Requirements | #720 is added as TB-monitor-dashboard, I · D11. The intake now has 47 items. |
| Analysis | A data-source table gives every requested datum a provider, file and field, marked available, derivable or unavailable. The three unavailable parts are parked as B35–B37. The priority ranking follows decision value. D11 scores 9.6 and is funded as an owner request. |
| Design | D11 gets the read-model `system` group, a TOKENS strip, priority-ordered sections, an ASCII bar mockup and seven named tests. Its monitor-only file reservations conflict with no other unit, and it needs no registry row. |
| Schedule | D11 runs on X3 from hour 1.5. The slipped critical path becomes D1 → D10 plus the merge queue, at K + 6.75 h, with the switch at 14:00 Monday. The on-time finish stays Tue 12:45. Band B finishes Thu 09:45. |
| Cost | X rises to 18 starts and 4.5–5.4 pp. Funded work is 26.0 h, 3.25 lane-days. |
| Plan score | 24/30 (80). The critical-path criterion falls to 4, because the slipped P85 is 8.4 h. |

**r6 changes** (round 5 required fixes):

| Fix | Change |
|---|---|
| 1 Witness | G now starts nothing while X1–X3 are all busy, and D1's review takes the first G slot. With that, peer processes stay at three or fewer. The slipped finish is K + 7.0 h (Tue 16:00), with D9a critical behind the cap. The switch point is 13:45 Monday. Floats were recomputed, and PERT P85 is 8.2 h. |
| 2 Token sources | TOKENS comes from `profile_stats.ask_measurements` (mode, binding model, prompt, cache read/write) through `_usable_rows_cached` over the 24 h window. Fresh-in uses `mode == fresh`. The hit rate is defined per profile. The RECENT `R`/`F` mark and the per-stream activity rows are no longer cited as sources. |
| 3 Missing parts | Lead cache read/write, output and session-start tokens are added. Cache write is shown, and cc TTL is JSON only. An importance column was added. B35 and B36 are E4; B37 is E5. |
| 4 Order | RUNNING, then RECENT, then LEADS, then TOKENS. The text says how TOKENS differs from the usable line and from USAGE. |
| 5 Files | The reservation now names `monitor_legend.py`, `monitor_compact.py`, `monitor_groups.py`, `monitor_alert_view.py`, `profile_stats.py`, `lead_sessions.py` and the fixture JSONs. Decision: `system` joins `all` in JSON (additive; the schema stays at 2.0) and renders only when the height budget admits it. The Ce analog is #668. |
| 6 Mockup and tests | No `!` above the floor. Lines stay within 100 columns. POOLS is stated as unchanged. One-shot and `--json` frames take the 0.25 s CPU sample. The test uses `psutil.Error`. |
| 7 Plan score | D11 golden churn is added as a risk gap. The score is 23/30 (77). |

**r7 changes** (round 6 required fixes; the round 6 score was 94.5):

| Fix | Change |
|---|---|
| 1 Default screen | `system` joins `DEFAULT_GROUPS` as well as `GROUP_DESCRIPTIONS`, so plain `peerhub monitor` shows it. The flag is `--group`. A new test pins the default. |
| 2 Lead facts | Cache read/write and output are the latest turn's usage, not sums, because the reader keeps only the 256 KB tail. Session-start tokens come from a bounded 64 KB head read, with a test and a mockup cell. Per profile `uses` is window asks ÷ fresh asks. `cli/monitor_leads_view.py` is reserved. |
| 3 D3 duration | The D3 row states W 1.5, V 0.5 from 2.5, qualification 1.0 and CI + L 0.5. The cap count is unchanged. |
| 4 D11 effort | Re-checked: the lead facts are about 60 lines in cycle 2, so 2.5 / 3.5 / 8 stands. |
| 5 Cost rows | C/F lists five incurred cc.fable rounds (1–3, 5, 6). The 12:05 RAM sample (4.4 GB) is added. |
| 6 Leveling | For 2.5 < m < 3.25, D10 W yields to the first probe inside its float, so the probe is not cut off and the finish stays at max(K + 7.0, M1 + 3.75). |
| Trivial | The mockup is labeled rich style, hit reads 47/52 against 52 asks, and the slipped PERT row uses the D9a-path pessimistic (10.25 h) and names the 12.75 h D1 → D10 path. |

## Decision log · round 23

**Phase D completion (2026-12-07).** All funded Phase D packages (D1–D11, with D5→D8 closing #705) and `#726` (#736) merged on 2026-12-07 and shipped in v0.32.0 (PR #735); ledger rows 110–115 are recorded. See `NOW.md` for remaining open items (`#676`: `#722`, `#723`, `#686` 3P cells).

This is the r13 update on 7 December 2026 after PR #721 (#686 / D9b), PR #724 (#722 `cc` cells), the round 8–12 reviews (cx.astra: 83, 87, 86, 87, 89/100), the owner-directed scope cut and the passing of the `m = 3.5` cutoff.

- **D9b closed out (2 G starts incurred).** On agy 1.5.25 (`ag.standard`): 2026-12-06 rows in `ag-writable.json` and `ag-plan.json` were observed on peerhub 0.30.7, and the 2026-12-07 `scratch` and `gh_executable` reruns (PR #721) were on peerhub 0.31.0; `ag-writable` passed 7/7 (`scratch` via `python -m pytest test_probe_scratch.py`, `gh_executable` rc 0 with workspace `GH_CONFIG_DIR`) and `ag-plan` passed 6/7 (`scratch` `child_failed` errno 2, expected for read-only; `gh` rc 0). Every passing row names `ag.standard` (`gemini-4-hydrogen-low`). The 3P cells remain parked under E4 waiting for `3P-7D` (reset 10 Dec 09:23 KST), with grant-specific B01a restart and acceptance criteria in [the parked register](appendix-conditional.md).
- **r11 owner-directed exclusions & PR #724.** Ex-D13 (`cc` tool cells + `cx` read-only disposition) moved to `#722`; PR #724 merged `#722`'s `cc` cells (`cc` read-only 7/7, `cc` writable 7/7), so `#722` stays open only for the `cx` read-only scratch disposition and `ga`/`oa`/`ca` transport-limitation acceptance. Ex-D12 (deferred B06a `ag` wording + its round 23 owner question) moved to `#723`; `#620 item 4` (`B14b`) remains parked in `appendix-conditional.md` with its detailed Phase D design dropped. `#676` closes only when D3, `#722`, `#723` and the `#686` 3P cells have evidence.
- **Routing re-evaluation.** B27 (#698), B30 (#697), B03a (#700) and B06a (#701) already merged with X authors, so none is re-routed. For Phase D, D1–D11 stay on X: D1/D10/D2/D3/D4/D5/D7 are release, safety, cx-only, cc-only or cross-repo, and moving D11/D9a to G would contend with G's critical-path probe/review chain while X-7D (41%) needs only ~16% of headroom.
- **Updated totals.**
  - **Approved (11 packages: D0–D5, D7, D8, D9a, D10, D11):** 26.0 likely service hours (17.0 / 26.0 / 53.5 h = 3.25 lane-days; PERT 29.1 h = 3.64 lane-days), 18 X starts + 5 G starts + 0 `cc` starts (plus incurred: 4 `cx.astra` r8–r11 X starts, 2 D9b `ag.standard` G starts, 5 `ag.effort` r8–r12 G starts; balance date 7 Dec 2026 13:42 KST; 1 contingent `cc.deepthink` fallback).
  - **Plan score:** **23/30 (77, provisional) Band A** (Critical-path 4 provisional at 8.7 h D9a / 9.7 h D1→D10 per-path P85; Kickoff 2 with 3 open gaps including the New World pact "done" notice; Owner gates 5) and **23/30 (77) Band B** (Critical-path 3 at 22.8 h P85 / 16.75 h likely; Kickoff 3).

No open owner question remains in round 23 (the `ag-plan` scratch question moved to `#723`).

**r9 changes** (round 8 required fixes):

| Fix | Change |
|---|---|
| 1 D12 writer | Routed D12 to observed `ag.standard` (`gemini-4-hydrogen-low`), kept `05-contracts.md:23` no-transfer rule explicit, pinned `"scratch unavailable"` in `test_ag_plan_brief_states_scratch_unavailable`, and kept 3P wording conditional. |
| 2 Owner gate & count | Kept D12 designed and owner-gated; separated approved (11 packages, 26.0 h, 5 G starts) and held (D12, 2.0 h, 2 G starts) totals; fixed 12 vs 13 count; restored Owner gates to 4/5. |
| 3 Boundary witness | Moved cutoff with D12 to `m = 3.5` (13:30 Mon), added seat-by-seat boundary witness (`X2` and `X3` yields keep peers ≤ 3), and recomputed finish (`M1 + 3.75 = 7.25 h`) and floats. |
| 4 Band B & score | Showed D1/D4 CI + L overlapping before D10 (16.75 h approved / 17.75 h with D12), replaced stale 8.2 h with 9.3 h Band A P85, scored Band B separately (3/5), and recorded 13:18 9.1 GB `diag` reading. |
| 5 Parked scope | Added #686 3P grant-specific B01a restart/acceptance criteria to `appendix-conditional.md` (distinct from PONG), and kept #620 item 4 in `03-design.md` with a durable dispatch-marker test and `B14b` trigger. |

**r10 changes** (round 9 required fixes):

| Fix | Change |
|---|---|
| 1 D13 cc tool cells | Added scored package **D13** (`#676`, 1/2/4 h, score 16.8, admitted after C-7D reset 8 Dec 22:00 KST), reserved `cc-read-only.json` (7-step B01a + sentinel check) and `cc-writable.json` (narrow-rule remedy per `docs/adapters/cc.md` + 2-cell rerun, or owner-accepted limitation), routed probes via `cc` with X edit / G cross-family review, added peer × grant table with `ga`/`oa`/`ca` exclusion justification, and updated #676 closure condition. |
| 2 Boundary V serialization | Serialized the single local V slot in `m = 3.5` (`D2 V 3.25–3.75`, `D11 V 3.75–4.5`, `D12 V 4.5–5.0`, `D12 L 5.0–5.5`), updated D12 float (`1.75 h`), kept `m = 3.5` cutoff and `Tue 12:45` M1-wave finish, and added `13:26` `7.9 GB` `diag --plan` sample. |
| 3 Buffer, calendar & cost | Corrected slipped buffer to `7.0 h` (`14.75 - 7.75`), updated on-time calendar cutoff to `K ≤ 13:30 Mon` (`13:45` approved-only), booked incurred `cx.astra` r8 and r9 reviews (2 X starts) plus D13 starts (1 X, 1 G, 2 cc, 1 V), and reconciled Band B (`18.75 / 19.75 h`) and plan score (`23/30` Band A, `22/30` Band B). |
| 4 Provenance | Cited `peerhub 0.30.7` for 2026-12-06 rows in `ag-writable.json` and `ag-plan.json`, and `peerhub 0.31.0` for 2026-12-07 `scratch` and `gh_executable` reruns (PR #721), both on `agy 1.5.25`, `ag.standard`. |
| 5 #620 item 4 recovery | Kept B14b parked and added reconciliation and acceptance tests (`test_resume_reconciles_crash_before_dispatch`, `test_resume_reconciles_crash_after_dispatch_before_settlement`) for both crash windows. |

**r11 changes** (owner-directed scope cut + round 10 required fixes):

| Fix | Change |
|---|---|
| 1 Exclusions (Findings 1 & 2) | Excluded D13 → `#722`, D12 → `#723` (with the round 23 owner question), and dropped `#620 item 4` (`B14b`) detailed Phase D design (kept parked in `appendix-conditional.md` with r10 crash-window pointer). Kept the `#676` peer × grant table with `#722`, `#723`, `D3`, `D9b`, `#686`/E4, and `ga`/`oa`/`ca` transport limitations; updated `#676` closure to `D3` + `#722` + `#723` + `#686` 3P cells; removed D12/D13 file reservations. |
| 2 Schedule (Finding 3) | Releveled both `m = 3.5` (13:30 Mon) and `m = 0` witnesses `W→V→R/CI→L` with D2 V after D2 W (`3.25`), serialized single local V, and serialized single Lead L (`D4 L 2.5–3.0`, `D1 L 3.0–3.5`). Recomputed float, slipped finish (`K + 7.25 h`, Tue 16:15; buffer `5.5 h`), PERT (`8.3 h` D9a / `9.1 h` D1→D10), and Band B (`16.75 h`, Thu 09:45). |
| 3 Cost & score (Finding 4) | Updated pool totals to 11 packages (`17.0 / 26.0 / 53.5 h`, 18 X + 5 G + 0 `cc` funded + 8 V); reconciled Review load (`5/5`, 2 reviews matching Row 96); kept 0 funded `cc` starts (contingent `cc.deepthink` unmeasured); deducted both remaining kickoff gaps (`3/5`); restored Owner gates (`5/5`). Score: `24/30 (80) Band A`, `23/30 (77) Band B`. |
| 4 Traceability (Finding 5) | Cited dated `gh issue list --state open` snapshot (7 Dec 13:00 KST: 35 PeerHub, 11 `workspace-env`, PR #506) and recorded `#722` and `#723` as created during r11 under `#676`. |

**r12 changes** (round 11 required fixes + collapse to actual kickoff):

| Fix | Change |
|---|---|
| 1 Single actual schedule (Finding 1 & 3) | Replaced on-time/slipped/boundary regimes with one schedule from **K = Mon 7 Dec 15:00 KST** (`M1 = 2.0 h`, Tue 09:00 KST; X-7D resets Thu 10 Dec 17:47 KST), built from a forward pass and resource backward pass (≤ 3 peers post-pact, ≥ 8 GB/start, 1 V, 1 L, contiguous D3 qual). Fixed D5 (1.0 h), D8 (1.0 h), D2 (1.5 h) and D9a (3.75 h) durations consistently: finish `K + 7.25 h` (**Tue 8 Dec 14:15 KST**), D0 float `1.5 h`, all other funded units `0 h`. Recomputed Band A PERT (`8.7 h` D9a / `9.7 h` D1→D10 P85) and Band B (`16.75 h` likely / `22.8 h` P85), scored on the P85 rubric (`24/30` Band A, `23/30` Band B). |
| 2 D10 atomic delete (Finding 2) | Required atomic expected-SHA ref delete and added `::test_ref_moved_between_inspection_and_delete_survives`. |
| 3 D11 extension gates (Finding 4) | Reserved `tests/continuity/test_m2_m3_exit_gates.py` and `tests/communication/architecture/test_arch_extension_graph.py` to D11 and added classification and permitted-imports acceptance. |
| 4 Incurred ledger (Finding 5) | Booked incurred `cx.astra` r8–r11 (4 X starts) and `ag.effort` r8–r12 (5 G starts), dated 7 Dec 2026, with balance date **7 Dec 2026 13:42 KST** (`13.8 GB`, X 41%, C 17%, 3P 0%). |

**r13 changes** (round 12 required fixes + PR #724 merge):

| Fix | Change |
|---|---|
| 1 Calendar & critical path (Finding 1) | Set service hours to `09:00–18:00 KST` (`M1` fixed at `Tue 8 Dec 09:00 = 3.0 h`, quota resets fixed if K moves). Stated once that peer asks run unattended and may complete outside service hours (actual finish from the receipt) while the lead merges in service hours. Booked every live ask in one contiguous wall-clock interval (`D11 W` Mon 16:30–18:45, `D3 qual` Mon 18:00–19:00, `D7 W` Mon 19:00–20:30); recomputed finish (`K + 7.25` service h = **Tue 8 Dec 13:15 KST**), float (`D0` 1.5 h, all others 0 h) and PERT P85 calendars (`Tue 15:42` D1→D10, `Tue 14:42` M1→D9a, `Thu 10:48` Band B). |
| 2 RAM admission & Band A score (Finding 2) | Removed the 7.5 GB Band B exception: every new peer start requires ≥ 8 GB free (Band B `8–12 GB`, Band C `< 8 GB`; `13:26` `7.9 GB` marked Band C). Kept the two-sample promotion rule and counted the open New World pact "done" notice as a third Band A kickoff gap (`Kickoff feasibility` `2` Band A / `3` Band B). |
| 3 D11 golden acceptance (Finding 3) | Replaced order-only golden review with pinned intended additions (line-1 version, `SYSTEM`, `TOKENS`), byte-identical unrelated rows, and negative test `test_golden_rejects_unrelated_pools_change`. |
| 4 Funding ranks (Finding 4) | Regenerated consecutive, consistent tie ranks (`1, 1, 3, 4, 5, 6, 6, 8, 9, 9, 9, 12, 13`) from surviving scores; funding decisions unchanged. |
| 5 P85 confidence & PR #724 (Finding 5 + status) | Marked Band A per-path P85 and total score provisional (`23/30 (77, provisional) Band A · 23/30 (77) Band B`), naming joint two-path + resource-wait simulation as the replacement. Updated `#676`/`#722` and the parity matrix for merged PR #724 (`cc` read-only 7/7, `cc` writable 7/7; `#722` open only for `cx` read-only scratch and `ga`/`oa`/`ca` transport acceptance). |
