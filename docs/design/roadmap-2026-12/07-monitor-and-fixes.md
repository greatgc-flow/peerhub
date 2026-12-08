# Phase E · monitor, empty lanes and release close-out

**8 December status:** M1/M2/M3a/M3b and R1 foundations have shipped through the v0.34.0 cycle; later fixes also exist on main. Their presence does not implement [design 08](08-monitor-tui.md), which owns current ordering, liveness, navigation, scoped paging and AI diag contracts. Follow the [current source gap table](02-analysis.md#current-source-and-document-gaps--8-december-2026) and E19 for the remaining Windows/research incident; older screenshots and layout reservations below are historical inputs. R2 belongs to workspace-env; its external hook implementation/host activation was not verified by this PeerHub-only audit and is not asserted shipped here.

7 December 2026 · companion to [Phase E](06-phase-e.md). A lead deciding whether to start or resume work needs four readings together: actionable problems, remaining quota, host headroom and the remaining context of the actual sessions. A human gets them on the first screen. An agent gets the same evidence in one read-only JSON response. Keep the existing block bars, pool ordering, evidence rules and watch refresh policy.

## Current screen, in reading order

The full-dashboard fixture below is the reference for order. The scoped compact fixture puts POOLS before ALERTS when SYSTEM is absent. A line can wrap or disappear with group selection, encoding, width and height. Compact and expanded frames share the header. [Monitor guide](../../monitor.md) · [frame fixtures](../../../tests/communication/fixtures/monitor/frames.json) · [section order](../../../peerhub/cli/monitor_legend.py)

| Line or repeating block today | Question answered | Destination |
|---|---|---|
| 1. Verdict, first alerts and remainder, running and lead counts, minimum weekly pool, version/time or RAM fallback as space allows | Does anything need me now? | ATTN control and first finding. WORK, SESSIONS and POOLS own their counts. |
| 2. Title, UTC snapshot, DB source, quota age, Guide. Watch adds heartbeat, refresh/retry or token-stop status | Which store and how current is this frame? | Two-line header, with a selectable DB source on line 2 even at 40 columns. |
| 3. Conditional DB path, source or override/read warning. Expanded always prints the location | Which database did I actually read? | DB detail holds the path, source, overrides and store read warnings. Flag read failures on line 1. |
| Subsequent conditional header lines: policy/billing, hidden fields, stale or missing quota, per-peer timeout/load and next refresh command | Can I trust the readings and what can I do? | ATTN detail holds policy/billing, hidden-field notices, stale/missing quota, peer timeout/load and refresh commands. Summarize stop/partial on line 1. Exactly two header lines in every state. |
| ALERTS heading and one or more lines per finding with code, subject, age, severity and action | What failed? | Expand line 1 for the existing alert rows. Today a burst repeats the verdict and moves POOLS down. |
| POOLS count and headings, one row per parent/child, overflow, reset credits, weekly gap, one or more lines of legend | Which pool/profile should I use, and why? | Keep measured rows and bars. Open POOLS for columns, credits, comparison and evidence. Select its help control for the legend. |
| SYSTEM RAM free/total and CPU busy with threshold bars, disk free/total on a continuation | Will another lane fit? | Host strip and per-device GPU readings. |
| RUNNING counts by peer, rows with ID, elapsed, flag, binding, lead, stream and open command. Expanded adds lease, liveness, start, tokens and short ask | Which invocation is live or overdue? | Work list and selected invocation. |
| RECENT outcome and time, binding, generation/reuse, usage/context and redacted hand-back | What finished and where is the result? | Work history and result locator. |
| LEADS count, read coverage, per-lead state, last activity, context and runs. Expanded adds exact counts/window, growth, process, model and conversation detail | Who is driving the work, and can their context last? | Move per-session rows above work history. |
| TOKENS window and per-profile in/out, cache read/write/hits, uses and fresh-in | What does this profile cost over time? | Usage detail. |
| Expanded QUOTA and ACCOUNTS, PEERS, EXECUTION, SESSIONS, USAGE, CONTEXT, optional RUNTIME/STORE | What supports the decision? | Retain scoped detail tables and existing inspection commands. Group them under their owning facts below. |
| Coverage, omitted counts/columns, explanatory legends and Guide fallback | What was hidden, sampled or unreadable? | Local counts, detail coverage and Guide. Remove the inline pool legend in both layouts. |

Lead occupancy already appears late in long frames. Peer SESSIONS/CONTEXT are sampled and usually require expansion. Even an expanded frame can exhaust its row budget earlier. Moving the rows solves visibility. It takes separate evidence work to fill unknown measurements.

## Target screen

Illustrative ASCII frames. Brackets identify selectable controls here. Rich terminals keep the current coloured bars, ticks and child glyphs. A detail occupies the area below its control or a scrollable detail pane. The table rows freed by closing it return immediately.

Wide, collapsed (100 columns)

```text
[> ATTN 2]  caller gone +1                                                             14:02Z
PeerHub Monitor  [DB:env]   quota age 3m   next refresh 30s                          Guide
POOLS 2 [?]         STATE                              LEFT     PACE(pp)   MARGIN    EXH/RESET
 cc C-7D            ok        ########|####.......      63%       -8        +1d       3d/2d
    `- C-5H         ok        ======--------------      30%        ?          ?        ?/4h
SYSTEM  RAM 18/32G free [######|....]   CPU 33% [###.......]   DISK 260/1900G free
 GPU 0  72%  [#######...]   VRAM 8/12 GiB       GPU 1  10%  [#.........]   VRAM 2/16 GiB
SESSIONS [Tokens]        STATE       CONTEXT used/limit        AGE       MODEL
 lead docs-site          busy        [####.] 160k/200k est     15s       model-a
 peer cc review          resumed     [##...]  80k/200k est      2m       model-a
 peer ag build           running      34k/128k catalog         20s       model-b
WORK   2 running   1 recent   [Inbox 1]
 run  r17   build    3m
 run  r18   review   1m      review lease
 done r15   docs             [Result]
```

Wide, expanded (select ATTN, then select a row for its action)

```text
[v ATTN 2]  caller gone +1                                                             14:02Z
PeerHub Monitor  [DB:env]   quota age 3m                                              Guide
 high   a2   caller gone    review     5m     inspect the running ask
 high   a3   pool out       cx X-5H    1m     inspect pool reset
POOLS 2 [?]         STATE                              LEFT     PACE(pp)   MARGIN    EXH/RESET
 cc C-7D            ok        ########|####.......      63%       -8        +1d       3d/2d
 ...
```

Narrow, collapsed (40 columns)

```text
[> ATTN 2] caller gone +1
PeerHub  [DB:env]  14:02Z  quota 3m
POOLS 2 [?]
 cc C-7D       ########|####.....  63%
    `- C-5H    ======------------  30%
RAM 18/32G free   CPU 33%   DISK >
GPU0 72%  8/12GiB   GPU1 10%  2/16GiB
SESSIONS [Tokens] CTX used/limit
 lead docs-site   160k/200k est
 peer cc review    80k/200k est
 peer ag build     34k/128k catalog
WORK 2 running   [Inbox 1]
 run  r17   build    3m
 run  r18   review   1m
```

Narrow, expanded (select DB on line 2)

```text
[> ATTN 2] caller gone +1
PeerHub  [DB:env]  14:02Z  quota 3m
Store from PEERHUB_DB
 D:/work/example/.peerhub/store.db
 Read OK   schema 7   [Close]
POOLS 2 [?]
 cc C-7D       ########|####.....  63%
 ...
```

Select `[?]` for the existing state, pace, tick, gap and margin explanations. It opens a dismissible help pane at either width. Never allocate legend rows while fitting a dashboard, including `--expand`. Keep POOLS' current width-drop order and bar budget. Give active lead and peer rows a height reservation before extra pool rows or history. Drop static columns first. Preserve the session label and used/limit pair together. Count hidden rows per group and let selection scroll through every row, including GPUs. On very short screens keep both header controls and a scrollable body. Partial reads and unknown values remain visible in plain text.

### Information inventory

Each fact has one owner. The verdict, group counts and links are summaries or references to those owners. Screen width, clipping and focus never filter the machine response.

| Operational question | Owner and default reading | Detail / machine source |
|---|---|---|
| What needs intervention? | Alerts verdict, count, highest severity, missing sources | All findings, ages, reasons, recovery commands and source coverage from `alerts` / `alert_sources` |
| Where and when am I looking? | Header, UTC, store source, refresh state | DB control for resolved path, selection/override, schema, size, errors and timestamps. Guide for help. |
| Which provider capacity can I spend? | POOLS hierarchy, state, bars and remaining | Capacity, quota and peer facts: pace, margin, reset, age, dependencies, profile routing, plan/login, credits, drift, billing and refresh action. Preserve `quota_read_model.pool_states` and projection semantics. |
| Can the host start more work? | SYSTEM CPU, free/total RAM and disk, GPU utilization and used/total VRAM per device | System readings with sample times, availability and units. E10 owns the pact, reservation and admission reason. GPU is observational. |
| Which conversation can I continue? | SESSIONS, role, identity, state and used/limit per lead and peer | Binding/model/effort, last activity, context basis/age, lead liveness/growth and running count, peer generation/uses/resumability, session health and inspection locator when known |
| What is running or finished, and what must the lead do? | WORK running, recent, unread/held counts | Activity and EXECUTION own invocation ID, owner, lease, latency, delivery certainty, result/next action. E1 owns unread state, E2 queued follow-ups, E3 the verified hand-back. |
| What did work cost? | Usage detail | TOKENS per profile and USAGE per session/turn, cache and sampling coverage. Select [Tokens] on the default SESSIONS heading. |
| How complete is a particular answer? | Badge/count at the owning group | Existing coverage, selected groups, caps, errors, omitted rows and runtime provenance. Distinguish viewport omission from unread evidence. |

## Packages

Implementation reservations below supplement the [Phase E packages, tests and owned files](06-phase-e.md#packages). Give each behavior PR a requirement pin and changelog fragment. Update affected help, guide, frame or JSON fixtures with the package that changes their contract. Serialize shared fixture and CLI registration edits. Use existing modules where possible. Register any new extension module in both architecture and continuity gates.

### M1 · Session evidence shared by both readers

**Lane** · P1 · cx writer, independent review of receipt validation and caller scope.

**Decision.** Build one public session projection from the activity lead reader and the validated retained-session sample already used for sessions, usage and context. Identify a lead by its scoped lead key and a peer by workspace, stream, handle and generation. Resolve known active sessions first, including an exact scoped lookup when the ordinary 100-row sample misses a running stream. Keep a visible placeholder for every known session with missing evidence. Page the remainder on demand by stable identity within the same scope, with total, returned and partial counts. A lead entry without a registered session says so. Never infer a session from display name or reuse an earlier generation's context.

| Provider and existing evidence | Reading and failure behavior |
|---|---|
| Claude Code lead · `lead_sessions.py` checks registered session/PID evidence, tails the matching project session JSONL and reads the local model catalog | Use the latest eligible main-chain assistant input plus cache-read and cache-creation inputs and the matching model's max input. Label the estimate and timestamp. Preserve a known numerator with unknown window, growth only across comparable calls. Keep bounded, confined reads, process-identity checks and partial/unreadable counts. |
| Claude Code peer · adapter event parser, `session_receipts.py`, `monitor_sessions.public_telemetry` | The validated v3 `cc.stream.context` receipt binds the last main-chain estimate and reported window to handle, generation and configured binding. Surface both counts and estimate age even while a later ask is running. |
| Codex · `caller.py` registers the lead's `CODEX_THREAD_ID` with its host, namespace and Codex home fingerprint. `adapters/event_parser.py` captures `thread.started.thread_id` for peers. | `lead_sessions.py` reads the bound `CODEX_HOME/state_5.sqlite` (default `~/.codex/state_5.sqlite`). For peers, `monitor_queries.py` reads the same scoped `bridge_session_history.vendor_session_id` mapping used in `bridge_sessions.py`, with the home fingerprint captured by the adapter. Look up the exact ID in `threads.id` → `rollout_path`, return `thread_index_schema` for an unrecognized table schema and confine paths to `sessions/YYYY/MM/DD/rollout-…-<thread-id>.jsonl`. Verify `session_meta.payload.id` and the turn/model in a bounded read. In the latest eligible `event_msg` with `payload.type=token_count`, pair `payload.info.last_token_usage.input_tokens` with `payload.info.model_context_window`. Label as last-call input. Exclude cumulative usage. |
| agy · `ag.stream.last_call` and a local catalog export | Pair validated last-call input with the provider's effective window for that call. If absent, read a local export at `~/.gemini/antigravity-cli/cache/model-catalog.json`. The JSON format is `catalog.config.models[]`, with an exact `id` and positive `runtime.max_input_tokens`. The installed agy catalog export and a positive capture from it remain to be verified. Label the denominator `reported` or `catalog` in human detail and JSON, and mark catalog limits on the frame. A catalog miss keeps the numerator and an unknown limit. A missing lead source, older receipt, missing step or mismatched binding keeps its own unknown row. |

Share numeric context evidence even on the JSON path (today lead merging receives `context_evidence=human`). Preserve text redaction and text-off. Store no raw transcript, command output or provider session credential in the projection. Reject negative/nonfinite values, zero windows and impossible percentages. Keep actual zero, unknown, last-call input and stale estimates distinct. Show exact counts in detail and JSON.

**Tests** · Pin public rows for two leads and two peer generations, cc cached input counted once, ag reported-window precedence, catalog hit/miss and binding mismatch, unreadable lead, missing and zero counts, active session outside the sample, paging and foreign caller. Gate M1 on a redacted positive rollout capture yielding the exact pair for a registered cx lead and peer, with a different thread present. Permit cx `?/?` only for a fixture-pinned reason: missing/ambiguous registration, inaccessible rollout, thread/turn/model mismatch, invalid or absent sample (including cumulative-only), or compaction without a newer sample. Preserve valid input if only the window is missing. Golden numeric JSON with text off must agree with human session detail.

**Owned files** · `peerhub/extensions/{caller,lead_sessions,monitor_activity,monitor_sessions,monitor_queries,monitor_read_model}.py` (`lead_sessions.py` owns the bounded rollout reader). `bridge_sessions.py` is read-only reference for the retained mapping. Evidence-specific changes in `session_receipts.py` and adapters require fixtures. Extend `test_monitor_context_coherence.py`, `test_monitor_sampling_394_store.py` and lead/session receipt tests.

### M2 · GPU and VRAM in the system group

**Lane** · P1 · independent of M1, Windows fixture and host acceptance.

**Decision.** Extend `monitor_system.system_group` after the store read transaction. Resolve the installed NVIDIA utility on Windows through a trusted executable path. Invoke once for all cards, with `subprocess.CREATE_NO_WINDOW`, argv only, no shell or new dependency:

```text
nvidia-smi --query-gpu=index,name,utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits
```

Parse CSV with the standard library. Key by device index within a sample, sort numerically, sanitize names and validate percentage and MiB fields independently. Display GiB by dividing MiB by 1024. Parse the literal WDDM field `[N/A]` as unknown. Accept zero load and retain other valid devices/fields on partial failure. No supported utility/device, permission failure, invalid output or timeout gets an explicit reason and `n/a`. A missing utility means inventory unavailable, which cannot establish zero installed GPUs.

Use a two-second subprocess deadline, reap the child on timeout and cap captured output. In continuous watch keep one in-flight local sample and a five-second monotonic cache per host process. Clock ticks reuse it. Retry failures after 30 seconds. While refreshing, label the last observation with its age. After a failed refresh expose current values as unavailable and retain the old timestamp only as last-good evidence. Snapshot and opted-in diag may wait once up to the deadline; repeated short-lived commands need no shared cache file. Read only when system data is requested. Keep CPU/RAM/disk available on every failure.

**Tests** · Fake executable/clock for two cards, reordered indices, partial WDDM fields, zero, malformed CSV, missing utility, access denial, timeout/reap and cache/retry across ticks. Pin no-GPU and two-card system JSON plus narrow/wide rendering. Compare one Windows host reading with the utility at acceptance.

**Owned files** · `peerhub/extensions/monitor_system.py`, `peerhub/cli/monitor_system_view.py`, watch sampling in `peerhub/cli/monitor.py`, `test_monitor_system.py` and system fixtures.

### M3a · Static layout, JSON and goldens

**Lane** · P1 · renderer and CLI owner. Merge M2 first in `monitor.py` and `monitor_system_view.py`, then M3a, then M3b.

Preserve plain ASCII/cp949, frame budgets and OSC 8 cell widths. Fit exactly two physical header lines in every frame, including expanded, stopped, stale and partial states. Line 1 reserves ATTN and status. Line 2 reserves DB. Clip optional fields before wrapping. Render the detail destinations in the current-screen table below the header. Remove ALERTS from both `FRAME_SECTION_ORDER` and `SCOPED_SECTION_ORDER` in `monitor_legend.py`. Static `--expand` includes ATTN and DB details. Pool help uses a separate pane or Guide/explain. No dashboard frame contains legend text.

For `monitor --snapshot --json`, extend schema 2.0 additively. Under `groups.context.data` add `actors` (role, scoped ID, binding, state, used_tokens, limit_tokens, percent, basis, limit_source, observed_at, availability reason, activity and resume facts) alongside existing sessions. Under `groups.system.data` add `gpu_status`, `gpu_observed_at`, `gpu_reason` and `gpus[]` with index, name, utilization_pct, vram_used_mib and vram_total_mib. A partial device uses null per unknown field. Keep selection, coverage, full alerts, source status, store and existing keys. Supply a continuation for bounded session pages. Human expand/collapse, widget coordinates and width have no JSON meaning.

For `diag --plan --json`, retain plan gates, profile cards and filtering. Only with the new `--monitor` flag, attach a `monitor` member carrying the same public operational facts in the inventory, using the same projections and observation samples. Source actors and work from the selected work DB even when `--observation-db` supplies quota. Reuse the existing load reading for overlapping host fields. Default plan, pick and brief omit the member and skip the monitor read and GPU probe. Neither machine path invokes a provider or changes inbox state. The agent hook continues to block interactive monitor use.

**Tests** · At 40/80/100 columns pin exactly two header lines for every conditional warning alone and together, expanded and collapsed, with DB on line 2 and details in the named destination. Pin zero/partial alerts, unchanged bars, context before history, six-row viewport, cp949, redirected and rich frames, both section orders and absence of legend text in every frame. Compare snapshot and opted-in diag JSON on one frozen sample, including legacy keys, cross-store selection, paging and missing evidence. Pin default diag output and zero monitor probes.

**Owned files** · Frame composition and section renderers in `peerhub/cli/monitor*.py`, `diag_cmd.py`, `peerhub/extensions/diag_read_model.py`, guide/help, frame fixtures and layout/JSON tests.

### M3b · Focus and input

`_console.FrameOutput` paints stdout and restores output modes. Both watch loops in `cli/monitor.py` sleep until a deadline. Neither reads input today. For continuous interactive watch, replace the live loop's sleeps with a timed wait on the Windows console input handle (`WaitForSingleObject` until the next tick/activity deadline, then `ReadConsoleInputW` for queued records). Use cbreak/select on POSIX. Repaint from the cached frame on input and service refresh deadlines even under repeated keys. Save and restore input modes, cursor and alternate screen on every exit. Pipes, finite watch, snapshots and dumb terminals install no input handler.

**Acceptance gate** · With mouse disabled, Tab/Shift-Tab reaches ATTN, DB, POOLS help, Tokens, Guide, groups, rows and Result. Enter/Space opens the selected detail, arrows/Page Up/Down reach all entries including GPUs, Esc closes and returns focus, Ctrl-C exits. Guide and Result are in-app targets opening guide content and the selected result locator. Pin immediate repaint, stable focus across ticks/resize, query/tick budgets and cleanup after interruption or error. Keep all actions read-only.

Mouse is optional. When enabled, map a Windows mouse record or VT SGR click to the same action once, including Guide and Result. Recompute hit regions after fitting or resize and test those clicks against Enter. Preserve OSC 8 links on output without mouse capture and restore reporting on exit.

**Owned files** · `peerhub/_console.py`, `peerhub/cli/monitor.py`, focus/hit regions in frame renderers, live refresh and input tests.

### R1 · Host version and denied ag actions (#751 A/B, #746)

**Lane** · In flight. Release operator and ag adapter writer, independent safety review.

**Decision.** Publishing 0.33.0 left the host at 0.31.0, so the writable grant was missing for three writers and one review. After verified publication, target the configured host venv explicitly. Upgrade with its interpreter and exact published version, then execute its own `peerhub --version` and require equality. Coordinate the idle check and upgrade with host ask admission. If asks are active or liveness is uncertain, report upgrade pending, exact quoted host command and expected version. Resume this step idempotently without republishing. Installation or verification failure leaves host close-out outstanding.

For `denied_empty`, carry the actual denied ag command through the adapter, receipt and hand-back. Redact before truncating and report grant mismatch or matched user deny rule from evidence. If agy supplies insufficient attribution, say unknown. Preserve denial and existing safety rules. C (#748) already admits metacharacters inside double-quoted arguments, including the two reported rg cases. Ship its pins with the cut.

**Tests** · Fake publish/host versions, active-to-idle retry, concurrent start, install failure, wrong launcher/version and retry after publication. Pin sanitized denial output for out-of-grant, user deny, ambiguous, long and secret-bearing commands, plus #748 quoted regex regression.

**Owned files** · `tools/release_flow.py`, its release tests, ag adapter/parser and existing denial receipt/guidance tests. R2 owns SessionStart.

### R2 · Warn on host drift at SessionStart (#751 A)

**Lane** · In flight in workspace-env, independent of R1.

**Decision.** The hygiene hook compares the actual host executable version to the latest released version tag using version ordering. Warn once per session when installed is older and show the targeted upgrade command. Handle an unavailable executable or tag source as unverifiable. Use locally available release evidence and identify its freshness. Leave upgrade ownership with R1.

**Tests** · Hook output fixtures for 0.31.0 versus 0.33.0, equal, newer, numeric ordering and unavailable/stale tag information. Verify the selected venv when PATH differs.

**Owned files** · workspace-env SessionStart hygiene hook and its hook tests/goldens, in that repository.

### E8 follow-on · Changelog gate (#751 E)

**Lane** · E in flight on E8 (#750 merging).

**Decision.** Run the same pending-fragment check as CI from `python -m tools.ci_local pre-pr --base origin/main`, including the prose route. Moving a feature fragment into the Unreleased heading must fail locally with the expected fragment location. Preserve release assembly's own path.

**Tests** · Pin valid fragment, malformed fragment and fragment moved into CHANGELOG.md via the normal pre-pr entry point. Golden the first actionable failure.

**Owned files** · `tools/ci_local.py`, reuse `tools/lint_changelog.py`, E8's pre-pr tests.

### E11 follow-on · Reachable briefs and lead handoff (#751 D)

**Lane** · Lead scripts immediately, E11 product lane after E1/E3/E8/E9 and configured E10.

**Decision.** Lead resolves issue bodies and the exact base/head diff before dispatch. Render them inline for offline writers and read-only reviewers, with task paths resolved inside the granted worktree. Check every referenced local input, including linked instructions needed for the task. On missing or oversized evidence, split the brief or stage a bounded in-worktree input before dispatch. Preserve inline issue text and the review diff. Pin the reviewed SHA. Apply the owner-approved read/search/test/edit parity to writer grants across peers. Review roles remain read-only. Render each role's actual commands, sandbox constraints and deny rules. Verify capabilities on host before claiming parity.

E1 stage 2 supplies caller-scoped unread completions, holds, IDs, next actions and cursor-based await. WORK can list these and link E3's exact result lookup for prompt, linked reply or run. Reading/expanding never acknowledges a completion. E3 owns verification and recovery for ambiguous results. Use the existing inspect command until the authoritative lookup is available. E2 supplies staged/held status once delivery is qualified.

**Tests** · Golden briefs by role/provider with issue, exact review diff, accessible paths and matching grants. Reject sibling/main-checkout and escaping link paths. Exercise scoped inbox-to-result after worker restart, missing/foreign result, repeated monitor reads preserving unread state and partial writable results.

**Owned files** · Lead dispatch templates until E11 lands, then E11's `peerhub/cli/lane_cmd.py`, collaboration guide and lane dispatch tests. E1 owns inbox state. E3 owns `peerhub/cli/job_views.py`. M3 owns display wiring.

## Execution order and owner decisions

1. Use the supplied 7 December status. E5 (#747) and #748 are merged. E1 stage 1 (#749) and E8 (#750) are merging. F's cp949 decode and hardcoded qualification receipt are fixed in #749. Confirm the merge and Windows teardown/restart evidence before enabling detached starts. Lead-only practice starts now: freeze a running dispatch script, run a tracked background task without an inner shell background operator, and remove its worktree after merge.
2. Finish R1, R2 and E8's fragment follow-on. Use inline briefs immediately. Start M1 and M2 in parallel within the host pact. E6 verifies release-ref identity, live-gate ancestry and dispatch visibility. E7 records paired CI timings. E9 qualifies disjoint writable cx scratch. E10 qualifies atomic host reservations and plan parity before activating cross-workspace starts.
3. After E1 qualification, land stage 2 inbox/await. E2 can build storage early and integrates after E1's fenced worker claim/wake. E3 can build prompt/reply lookup early and adds run IDs after E1. Land migrations E1 then E2. Land M3a on M1/M2, then M3b with the E1/E3 locators. Pin the combined human frames and AI JSON before closing the monitor work.
4. E4 runs its four approved ag binding/grant cells only after actual 3P-7D readmission following 10 Dec 09:23 KST and explicit live opt-in. Close #686 then #676 on accepted evidence. E11 integrates reachable briefs, admission and merge handoff after its prerequisites. Exercise one writable dispatch and one read-only review end to end.
5. Retain the original evidence gates for E12–E17. E12 needs opted-in, versioned ag refusal evidence. E13 needs opted-in matched model/effort runs. E14 needs an isolated measurement window. E15 inventories hashes first and migrates on a reproduced checkout failure. E16 runs the offline client probe and changes receipts only on a reproduced symptom or identified phase-usage decision, coordinated with E3. E17 can prove signing locally and rolls out after E5 only for a named audit consumer with trusted keys. Record each activated deliverable or its unmet trigger in the release ledger.
6. Require A (both repositories), B, D and E merged with pins, C and F present, plus all active bundled packages merged and verification lanes closed on evidence. At the release checkpoint, if an activated package is blocked (including E4 awaiting readmission), the release owner either waits or explicitly parks it outside this cut. Record blocker, owner and measurable restart trigger in the ledger, and keep its issue open. Required A–F evidence still gates the cut. Run the normal pre-PR, independent review and release gates. Cut **one release**. Record published tag, exact host executable and verified installed version. Active asks leave the host upgrade pending. Finish it when idle and verify equality before declaring #751 closed. No intermediate monitor-only or fixes-only cut.

| Open owner decision | Recommended option |
|---|---|
| Cross-workspace E10 activation | Both owners confirm the shared pact path, writers and pause expiry. Retain the agreed caps and 8 GB start floor. |
| Conditional work at the release boundary | Record untriggered E12–E17 items as parked. Apply the step 6 park rule to stalled activations. |
