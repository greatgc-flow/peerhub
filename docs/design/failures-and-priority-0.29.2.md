# Failures and monitor priority (0.29.2, second part)

Status: **ANALYSIS DONE, DESIGN TO DETAIL, then TDD** (checkpoint 2026-11-30, handed to a new session). The 0.29.2
code of the first part is merged on `main` (4629fdca, PR #529) but **not released**: the release flow was stopped
before CI finished, no tag or draft exists. This second part ships in the same 0.29.2 release.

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
| A. Provider quota hit at runtime | 10 (ag.argon, ag.neon, 2026-11-26 22:34-23:33) | `runtime_error`: `Individual quota reached (Resets in 50m...)`; delivery left `STARTED` | agy's individual (short-window) quota was exhausted; PeerHub kept dispatching ten more asks in an hour because the error did not become a quota observation or a gate |
| B. Tool denied, reply emptied | 17 (all ag: 15 `denied_actions=['command']`, 2 `['read_file']`) | terminal `empty_response: true` | a headless agy seat composes a shell command (or reads outside `-w`) that its allow rules deny, and agy then returns nothing; nothing retries or tells the seat |
| C. Recorded, never delivered | 12 (cc.standard, one batch, 2026-11-29 00:41) | prompt records, no delivery, no control | the dispatch never claimed them (batch interrupted, cc not dispatched by policy, or a refusal before the claim); cause still to confirm from the batch and caller logs |
| D. Not started (prespawn) | 4 (ag.argon, 2026-11-25) | last evidence `prespawn_failure`, `NOT_STARTED` | adapter refused before start (era of "ag requires --writable", 0.28.4); not a reply failure but counted as one |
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
