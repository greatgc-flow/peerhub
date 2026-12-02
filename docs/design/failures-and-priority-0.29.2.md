# Failures and monitor priority (0.29.2, second part)

Status: **DONE, released in 0.29.2** (2026-11-30). Detailed design, review decisions and the result are in section 5;
sections 1-4 are the analysis checkpoint the work started from.

The maintainer asked, 2026-11-30:

- 「모니터링에서 막대의 우선순위롤 최고로 높여줘. 터미널이 작아지면 막대만 남게. 고정된 정보일수록 우선순위를 낮춰.」
- 「오류나 실패율 높은 건 MECE하게 원인 파악 및 모두 개선 후 한번에 배포 완료 해줘.」

## 1. Monitor column priority (request 1)

Today `monitor_format.pool_table` drops columns from the right end (`columns.pop()`) and gives the bar only the room
left after the data columns (8-cell fallback, 24 middle, 40 max). At 100 columns with aged pools the bar was 10 cells.

Wanted: the bar has the highest priority; on a narrowing terminal everything else goes first, until the pool name and
the bar remain. The more static a fact, the earlier it goes. Proposed drop order (first dropped first), to confirm in
review:

1. FAMILY / `use first` profile names (configuration; changes only when profiles change)
2. the POOLS legend and `gap vs` line (fixed text)
3. MARGIN (derived from EXH/RESET)
4. EXH/RESET
5. PACE(pp)
6. STATE (its colour also shows on the bar)
7. LEFT
8. last: pool name and bar

The bar should also grow first: give it its middle stage (24) before FAMILY expands to profile names. Same rule in the
expand QUOTA table. Tests pin many layouts (see the 0.29.2 test churn); prefer a priority list in one place (the 0.30
column-spec direction) over more special cases.

## 2. Failures: MECE root causes (request 2)

Shared store, asks created since 2026-11-23: **63 of 1,656 not usable (3.8%)**. One class per ask, exhaustive:

| Class | Count | Evidence | Root cause |
|---|---|---|---|
| A. Provider quota hit at runtime | 10 (the former Argon and Neon High seats, 2026-11-26 22:34-23:33) | `runtime_error`: `Individual quota reached (Resets in 50m...)`; delivery left `STARTED` | agy's individual (short-window) quota was exhausted; PeerHub kept dispatching ten more asks in an hour because the error did not become a quota observation or a gate |
| B. Tool denied, reply emptied | 17 (all ag: 15 `denied_actions=['command']`, 2 `['read_file']`) | terminal `empty_response: true` | a headless agy seat composes a shell command (or reads outside `-w`) that its allow rules deny, and agy then returns nothing; nothing retries or tells the seat |
| C. Recorded, never delivered | 12 (cc.standard, one batch, 2026-11-29 00:41) | prompt records, no delivery, no control | the dispatch never claimed them (batch interrupted, cc not dispatched by policy, or a refusal before the claim); cause still to confirm from the batch and caller logs |
| D. Not started (prespawn) | 4 (the former Argon seat, 2026-11-25) | last evidence `prespawn_failure`, `NOT_STARTED` | adapter refused before start (era of "ag requires --writable", 0.28.4); not a reply failure but counted as one |
| E. Caller or process lost | 14 (9 last=`session_call`, 4 `processes_dead`, 1 `no_terminal`; cc, cx) | `STARTED`, no runtime evidence | the asking process ended (tool timeout, session closed, kill) or the peer process died; the delivery stays `STARTED` forever |
| F. Provider stream error | 4 (ag `stdout_truncated` exit 0, ag `Third-party` result error, ag `missing_init` exit 1, cx `Reconnecting...` unparseable) | `runtime_error`, delivery left `STARTED` | transient provider or transport faults, recorded as runtime evidence but never closed as a terminal failure |
| G. Still running | 2 | live claim | not a failure (`open` in the usable stats) |

Cross-cutting: classes A, E and F leave deliveries `STARTED` with no terminal outcome, so every reader has to guess.

## 3. Improvements to design (one release)

1. **Close what ended** (A, E, F): a delivery with a terminal-class `runtime_error` or dead processes gets a terminal
   failure outcome with a cause (`quota_exhausted`, `caller_lost`, `process_lost`, `provider_error`); `monitor repair`
   and the reaper do it for old rows. Reply state then reports the cause, not just `failed`.
2. **Quota at runtime becomes a gate** (A): parse agy's `Individual quota reached (Resets in Nm)` (and the cx/cc
   equivalents) into a quota observation for the pool with its reset time, so `diag --plan` and the batch gate block
   the pool until then. Ten failed asks in an hour would have been one.
3. **Denied-empty recovery** (B): for a read-only ag ask that ends `denied_empty`, either retry once on the same stream
   with "use ONLY your file read tool; run NO shell command" (safe: nothing ran), or at least report the denied action
   and the fix in the receipt. Decide in review (quota cost vs recovery).
4. **Separate refusals from failures** (C, D): an ask with no delivery or a prespawn refusal is `refused` (no peer
   spend), shown apart from failed replies in `profile stats`, the usable line and `diag --plan`; confirm C's cause.
5. **Usable line** shows failed causes compactly where width allows (for example `2 failed: quota 1, denied 1`).

Also open from the first part (file as issues or fix if small): cc cache share missing in USAGE because the monitor
reads `cached_input_tokens` but cc reports `cache_read_input_tokens`; USAGE summary cut at 60 columns; top-three ties
can all come from one peer; 100-column FAMILY/AGE/`min quota` losses (addressed by section 1).

## 4. Process

Detail sections 1 and 3 into requirements and tests, review the design with peers (check `peerhub diag --plan` first:
on 2026-11-30 ag G-7D was at 6% and cx X-7D at 15%, all pools on `rest`), TDD, full suite, release review, then one
0.29.2 release: `python -m tools.release_flow run --version 0.29.2 --ci-first`, publish, upgrade the shared venv and
`D:\Engram1\_sys\env\venv`.

## 5. Detailed design (second session, 2026-11-30)

MECE recount before the change (shared store, asks since 2026-11-23): 1,656 asks, 62 not usable (3.7%): A quota 11,
B denied-empty 17, C no delivery 12, D prespawn 4, E caller or process lost 14 (session_call 9, processes_dead 4,
runtime_timeout 1), F provider error 3, G open 1. Evidence corrected two causes of section 2:

- **C is a consequence of E.** The 12 prompts were appended in two seconds to three streams whose previous delivery was
  left `STARTED` by a dead process (E). Each ask appended its prompt, `run_cycle` met the uncertain earlier record and
  returned `pending_earlier_record` (`processed_status=blocked_uncertain`), the caller retried, and every retry left
  one more prompt queued forever.
- **D was `agy --version` timing out** in the prespawn transport probe (2026-11-25, before 0.26.16 added the retry, the
  CPU factor and the cache); nothing since. F holds one config error (`invalid model selection`) and one cx capacity
  error. All A asks predate 0.28.2, which records a quota refusal before work as `refusal_detected`.

### 5.1 Monitor priority (request 1)

`monitor_format.POOL_WIDTH_PRIORITY` is the one declaration, highest first: bar 8 cells, LEFT, STATE, PACE(pp),
EXH/RESET, MARGIN, the legend and gap lines (`NOTES`, no width), bar 24 cells, AGE, FAMILY (label), FAMILY profile
names and dependency notes, bar 40 cells. `_claim_pool_widths` walks it: a claim takes width only while every claim
before it fits; the first claim that does not fit stops the walk and the width it leaves goes to the bar (up to 40).
FAMILY's names claim is elastic like the bar: when the full names do not fit it shows as many as fit with `+N` and takes
the rest, because partial names are useful and the bar already has its middle stage by then.
So a narrowing terminal drops FAMILY, AGE, the legend and gap lines, MARGIN, EXH/RESET, PACE, STATE and LEFT in that
order, and the bar reaches 24 cells before FAMILY claims any. The `use first` heading hint goes with FAMILY. POOLS and
QUOTA share the layout (both claim AGE; QUOTA shows it), and QUOTA's `Columns omitted:` lists drops in this order.
Owner row R9 ("drop columns from the right") is restated by this request.

### 5.2 One read-time cause per ask (C, D, E, F; reporting for A and B)

Closing a `STARTED` delivery by a ledger write would unblock a stream whose turn may have run tools, which breaks the
no-blind-retry rule (`reconcile_uncertain` accepts only `MAY_HAVE_STARTED`). So the cause is derived when read, from
evidence that already exists; old rows classify too and nothing needs a repair. `profile_stats.reply_cause` returns
`(state, cause)`, first match wins:

| State | Cause | Evidence |
|---|---|---|
| open | - | a prompt record without a delivery while a live claim holds its stream (about to be delivered) |
| refused (no peer spend) | `no_delivery` | a prompt record without a delivery and no live claim |
| refused | `prespawn` | delivery `NOT_STARTED` with `prespawn_failure` |
| refused | `quota` / `limit` | `refusal_detected` (provider refused before work) |
| failed | `denied` | terminal, empty, `denied_actions` |
| failed | `empty` | terminal, empty reply |
| failed | `error` | terminal with an error |
| failed | `quota` | `runtime_error` whose text classifies as quota or usage limit |
| failed | `config` | `runtime_error` classifying as invalid model or auth |
| failed | `provider` | other `runtime_error` (it outranks the later `processes_dead`) |
| failed | `timeout` | `runtime_timeout` |
| failed | `process_lost` | `processes_dead` |
| failed | `no_result` | `STARTED`, no live claim, nothing else (the caller or its process ended unrecorded) |

`aggregate_profile` keeps every existing key; `replies` gains `refused`, and `failed_causes` and `refused_causes` are
added. `failed` no longer counts refusals, so `usable_pct = usable / (usable + failed)` measures replies the peer was
asked to produce (R-usable-reply-signal is restated). `profile stats` text adds a `REF` column. The usable line in both
monitor views and `diag --plan` names up to two failed causes per profile, most frequent first
(`ag.effort 90% 1/10 (quota) 25k`); when the line is too narrow the causes go before any profile.

### 5.3 Quota at runtime becomes a gate (A)

After a turn, when the result's refusal reason (or the classified `runtime_error` text) is `quota_exhausted` or
`usage_limit` with a relative reset (`Resets in 50m1s`), `ask` persists one `kind=quota` observation for the profile's
pool with `remaining_fraction` 0, `resets_at` = now + the duration and `source=provider_refusal`: the pool is the
shortest window among the profile's configured pools that covers the reset (`3P-*` only for third-party quota). A clock
reset (`at 3pm`) or no covering pool writes nothing. `diag --plan`, readiness and both monitor views then show the pool
`blocked`/`out` until the reset or the next probe, with no reader change. Before any provider call, `ask` refuses a
profile whose pool's latest reading is such a refusal that has not reset (`quota_blocked`, exit 2, nothing stored); a
newer probe reading lifts it. Every pool of a profile gates the same profiles, so choosing the shortest covering window
cannot block a profile longer than the provider itself refuses it.

### 5.4 No orphan prompt on a blocked stream (C)

A new ask (no stored record for its request ID) checks `Bridge.preview_gate` under the claim inside the append guard;
when the stream is `blocked_uncertain` it returns that status (exit 1, guidance `ask_blocked_uncertain`) and appends
nothing. A retry of an existing request ID and a paused stream keep today's behaviour.

### 5.5 Denied-empty (B)

No automatic retry: the 17 rows spent 11-497 s and up to 2.4M input tokens each, and their task effects are
unverified. The receipt guidance gains a `read_file` variant (file outside `-w`/`trustedWorkspaces`, or binary or too
large), beside the existing command variant.

### 5.6 Small leftovers

USAGE cache share reads cc's `cache_read_input_tokens` as well as `cached_input_tokens`; the USAGE summary wraps at
60 columns instead of cutting; the heaviest three come from different peers when ties allow.

### 5.7 Requirements

| ID | Requirement |
|---|---|
| R9 (owner, restated) | Narrow terminals drop POOLS columns by `POOL_WIDTH_PRIORITY`: the most static first, the pool name and the bar last. |
| R-monitor-pool-priority | The bar reaches 24 cells before FAMILY claims width; the legend and gap lines go with MARGIN; `use first` goes with FAMILY; QUOTA discloses drops in priority order. |
| R-reply-cause | Every finished not-usable ask has exactly one state (refused or failed) and one cause from 5.2; refusals are not failures in `usable_pct`. |
| R-quota-refusal-gate | A quota refusal with a relative reset writes a zero-remaining observation for the covering pool, and `diag --plan` shows that pool blocked until the reset. |
| R-ask-blocked-no-append | A new ask on a `blocked_uncertain` stream returns `blocked_uncertain` and stores no prompt. |

### 5.8 Design review (cx.astra 72, 2026-11-30) and decisions

ag pools were at 6% (rest), so one top seat reviewed. Findings and decisions:

| Finding | Decision |
|---|---|
| A prompt without a delivery may be about to be claimed; a missing claim does not prove the caller died | Taken: a live claim on the stream makes it `open`; the unproven cause is named `no_result`, not `caller_lost`. |
| `failed` and `usable_pct` change meaning silently | Kept, documented: refusals spent no reply, which is what OK% is for; the only consumers are `profile stats`, the usable line and `diag --plan` in this repository; CHANGELOG and R-usable-reply-signal say it; `replies.refused` and the cause maps are additive. |
| A blocked plan still lets the next ask spend quota | Taken: `ask` refuses before any provider call (`quota_blocked`). |
| The pool cannot be identified from the reset duration | Answered: all pools of a profile gate the same profiles, and the block lasts only as long as the provider's own refusal. |
| The 12 orphan prompts stay queued behind an unreconcilable `STARTED` turn | Deferred to [#530](https://github.com/greatgc-flow/peerhub/issues/530): an operator path to inspect and close a `STARTED` turn without a replay is a ledger change; the new guard stops new orphans. |
| A partial FAMILY names claim takes width the walk gives to the bar | Kept, documented in 5.1 with a boundary test. |
| Put workspace and command constraints in the peer's pre-turn instructions (nit) | Already in the ag role file and `explain ag-recipe`; no change. |

### 5.9 Result and release review

MECE recount after the change (same store, asks since 2026-11-23, 1,672 asks): every one of the 61 finished asks that
are not usable has exactly one state and cause. Failed 45: denied 17, quota 11, no_result 9, process_lost 4, provider 2,
config 1, timeout 1. Refused 16 (no reply spent, now outside OK%): no_delivery 12, prespawn 4. Going forward, A is gated
after the first refusal (`quota_blocked`), C cannot recur (no prompt is stored behind an uncertain turn), B gets the
`read_file` hint, D and the old E rows stay visible by cause; closing an uncertain `STARTED` turn is #530.

Release review (cx.astra; ag pools at 6%, so one seat): 74 with four defects (a queued earlier ask's refusal recorded
against this ask's profile, the third-party marker lost from a structured refusal, a long pool name hiding the bar, a
reset truncated to a whole second), all fixed with tests; follow-up 85 with one more form of the third-party marker,
fixed with a test.
