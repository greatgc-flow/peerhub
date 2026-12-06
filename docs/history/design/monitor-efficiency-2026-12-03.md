# Token and context efficiency in the monitor

> Historical plan and evidence. See the [monitor guide](../../monitor.md#terminal-layout-and-detail-levels) for shipped occupancy and inspection. Pending work is in the [monitor view draft](../../design/monitor-view-structure-0.30.md#7-pending-efficiency-work).

**Owner ledger 79 · design for review · 2026-12-03.** Show last-call context and recent growth on LEADS. At a safe work boundary, show one conditional comparison if the evidence supports it. Actor inspection explains coverage, accounting and the comparison for leads and peer sessions.

## Evidence and scope

The historical audit reports 498 cache-read tokens per output token, about 337k context tokens per lead call, 940 calls per session, 91% of tool-result characters from Bash and about 70k characters reintroduced at compaction. The ratio measures token quantities, and there is no measured conversion from displayed characters to model input.

The companion study reports about 40k fixed tokens in one configuration. Its cx series reports whole-turn input of 6.424M, 8.215M and 13.901M, with 6.289M, 8.027M and 13.468M cached. Local sources: `d3f2dfde:docs/design/orchestrator-check-2026-12-03.md` and `a6b03419:docs/design/plan-and-efficiency-2026-12-03.md`. The harness owns the private audit and Stop hook. The referenced scripts are absent here, and their events, completeness and runtime remain unverified. New harness interfaces require redacted fixtures.

## Measurement contract

Keep the attribution levels distinct.

```text
actor performing work
  lead session -> context epoch -> model call
  peer stream + provider binding -> retained handle + generation -> ask delivery -> model call if observed
shared resource
  pool + account scope -> reset window -> quota observation
outcome joining work across actors
  logical task -> attempts and reviews -> final adjudication
```

Keep last context as a point sample, token and time flows over intervals, and pool debit in percentage points (pp) of one window. Preserve each denominator. Use proven call identity across main lead, delegated and peer evidence to assign one billing owner per physical call. If identities or ownership cannot be reconciled, show separate, non-additive series and disclose unresolved allocations.

### Sources, identity and clock

| Key | Source and exact join | Refresh and coverage |
|---|---|---|
| L | `lead_sessions.read_leads` reads configured lead folders and the confined `projects/<project>/<sid>.jsonl` tail. Main-chain assistant input components U/R/W, model, timestamp and catalog `runtime.max_input_tokens` feed the public `key, context_at, context_tokens, context_window, context_pct, active_at`. Keep full digest internally. | Keep the existing LEADS cadence and presentation, including zero-fill and skipped all-zero usage. Efficiency validates each raw component independently: present, valid zeros qualify, missing components stay incomplete. Read activity outside SQL and disclose lag or an incomplete tail. |
| H (NEW) | Versioned harness aggregate per lead digest and epoch from terminal usage, lifecycle and wake events. Coalesce assistant blocks by durable call identity within the session. | Atomically replace on completion/event. Read once per data cycle outside SQL by file identity and revision. Disclose unsupported schema, ambiguous IDs, truncation and conflicting producers. Exclude sidechains from main context. |
| S | `bridge_session_history` joins `bridge_session_monitor_stats.latest_telemetry_seq` to the v3 `session_telemetry` receipt by `bridge_evidence.seq`. Validate provider, handle, generation, source, timestamp and measurement fields with the receipt contract. | Read committed receipts each cycle. Preserve the sample of up to 100 sessions, with total/truncation, and keep each handle and generation distinct. |
| A | `profile_stats._ask_rows` and `ask_measurements` use `ASK_RECORD`, the latest attempt for the first target, terminal evidence and latest `bridge_ask_outcomes` mark. `usable_by_profile` imputes missing input for finished asks using the measured mean. | Keep this RECENT/usable behavior and its cadence. Source T uses measured evidence without this selection or imputation. |
| V | `bridge_session_usage_coverage_daily` keys receipt counts by stream, peer and UTC day. `bridge_session_usage_coverage_scope` sets the lower bound. | Use for full UTC days at that scope. For partial days or per-handle coverage, use delivery/receipt evidence joined by recorded provider binding, handle and generation within the coverage bound. |
| Q | Scoped quota observations and the typed interval result owned by [R-task-pool-envelope](https://github.com/greatgc-flow/peerhub/blob/a06ca5161ba62d5249fe981968f722a96ee030bd/docs/design/quota-factors-2026-12-03.md#proposed-requirement-rows-and-pinning-tests). | Keep capacity cadence (210 s refresh, 60 s failure backoff in TTY watch). Consume completeness, scope, window, interval, pp bounds and reasons from the shared projection. Legacy `bridge_ask_pool_deltas` pairs carry partial coverage. |
| T (NEW) | Shared closure-cohort projection owned by [R-task-pool-envelope](https://github.com/greatgc-flow/peerhub/blob/a06ca5161ba62d5249fe981968f722a96ee030bd/docs/design/quota-factors-2026-12-03.md#proposed-requirement-rows-and-pinning-tests). | Request one scoped as-of snapshot with a half-open UTC closure range and matching class, binding, effort and work type. Consume typed per-metric coverage and unresolved reasons. Cache on selection for at most one minute by store, cutoff and scope. |

Read on snapshot or a watch data cycle (default 60 s), with existing activity reads. Display ticks update age only. Use event time for cohort membership, capture time for freshness and producer sequence for order. Record as-of, source and measured/eligible counts per metric. Preserve zero, unavailable, unsupported, sampled, stale and read-error states. Future observations show age zero with a skew reason and disable forecasts. Pre-reset readings are historical. Unknown windows permit token counts.

### Metric dictionary

Source keys above specify refresh and base accuracy for every row. Use exact integers before division, one decimal pp for changes, null on zero denominator. Counts in a sample always carry its bound. Cross-actor sums require disjoint work.

| Measure | Definition and computation | Source and particular limit |
|---|---|---|
| Lead context | Last observed main-call input `C = U + R + W`; gauge `100 × min(C,K)/K` for known compatible model input window K. Remaining input headroom `max(K-C,0)`. | L, H. Label last sample time. Available space for a specific next result also depends on reserved capacity, ongoing output and unobserved work. Show those separately if evidenced. Catalog mismatch disables advice. |
| Peer context | Validated cc `cc.stream.context` occupancy estimate. Validated ag `ag.stream.last_call` input tokens with `window` and occupancy percent null. | S. Match receipt provider/binding, handle and generation. Keep cx unknown pending #524 and retain provider-specific measurement scope. |
| Token flows | Raw U, R, W, O and total I with explicit scope. cc I=U+R+W. cx input includes cached tokens. ag reported input excludes cache reads on this path. Apply provider totals from `ask_delivery_tokens`. | H for calls, S for receipts, A/T for attributable ask deltas. cc/cx/ag usage is session-cumulative and ca/oa/ga is delivery scope. Keep unattributed deltas for missing or rolled-back baselines. Derive call-rate metrics only from call-scoped evidence. |
| Activity counts | Lead completed calls = unique main-model terminal request IDs. Peer asks = distinct prompt record IDs; attempts = distinct deliveries; retained uses = fresh + reuse counts where complete. Peer model calls = count of provider call IDs if emitted, one for a proven single-call API delivery. | H, A, S, NEW equivalent peer per-call collector for multi-call providers. Receipt generation alone cannot count internal calls. A missing end event counts as incomplete. |
| Time | Lead session span = last event minus start, current observed idle duration = as-of minus last work event. Peer delivery wall seconds = terminal `detail.peerhub_timing.elapsed_ns / 1e9`. Task wall time = closure minus start, once per task. | L/H, A, T. Spans include waiting. Parallel durations can exceed elapsed task time in aggregate. Invalid start/end or clock domain yields unknown. Show median by cohort and count. |
| Pool pressure and debit | Keep LEFT, PACE, age, reset and parent constraints. Debit per acceptance uses the closure cohort and the shared projection's complete Q intervals. | Report pool/account, reset window, interval, supported pp bounds and paired coverage. Partial or ambiguous intervals suppress a point estimate. Keep parent and child scopes distinct. |
| Cache pressure and output share | Cache reads/call = sum R / covered calls. Cache share = sum R / sum I on R/I pairs. Output share = sum O / sum(I+O) on I/O pairs. Cache-read/output = sum R / sum O on R/O pairs. | `monitor_efficiency.actor_facts` uses the numerator, denominator and count for each measured intersection. Valid zeros qualify. Report ask-scoped ratios as such. Ask deltas never enter per-model-call rates. |
| Context growth | Compare endpoint and median deltas from up to nine contiguous comparable complete calls. Expose sample count, signed tokens/call and sequence. | H or peer per-call evidence. Require order, a common epoch/model and no gaps. A drop alone proves no reset. |
| Yield | For each metric (I, O, I+O or scoped pool debit), sum that metric over all closed adjudicated tasks, including rejected tasks, then divide by accepted tasks in that same cohort. Report accepted-task p50/p90 separately with prior attempts included. | T, H, Q. Publish cohort counts (accepted/adjudicated/closed) and complete/eligible tasks and measured/eligible work for each metric. Disclose unjudged and unresolved work. A cohort point estimate requires complete attribution for its metric and at least one acceptance. |
| Rework | Unique asks with latest mark retried / adjudicated asks. For linked tasks, additional attempts = distinct attempt IDs after the first, excluding separately designated planned reviews. Show measured I on explicitly rejected/retried attempts as rework exposure. | A, T. Refused-before-work, started-but-failed, unknown result and deliberately independent review have separate counts. “Wasted” is an owner judgment; count actual avoidable spend only with explicit reason/disposition. An idempotent replay adds zero attempts. |
| Idle wakes | Count completed lead wake cycles explicitly tagged wait/poll whose before/after durable cursor and job state agree, with no intervening user request, decision, effect or new receipt. Divide by observed waits, report calls and tokens attached to those cycles. | NEW H wake record with trigger enum, progress flag, matched start/end and call count. No event coverage → unknown. A long quiet wall interval or monitor repaint is not a wake. |
| Intake composition | Visible tool-result chars by family / all covered result chars. Count reinjection chars and re-fetch bytes separately. | NEW H, matched units and retained range. Keep full failures and objections reachable by durable locator. |

### Task allocation

The shared projection owns deduplication, attempt and participant joins, allocation and interval reconciliation. Consume its typed complete/partial/unavailable result for each metric, including measured/eligible work and unresolved reasons. A complete scoped debit interval can contribute to whole-cohort yield once every other eligible interval for that metric is complete. Publish a point only when supported; a bounded debit can yield a range.

### Transition ledger (details only)

H emits `{epoch, seq, kind, at, source, measured_fields}`. Deduplicate by producer/session/sequence and expose coverage. Keep the latest eight events plus lifetime counts. Gaps break growth continuity.

| Event | Count once at | Evidence, cadence and uncertainty |
|---|---|---|
| Compaction | Confirmed summary boundary, with pre/post last-call samples and optional reinjected chars. | NEW H transcript adapter on event. Require a version-pinned boundary fixture. Summary generation, reinjection and first subsequent request are distinct costs. |
| Clear and handoff | Checkpoint written, revoked, clear confirmed and checkpoint consumed are distinct events, linked by opaque handoff key. | NEW H/T. Start a new epoch on a confirmed context boundary. A missing, revoked or incomplete checkpoint blocks handoff advice. |
| Stream reset | Confirmed fresh provider session attached to a stream or explicit downstream lineage creation; report type, prior/new generation or handle. | S and `stream_health.downstream_lineage` for explicit lineage, after settlement; NEW durable event if causal reason cannot be read. A resume increments activity without establishing a reset. |
| Budget warning | Observed hook/provider warning with threshold, units, sample and policy version; count threshold crossings once per epoch and direction. | NEW H from hook on warning, or reported peer warning with pinned fixture. Local 80% display marker is a derived state, separate from a fired hook. Unknown policy → observed event only. |

## Choosing whether to keep history

Compare future incremental cost for equivalent finished work using mutually exclusive billing classes. Examples use base input price p=1, read price r, write prices w5/w60 and output price o. Scenario multipliers r=0.1p, w5=1.25p and w60=2p are unverified. Live advice requires a dated contract for provider, model, tier, region, TTL semantics, pricing bands and cache eligibility. Keep subscription quota separate. Show illustrative prices only in requested details.

For each future call t and strategy s compute

```text
B(s,t) = p U(s,t) + r R(s,t) + w5 W5(s,t) + w60 W60(s,t) + o O(s,t)
cost(s,N) = transition(s) + sum B(s,t), t = 1..N
```

Here `transition(s)` and the N modeled calls are disjoint. Use currency only for a verified contract and preserve normalized scenario units otherwise.

Charge setup still to come, including actual checkpoint, summary, briefing or recovery calls. Count each call once, including the material it actually carries. For work embedded in a call made anyway, charge only its incremental input/output. Recompute cache state at each branch's next request after any setup call or wait. Paid work is sunk. A reused fixed prefix may still hit after clear.

Track cacheability per opaque prefix identity and request scope (provider, model, account/cache partition, TTL class), with token length and last qualifying use. Require verified expiry/refresh semantics and a matching prefix at next use. A short gap permits a hit. Under verified fixed expiry, elapsed time at or beyond TTL from the qualifying use guarantees a miss for that prefix if no later use refreshes it. Bill a miss at the eligible write rate or ordinary input rate. Model explicit warm and cold branches when reuse evidence is insufficient. Use a probability-weighted rate `h*r + (1-h)*m` only with supported hit probability h and miss rate m. Use provider-specific rules.

For constant warm read price, same future task payload/output, current reusable length C, replacement length F and per-branch incremental setup H, let L be the part of F paid at miss price m on its first request. With a warm continuation:

```text
D = (C - F) * r                         saving per subsequent modeled call
B = H + L * (m - r)                     transition plus first-call miss premium
strict saving when N * D > B             first winning N = max(1, floor(B / D) + 1) for D > 0
```

N includes the first request with F. Include fixed overhead and carried state in F and subtract any continuing first-call miss premium from B. For D≤0 use general branch totals. For variable growth, expiry, stepped prices or different outputs and call counts, `compare_strategies` evaluates exact totals and feasibility for each integer horizon through the requested upper bound in every plausible scenario. Return each strategy's contiguous ranges of strict wins against feasible alternatives by scenario and their intersection across scenarios. Preserve ties, infeasible and unknown horizons separately. Keep latency, quota and acceptance risk as separate constraints.

**Lead example.** C=337k, F=40k fixed + 4k carried, with a cold replacement and warm continuation. Assume remaining requests hit. With H=20k of incremental checkpoint work, D=29.3k, B=70.6k for a five-minute write, and three calls first save 17.3k. At one hour B=103.6k and four calls first save 13.6k. With the fixed 40k still warm, B=24.6k and one call wins. Additional fetched material increases F. If both means cover the same population, 940 calls × 337k ≈ 317M input presentations per session.

**Compaction example.** F=100k including reinjection and H=45k for separate summary work. With 40k warm and 60k written at five-minute pricing, B=114k, D=23.7k and five calls first save 4.5k. Confirm continuity and feasibility for each branch.

**Peer example.** The late cx turn uses 7.477M more input than the early turn (7.179M cached, 298k uncached) and 21k more output (63k vs 42k). If matched fresh work reproduced the early mix, illustrative weights of 0.1, 1 and 5 give a saving of 1,120.9k per turn, or 1,015.9k excluding output. Separate onboarding of 400k pays back in one hypothetical turn. Apply the strict crossing formula to the paired turn cost and count only extra onboarding. Live advice requires matched fresh-turn evidence.

### Decision fixtures

These fixtures use illustrative prices and request sequences.

| # | Correction | Settling test (`test_efficiency_decision.py`) |
|---|---|---|
| C1 | A dedicated checkpoint fixture uses the full warm old prefix and 2k output at o=5p. H=33.7k+10k=43.7k, so four calls at five minutes (B=94.3k) and five at one hour (B=127.3k). | Price the actual incremental usage. For the warm lead example, H=20k is incremental work on a call already planned. |
| C2 | Old and replacement prefixes cold at the next request. With checkpoint already paid, continue costs 421.25k and handoff costs 55k. | First call saves exactly 366.25k. With a separate future 20k setup cost and the same cache state at the next request, first call saves 346.25k. A checkpoint call that rewrites the old prefix can make continuation warm at next use. Price that call if future and recompute subsequent state. |
| C3 | Ten minutes idle with a current plan and latest same-epoch call can still qualify for comparison. | Newer call, reset or checkpoint revocation invalidates the plan immediately. Repeated reads of one revision count once. |
| C4 | Handoff saves 5.6k more each call than compaction and starts 43.4k ahead in the warm fixture. | `no_crossing`, handoff ahead starting at call one when both branches are feasible. |
| C5 | Strict crossing uses `max(1, floor(B/D)+1)` for positive D. | Test negative B, equality, and D≤0 via general totals. |
| C6 | Linear feasibility fixture: K=400k, C=337k, g=1.2k added per future call, reserve=0 and extra incoming beyond g=0. | Calls 1–52 fit. Call 53 reaches 400.6k and is infeasible. Add reserve or a required payload larger than trend and check feasibility before selecting. |
| C7 | Both branches cost 1 per call for calls 1–6, with 1 in future setup for continuation. Handoff payload raises its cost to 1.5 per call for calls 7–10. Handoff/continue totals are 6/7 at call 6 and 12/11 at call 10. | Pin a winning range containing call 6 and excluding call 10. Withhold advice for the advertised 6–10 range. |

A synthetic band that doubles the warm continuing read price above 200k yields D=63k and a two-call crossing. Pin the band and dated pricing revision in a fixture. Unverified provider prices remain illustrative.

**Growth estimates.** Endpoint slope starts at two samples. Median of deltas enters the compact cell at four intervals. Seven 1k deltas followed by 40k give +5.9k/call by endpoint and +1k by median. Show both in detail until a separate replay of at least 20 recorded epochs selects the estimator with lower median absolute error eight calls ahead.

### Intervention order and admission

1. Inspect idle wakes and rework before tuning cache. An unnecessary warm 337k-prefix call costs 33.7k equivalents in the fixture, plus new input/output.
2. Bound the next payload. Keep full evidence accessible and check that a fresh session can recover a trailing objection and affected scope. Measure input, re-fetches and acceptance together.
3. Check branch feasibility from input window, reserve, required next payload and retained state before cost. A median trend cannot override a known larger payload. Evaluate each horizon in the plan range and withdraw comparisons whose required branch becomes infeasible. Reconcile pending writes/asks, grants and revision at the checkpoint. Apply existing session health and HEAVY guard (default 12 resumes). Uncertain effects need reconciliation.
4. `select_advisory` requires the latest main-chain call in the current epoch, a feed read this cycle, complete relevant evidence and an unexpired plan matching current call, state and checkpoint evidence. Require a safe boundary, comparable finished work, verified pricing and a common strict-winning range covering every integer from `remaining_min` through `remaining_max`. Use the minimum saving across those horizons and scenarios as the conservative saving. Suppress on ties, skew, uncertainty or failed feasibility. Rank by headroom risk, conservative saving in comparable units, then stable actor key. For incompatible units prefer the selected actor, then stable order. Only actors visible in the frame qualify.
5. For paired empirical comparisons require ≥20 comparable closed tasks and ≥80% metric coverage per cohort. A comparison of fully measured subsets labels the subset and excluded count for each metric and computes its numerator and acceptance denominator on the same subset. Report coverage, reopening and elapsed time. Defer when plausible acceptance loss erases the saving.

## Screen and selection

These synthetic frames follow the current renderer and expand-rich goldens. The LEADS row gains one cell, and its section gains at most one advisory line. Quota meters show capacity left and context meters show input used.

Show identical facts at the same width in plain and rich. Meter, marker and colour treatments use the existing roles, with textual states visible without colour.

```text
Compact, rich watch (TTY, Unicode), 80 columns
LEADS 2 entries · 2 sessions found
 peerhub  busy  12s  ctx ■■■■□ 84%!  +1.2k/call  1 run  fable-5-2
 docs     idle   9m  ctx ■■□□□ 41%   cold        0 run  opus-5-5
 > peerhub: handoff lower from call 3 if warm (6-10 planned)

Compact, plain watch (non-VT or --view plain), 80 columns
 LEADS 2 entries / 2 sessions found
  peerhub  busy  12s  ctx 84%!  +1.2k/call  1 run  fable-5-2
  docs     idle   9m  ctx 41%   cold        0 run  opus-5-5
 > peerhub: handoff lower from call 3 if warm (6-10 planned)

Compact, 40 columns (advisory, then the new cell, drop first)
 peerhub  busy  12s  ctx 84%!  1 run
 docs     idle   9m  ctx 41%   0 run

Expanded, rich, with fixture-verified pricing
 model claude-fable-5-2 · ctx ■■■■□ 337,000 of 400,000 model max (84%!) at 2026-12-03 14:02:10Z · running 1
 eff +1,200/call (8 of 8) · hit possible · projected 52 more · inspect lead-a7b2-61c9-3a9c8b12
 > handoff lower from call 3 if warm (6-10 planned)
```

The example advisory assumes verified warm reuse and pricing, with handoff winning in every plausible scenario throughout calls 6–10. If the fixture uses unverified prices, both views omit the advisory and show the conditional crossing only in requested detail.

| Element | Unicode | ASCII | Colour role (`RICH_SGR`) |
|---|---|---|---|
| Meter cell used / free / no value | `■` `□` `─` | `#` `.` `-` | default; whole `ctx` value `bad` at ≥80%; `dim` when no percent |
| Mark at ≥80% | `!` | `!` | `bad`, with the meter |
| Cache gone cold | `cold` | `cold` | `warn` |
| Advisory line | `>` then text | same | `>` `dim`, text default |

The cell shows `cold` only when the complete reusable prefix set for continuation is known and all its modeled reuse is ruled out by verified scope and expiry evidence. Otherwise show signed median growth when |g| ≥ 1k over ≥4 intervals, or leave blank. Mixed or unknown cache state goes in detail. Plain compact omits meter glyphs. Rich may omit them to protect field visibility. Keep shipped `bad` at ≥80% and default colour below it.

Use true context percent for the `!` marker and round the five-cell meter using `floor(5 × pct/100 + 0.5)` clamped to 0–5. Truncate only displayed percent. At 79.99%, display `79%`, four cells and no `!`. Preserve `ctx ?` and token-only fallback, reported zero, peer `est` and sample age. Cap before float conversion. Sign growth and suppress it across an epoch boundary.

At narrow widths drop the advisory, then the new cell, before essential context and RUNNING/alert fields. Omit whole fields, retain existing overflow and frame budgets, and suppress any advisory whose actor row was omitted. Keep token breakdown in USAGE, peer occupancy in CONTEXT and anonymous grouping as in #557.

**Selection.** Register the read-only `peerhub monitor inspect-efficiency <actor-ref>` subcommand and dispatch in `run_monitor_command`. Copy the opaque ref from an expanded row for one-shot text inspection on Windows, including non-VT. Match case-independent digest prefixes within a typed, scoped ref. Keep one expanded hint and document the command in help and the Guide. Optional later TTY key focus restores console mode on interrupt.

Detail aligns exact scenario totals. Classify using unrounded totals. Label exact ties and infeasible rows explicitly. If formatted totals look equal, show exact values or their exact difference so a rounded equality reads differently from a tie.

```text
lead-a7b2-61c9-3a9c8b12  peerhub  fable-5-2  epoch 2  as of 14:02:10Z
9 of 9 calls measured

CONTEXT  ####. 337,000 of 400,000 (84%!)   headroom 63,000
TREND    +1,200/call, median of 8          projected runway: 52 calls; call 53 exceeds 400,000
CACHE    idle 12s                         hit unknown; scenario TTL 5m UNVERIFIED

 NEXT 6 CALLS  input-token equivalents, warm continuation, r 0.1 / w 1.25 UNVERIFIED
  continue  202,200
  compact   174,000  lower than continue from call 5
  handoff    97,000  lower than continue from call 3 and compact from call 1
 At 10 calls: continue 337,000; compact 214,000; handoff 114,600
```

Show cold lengths, TTL basis, plan assumptions, last event, exclusions and unavailable reasons. Metric definitions include units, denominator, coverage, model/binding and verification. Peer detail starts with last-call source, health and per-ask input. Task detail shows cohort counts and coverage.

### Display stability

Show at most one cell of ≤12 columns per lead and add ≤1 line per frame. Round growth to two significant figures. Advisory debounce admits or replaces a currently eligible candidate only after it passes on two distinct consecutive validated feed revisions for the same actor, epoch and comparison. Each revision must match its own current plan. Retain a displayed candidate only while it remains eligible. Withdraw immediately on invalidation, missing evidence, failed feasibility or hidden actor, and clear that candidate's streak. A repeated read neither advances the streak nor re-admits an invalidated candidate. A one-shot snapshot can show an advisory only when both distinct consecutive revisions are available in the feed and pass the same checks against their respective state, with the latest still current. Data cycles and activity reads revalidate on new evidence. Drop expired plans before each render with no extra reads. Display ticks never admit or advance a candidate. Efficiency failures stay local to the group or detail and never affect the verdict, alert count or bell. Recompute `!` directly from each sample, including within-epoch declines.

## Data and integration contract

Build typed facts and detail formatting after #557. Keep the capacity header as sole owner of refresh instructions, with existing QUOTA, AGE, R16, RECENT, RUNNING, alerts and Guide behavior. Keep the panel out of `diag --plan`. Link the detail legend to `docs/monitor.md` and checkpoint procedure to the planned lesson.

**NEW harness snapshot v1.** Per session publish `schema, lead_key, model, epoch, revision, as_of, state_revision, eligible_calls, covered_calls, sums{U,R,W5,W60,W_unknown,O}, paired{RI,IO,RO}, recent_calls[{call_id,seq,at,I,components_complete}], events[], wake_counts, tool_chars_by_family, delegated{calls,I,O}, fixed_prefix, cache_prefixes[]`. Carry per-field coverage and, for each paired intersection across the aggregate, the two measured sums and the count of calls contributing to both. Deduplicate before aggregating by a durable lead digest, epoch and provider request ID that survives replay, correction and feed replacement. Preserve the same identity in the transcript reader and the latest feed row. Feed and plan evidence qualify only when their latest call identity matches the latest main-chain transcript call; new activity with unchanged or unmatchable feed evidence withdraws advice immediately. Keep transcript occupancy available.

Delegated calls stay outside main-context metrics and follow the ownership rule. `fixed_prefix` requires verified recurring prefix identity and length or explicit construction evidence. A first epoch call supplies only observed input. Cache prefixes carry opaque identity, scope, length, TTL class and last qualifying use sequence/time. Optional `plan{epoch,call_id,call_seq,state_revision,boundary,checkpoint_ref,checkpoint_revision,valid_until,remaining_min,remaining_max,expected_incoming,reserve}` binds the checkpoint and safe boundary to current state. Reset, newer call, changed state, revocation or expiry invalidates the plan. Atomically replace confined UTF-8 JSON (proposed cap 16 KiB), with regular-file/symlink checks, allowlisted keys and bounded integers. For snapshot debounce allow bounded prior decision evidence for the immediately preceding revision. Cap recent calls at nine and events at eight. Report malformed, ambiguous, rotated or unsupported feeds locally. First release needs no database schema change.

**Group and probe selection.** Keep legacy group IDs and `all` expansion as the schema 2.0 baseline. Register `efficiency` as an explicit opt-in parser choice and help entry. Keep the existing `--group all` exclusivity. For legacy requests preserve default and `all` JSON, including `selected_groups` and `available_groups`. For explicit efficiency projection append `efficiency` to `available_groups`. Gate the efficiency read on explicit selection or an human occupancy view requesting its actor facts. A capacity-only read loads no lead folders or peer efficiency. Read only named dependencies in one store transaction plus the confined feed outside it. Inspect, snapshots and efficiency-only watch make zero provider calls. Watch with an explicit efficiency selection may collect only when legacy auto-probe permits it and `capacity` is also selected. Legacy watch keeps its current collection behavior. Return efficiency errors as local group/inspection status outside the frame alert inputs. Preserve snapshot vs initial/complete watch framing.

**Resolver.** Before the activity merge drops full digests, build an index over the selected store identity and workspace evidence scope and bounded publishing sample, including the 100-session baseline and any efficiency cap. Rebuild that index on inspection with the same filters. Refs combine an opaque scope discriminator, a fingerprint of the sample's sorted stable identities, actor kind and a unique digest prefix of the full identity. A peer identity includes binding, handle and generation. Reordering preserves refs. Membership changes, including eviction, expire refs from the older sample, so a stale short prefix cannot bind to a different actor. Match case-insensitively within scope and sample. Return a bounded `scope_mismatch`, `expired` or `ambiguous` result without probing or searching outside the sample. Choose longer emitted prefixes when needed for uniqueness. Check for a missing selected store before evidence reads, with the existing exit 5 and JSON/text outcome. Quota-only stores and read failures stay distinct.

**JSON.** `--group efficiency` returns the versioned summary. `inspect-efficiency REF --json` returns scoped details.
```json
{"groups": {"efficiency": {"status": "OK", "data": {
  "version": 1, "as_of": 1800000000,
  "actors": [{"ref": "lead-a7b2-61c9-3a9c8b12", "kind": "lead", "epoch": 2,
    "context": {"tokens": 337000, "window": 400000, "at": 1800000000,
                "basis": "last_call_input", "source": "lead_usage", "reason": null},
    "growth": {"tokens_per_call": 1200, "method": "median", "covered_intervals": 8, "eligible_intervals": 8},
    "cache": {"state": "unknown", "idle_s": 12, "ttl_s": null, "reason": "missing_cache_evidence"},
    "calls": {"covered": 9, "eligible": 9}}],
  "sample_total": 1, "omitted": 0, "advisory": null}}}}
```

Actor kinds are `lead`, `peer_session` and `pool`. Pool details reference scoped quota facts. The summary carries up to 16 actors in display rank then stable-key order, with total/omitted counts and one optional advisory with actor ref, basis, crossing, horizon and as-of. Peer comparisons use turns. Detail adds `metrics[{id,value,unit,scope,from,until,observed_at,basis,source,covered,eligible,reason}],events[],scenarios[]`. Unknown quantities are null with reason, and reported zero is numeric. Include the inputs and pricing revision needed to reproduce scenarios. Exclude raw private identifiers and content. Cap summary UTF-8 at 16 KiB by dropping whole lowest-priority rows and updating omission counts. Drop any advisory whose actor is omitted.

## Red/green sequence and release

Register each proposed requirement with its passing fixture when its slice lands. Retain R1–R9 as applicable, R14, R15, R16, R21, R30, R39, R-call-context, R-lead-context-precision, R-profile-total-provider-input, R-monitor-quota-only-store, R-monitor-pool-priority, R-monitor-expand-density and R-monitor-usable-line.

| Order / proposed requirement | Red fixture and observable assertion | Green implementation seam |
|---|---|---|
| 1 · R-mon-eff-context | `tests/communication/unit/test_lead_sessions.py`, `test_session_telemetry.py`. Pin explicit zero vs partial components, legacy capped ratio, sidechain/cut tail, oversized count, binding mismatch, cc estimate, ag token-only with null percent, cx unknown despite large turn totals. | `lead_sessions._context`, `session_receipts.context_estimate`, `monitor_sessions.public_telemetry`. |
| 2 · R-mon-eff-aggregate | NEW `tests/communication/unit/test_efficiency_feed.py`. Pin repeated blocks, late corrections, gaps, replayed hooks, rotation, truncation, malformed/unknown revisions, future times and concurrent replacement. Two calls, one with only R and another with only O, yield zero R/O pairs and an unknown ratio despite nonzero field sums. Advance the transcript one call with the same feed revision and withdraw advice immediately. Prove one call per identity, bounded revision cache, field coverage and no raw strings. Check both estimators on 1k×7+40k and replay recorded epochs separately. Prove first call alone supplies no reusable prefix. | Harness producer, bounded `lead_sessions` reader and pure `monitor_efficiency.actor_facts` before activity redaction. |
| 3 · R-mon-eff-attribution | NEW `tests/communication/unit/test_efficiency_cohorts.py` consumes the typed result from R-task-pool-envelope. A legacy intra-call pair displays partial coverage and cannot contribute to debit yield. A later reconciled complete pair qualifies for that metric. Show corrected marks, separate handles/bindings, parallel time and zero vs unavailable. Complete tasks costing 100 and 50 with one acceptance yield 150 per acceptance. A missing allocation leaves that metric's cohort yield null with coverage and reasons. | Project and render shared cohort facts. R-task-pool-envelope owns the all-attempt join, allocation and interval checks. |
| 4 · R-mon-eff-decision | NEW `tests/communication/unit/test_efficiency_decision.py`. Pin warm 3/4/1 lead calls, 5 for compact, and one hypothetical matched turn. For `compare_strategies` cover C1–C7, both exact cold savings, strict crossing, reserve, growth and next payload, mixed TTL/expiry and 2× band. For `select_advisory` cover the full advertised range, a newer call, reset, revoked checkpoint, unsafe boundary, repeated revision, invalid price, missing horizon, unequal work and HEAVY/uncertain outcomes. | Pure exact comparisons and eligibility with typed evidence and injected as-of time. Keep debounce in watch. |
| 5 · R-mon-eff-screen | `tests/communication/diag/test_monitor_visuals.py`, `test_monitor_compact_view.py`, `test_monitor_expand_rich.py`, `test_monitor_plain_golden.py`. Pin equivalent facts at widths 40/60/80/118/140, short frames and 118×37. Cover 0/79.99/80/100%, within-epoch decline, cold priority, unknown, large counts, no colour/links and Windows/non-VT. Withhold advisory for an omitted actor and for unverified prices. Keep cell ≤12 columns, section growth ≤1 line, existing bytes outside LEADS, verdict/order and RUNNING IDs. | Reuse context meter, visible widths, theme and #557 section facts. |
| 6 · R-mon-eff-inspect | `tests/communication/e2e/test_cli_monitor.py` pins default and `all` JSON, opt-in metadata, missing/empty/old store outcomes, eviction, cross-scope and zero provider calls on inspect and efficiency-only watch. Cover NDJSON framing, error isolation, capacity-only dependency gating and limits. NEW `tests/communication/diag/test_monitor_efficiency.py` pins ref ambiguity/reordering, unknown vs zero, provenance, aligned totals and explicit exact tie, rounded-equal and infeasible labels. | Monitor parser/dispatcher, snapshot and grouped watch, group metadata, read model and resolver before redaction. |

**Release boundary.** Preserve #557 refresh consolidation and 0.30.6 profile data. In the 0.31.0 renderer migration preserve goldens and reserve typed occupancy and inspection entry points. Ship text occupancy/inspection first (estimated 1–2 engineering days). Review aggregate, opt-in JSON and price scenarios separately for 0.31.x (2–4 days plus harness fixtures). Task attribution and peer comparisons follow when their ledger and matched evidence exist (2–3 days plus evidence). No initial database migration, GUI dependency, dispatch gate or harness installation. Register new M2/M3 modules in both architecture gates. The implementation lead owns registry, changelog fragment and NOW updates.

**Implementation verification.** Run the named fixture files and regenerate reviewed plain goldens with `python -m tests.communication.fixtures.monitor.regenerate_plain_sections --all`. Run the read-model, section-order, requirements registry and both extension architecture gates, `pyright`, and `python -m pytest -q -n 8` on supported Windows. Compare frame bytes, query families, aggregate bytes and cycle time on a large synthetic snapshot. Verify no extra reads on unrelated groups or heartbeat redraws. Review VT and plain frames at the owner's dimensions.

## Integration notes verified on 2026-12-05

The baseline for these additions is local `origin/main` at `6d775e33`. The screen examples, advisory admission rules and R-mon-eff sequence above are the December 3 design.

- **Folded · receipt and display scope.** Main's `session_receipts._context_fields` persists positive ag last-call input with no window. Its public monitor reader currently exposes the cc estimate only. R-mon-eff-context supplies the missing ag read path and explicit-zero validation. Keep binding-snapshot model, last receipt's resolved model, context sample time and session last_seen separate in inspect. The 100-row sample is selected by descending history rowid; total/truncated describe source coverage independently of display omissions.
- **Folded · turns and last ask.** For peer inspection, `bridge_session_monitor_stats.reuse_count` is the numerator compared by `stream_health.heavy_turns` against the effective workspace resume limit (default 12). The session reader currently exposes total uses. Show resumed/limit only with the applicable policy and known count. Use `ask_delivery_tokens` for last-ask cost: delivery scope, known fresh baseline or supported cumulative delta. Missing predecessor on resume leaves the delta unknown. Keep counts tied to the same binding, handle and generation.
- **Folded · #557 integration.** Main already consolidates the expanded refresh hint and exposes stable top-level alert IDs with scoped ask links and open-by-ID. Preserve both in screen/inspect regressions. The issue also tracks duplicate pool tables, ag family nesting, compact RECENT input and failed-state links, anonymous CONTEXT summaries, configured/last-used model labels and JSON size. Those belong to the shared renderer/schema work. Efficiency keeps schema 2.0 default and `all` group membership as specified above. [Issue #557](https://github.com/greatgc-flow/peerhub/issues/557)
- **Folded · numeric baseline.** Preserve raw ratios through selection and JSON, including the lead cap. Keep the current pool formatters for LEFT (up to two decimals; positive below 0.01% prints `<0.01%`) and threshold-aware PACE. The two-significant-figure growth cell above has its own unit. [Precision decision](numeric-read-model-precision-2026-12-01.md)

### Reusing the unmerged first slice

Compared the 36 changed paths in `de0b3e5d` against this worktree using per-file `git apply --check` without applying the patch. The following are TDD inputs; a clean hunk check verifies only textual fit.

| When | Reusable tests and green seams |
|---|---|
| First red, R-mon-eff-context | Start with the added cases in `tests/communication/unit/test_lead_sessions.py` (explicit zero, partial components, sidechain, cut tail) and `test_session_telemetry.py` (cc exact ratio, ag count-only, binding mismatch, cx unknown). Pair the changed zero expectation in `tests/communication/diag/test_monitor_context_coherence.py` with the zero-presence tests. Port the evidence hunks in `lead_sessions.py`, `session_receipts.py` and `monitor_sessions.py`. Isolate the adapter's explicit-zero handling from its separate usage-factor changes. |
| R-mon-eff-screen | Reuse the threshold/width and ag count-only cases from `tests/communication/diag/test_monitor_efficiency.py` and the applicable `monitor_leads_view.py`, `monitor_sections.py` and `monitor_expanded.py` hunks. Split the test file by requirement: importing its resolver on main would mask the screen failure. Add the approved growth-cell, hidden-actor and advisory fixtures at their assigned steps. |
| R-mon-eff-inspect | Reuse the same file's ref collision, reorder, expiry and scope tests plus `tests/communication/e2e/test_cli_monitor.py` cases for missing store, legacy JSON selection and read-only inspect. Candidate green seams are `monitor_read_model.efficiency_index` / `resolve_efficiency_ref`, the pre-redaction hook in `monitor_activity.py`, and inspect parser/dispatch in `peerhub/cli/monitor.py`. This slice covers lead/peer occupancy. The aggregate feed, cohort, decision engine, pool refs and opt-in summary still need their specified tests. |

**Port conflicts.** The three failed path checks are `peerhub/cli/guide.py`, `peerhub/extensions/adapters/api.py` and `peerhub/extensions/adapters/telemetry.py`. Place the inspect hint in the current Guide and adapt the cc/ag parser hunks to the current telemetry contract. Leave the API request/rate evidence, usage factors and their receipt/ledger/diag tests with their own work. The other 33 path patches passed the text check. In particular, main has newer reply-proof SQL in `monitor_queries.py` and incomplete/unverified reply handling in `monitor_activity.py`: port individual hunks so these checks survive. Regenerate the command inventory and help for the implemented surface. Keep the historical release/changelog edits out of the port.

## Owner decisions (2026-12-05)

1. **Objective: quota and cost.** The advisory optimizes the verified quota/monetary budget, not tokens per task.
2. **Context only.** No price, TTL or remaining-call forecasting and no harness aggregate dependency: show context and token facts (occupancy, growth per call, turns, per-ask usage) and their quota impact; forecast-based continue/compact/handoff advice is out of scope.
3. **Typed selection.** Ship `peerhub monitor inspect-efficiency <actor-ref>` first on Windows; efficiency JSON stays opt-in through the #557 schema review.
4. **Explicit adjudication.** A logical task closes on an explicit adjudication event linked to the task and its attempts; unresolved shared costs stay unallocated.

Sections above that depend on price/TTL verification or remaining-call ranges are deferred by decision 2; TDD starts from the context and screen slices.
