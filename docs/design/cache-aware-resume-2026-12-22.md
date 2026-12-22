# Cache-aware resume estimate and lead nudge (#1295)

Status: Active. Build **part 1 (resume estimate)** first: it replaces advice that is wrong today. Part 2 (lead line) is separate and useful alone.

## Problem
- `resume_costly` fires when the last turn's input passes 500k (`peerhub/extensions/stream_health.py:28`, `:56`). It ignores price, model, idle time and context size.
- That input sums every model call in the turn. It is not the context size.
- Nothing says a resume after the cache lifetime rewrites the context. Nothing tells a lead that its own cache is about to expire.

## What the code does today
- `PEERHUB_REVIEW_RESUME_INPUT_TOKENS` overrides 500k; bad or negative values fall back to it (`stream_health.py:31-37`). A separate 5M flag, `review_resume_advised`, also exists (`:27`, `:55`).
- `last_turn_cost(conn, delivery_id)` returns the turn's input tokens and the stored per-call context `last_input_tokens` (`stream_health.py:40-56`).
- That context exists for cc and ag, not cx (`session_receipts.py:200-220`; `tests/communication/e2e/test_stream_health.py:106`).
- A retained cx session's context can be read from its rollout file with `rollout_context` (`monitor_sessions.py:448-479`).
- The usage contract says what a receipt counts (`usage_normalization.py`, `usage_scope`): cc counts one ask, also in rows stored before [that change](cc-usage-per-ask-2026-12-22.md). cx counts the session, so one turn is the delta from the previous delivery and a fresh session starts at zero (`ask_budgets.ask_delivery_tokens`). The estimate has no rule of its own.
- Advice appears after an ask (`ask.py:708-711`, `ask_cmd.py:1041-1047`), in `ask --dry-run` (`ask.py:1746-1750`) and in `diag health` (`stream_health.py:405-406`).
- `session list` shows only a context percent and its age (`session_cmd.py:76-82`, `:136-137`).
- A session is selected only if its binding (profile, model, effort, workspace) matches (`bridge_sessions.py:167`, `:186`; `cli_runtime.py:407-420`).
- The stored model is null without `--profile` or `--model` (`cli_runtime.py:173-196`, `:422-424`).
- `[model_rates]` has `input`, `cached` and `output` prices with source and date, keyed by model id (`model-defaults.toml:574-740`, `profiles.py:226-258`). `cached` / `input` already is the read multiplier. There is no lifetime or write fact.
- Lead rows carry context tokens, sample time, model and state (`lead_sessions.py:716-723`). `diag --plan` shows the newest lead's context only (`diag_plan_view.py:317-328`, `:818`); monitor shows `LEAD N context` (`monitor_document.py:365`).

## Decisions
1. **Add only lifetime and write price to data.** `model-defaults.toml` gets `[cache.<runtime kind>]` tables, layered and validated like `[model_rates]`. The read price stays in `model_rates`.
   - `[cache.cc]`: `ttl_seconds=3600`, `write=2.0`, `after_ttl="cold"`, `source="https://code.claude.com/docs/en/prompt-caching"`, `checked="2026-12-22"`.
   - `[cache.cx]`: `ttl_seconds=1800`, `write=1.25`, `after_ttl="unknown"`, `source="https://developers.openai.com/api/docs/guides/prompt-caching"`, `checked="2026-12-22"`.
2. **A missing fact is silent.** No table, key, stored model, model rate, C, T or R means no estimate. The estimate catches every error and returns nothing, so it can never lose an ask's reply (it runs after the provider turn, `ask.py:706-711`).
3. **No ag entry.** Gemini's lifetime is best effort "up to" 24 h, and the issue doubts ag's usage label.
4. **`after_ttl="unknown"` for cx.** The issue measured 97% cache reads after 1-3 h. Past the lifetime, compute both warm and cold. Advise fresh only if even warm resume is 2x dearer; advise resume only if even cold resume is 2x cheaper.
5. **Cost model.** All prices are per million tokens at list rates.
   - `r` = `cached` rate, `wp` = `write` x `input` rate, `n` = max(1, round(T / C)).
   - C = stored context. T = last turn total input. R = median of (input - cache read) over first turns.
   - warm(S) = n x S x r. cold(S) = S x wp + (n-1) x S x r.
   - resume X = warm(C) or cold(C). fresh Y = cold(R). Output and new prompt text are common to both and left out.
   - The store has no call count, so `n` is inferred from T / C.
6. **Where C comes from.** cc: stored `last_input_tokens`. cx: `rollout_context(conn, peer, binding_json, vendor_session_id, default_root, None)["last_input_tokens"]`, which checks the session's `codex_root_key` against the default root or the peer's account. This C feeds only the estimate; health `context_tokens` stays as it is.
7. **R** uses the newest 50 deliveries with the same `peer_id` whose session snapshot mode is `fresh`, with measured counters. Fewer than 5 means silent.
8. **Idle and state.** Idle = now - `observed_at` of the telemetry of the session's **last** delivery. Warm if idle < ttl. No telemetry on that delivery, negative idle, or a LOST or non-resumable session means silent.
9. **cc 5-minute writes.** Take `cache_write_5m` and `cache_write_1h` from the last turn's usage factors; a cc receipt counts that ask, so nothing is subtracted. Silent only if the configured `ttl_seconds` > 300, 5m is > 0 and 1h is 0. A missing counter does not silence.
10. **Advise at 2x.** `fresh` when X >= 2Y; `resume` when Y >= 2X; else no verdict. Never switch automatically.
11. **Code shape.** A new `peerhub/extensions/cache_estimate.py` holds the pure cost function and `session_estimate(conn, delivery_id, layers, now, fresh_sizes)`, which gathers the facts. `fresh_sizes` is a dict the caller passes in; `session_estimate` caches R there by `peer_id`. `last_turn_cost` gains `workspace=None` and calls it. It always returns:
    - `estimate`: null, or `{unit, state: warm|cold|unknown, idle_seconds, resume_low, resume_high, fresh, verdict: fresh|resume|null}`. Low equals high except in `unknown`.
    - `resume_estimate`: null, or the text `resume ~$0.64 (warm, idle 12m) | fresh ~$0.53`. In `unknown`: `resume ~$0.64..$2.20 (idle 2h00m) | fresh ~$0.53`.
    - Money has two decimals (`<0.01` below half a cent); credits print as `~12.00 cr`.
    - `estimate` and `resume_estimate` are also null in the default health facts.
12. **Where it shows.**
    - `ask --dry-run`: both keys inside `peer_resume_budget`.
    - `session list` only, not `show`: every `list` row has the `resume_estimate` key; null when unknown or not resumable (`session_cmd.py:211`). Print it after the `ctx` suffix. `session_estimate` reads `vendor_session_id` itself, so the list query does not select it. Load layers once from the current directory and compute R once per peer.
    - `diag health`: uses the ask workspace's layers, as `turn_budget` does (`stream_health.py:353-354`). Dry-run and after-ask use the ask workspace too.
    - After an ask and in `diag health`, print when `resume_costly` is true. With an estimate verdict: `resume_costly: <estimate text>; consider --fresh`. With the env override: today's text with the token count, then the estimate if there is one.
13. **`resume_costly` keeps its name and type.** It is true when the verdict is `fresh`. With a valid env override it is exactly `T > threshold` as today, and `verdict` is null.
14. **Lead line (part 2), cc leads only.** A lead qualifies if `alive is True`, state is not `busy` (null qualifies), context >= 100k, its model has a rate, and `ttl - min(15m, ttl/4) <= idle <= 24h`. Idle = now - `context_at`. Take the qualifying lead with the largest context:
    - Before expiry: `LEAD <id> 210k, cache ends in 12m: compact if pausing (~$0.04, then ~$1.68)`.
    - After: `LEAD <id> 210k, cache expired 40m ago: hand off, start fresh (next ~$1.68)`.
    - Any error while building the line (layers, rates, `[cache]`) leaves `cache_line` unset; both commands still render.
    - `decision_environment` builds it from its lead sessions and the current directory's layers, and sets `lead["cache_line"]` only when there is one. Its three callers do not change.
    - When `cache_line` exists, `diag --plan` drops `| lead N context` from HOST and prints `cache_line` on its own line directly below. Monitor shows the note as one space plus `cache_line`, in place of the ` LEAD   N context` note. So there is never a second line, and the short-screen rule (`monitor_document.py:506-507`) needs no change.
    - `diag --plan --json` carries `decision.lead.cache_line` (`diag_plan_view.py:619`). `--monitor summary` does not. Text shows it only when the board shows (`:814-818`).
    - A lead compacted after its sample must stay silent: today the old sample survives (`lead_sessions.py:618-639`). Add `compacted_since_sample: true` to the lead session, only when true, and skip such a lead.
    - No "once per state" memory: the line stays while the condition holds. It mainly helps a person watching the monitor.

## Existing users: visible changes (all on by default)
- `resume_costly` no longer means "over 500k". cc and cx warn only when fresh is 2x cheaper.
- Sessions started without `--profile` or `--model`, or with a model id that has no `[model_rates]` entry, get no estimate and no `resume_costly` warning unless the env override is set. A plain `peerhub ask cc "..."` is one. ag and API peers are the same.
- Setting the env variable restores the old rule. An invalid value is now ignored (estimate used), not read as 500k.
- `review_resume_advised` (5M) is unchanged.
- New `estimate` and `resume_estimate` keys in dry-run and `diag health`, and in the ask result when resuming is costly (`resume_costly` or `review_resume_advised`); `resume_estimate` in `session list`.
- Part 2 changes the lead text in `diag --plan` and monitor when a lead qualifies, and can add the `cache_line` and `compacted_since_sample` JSON keys.
- API-key or usage-credit cc users get a 5 min lifetime. They override `[cache.cc]` (ttl 300, write 1.25, own source and date). Without that override their 5-minute writes silence the estimate, so they get no `resume_costly` warning.

## Failure and race cases
- Ask running on the session: its delivery is last and has no telemetry, so silent. Older telemetry is never used instead; that would overstate idle.
- Rollout half written: the reader drops the partial last line (`lead_sessions.py:545`). Unreadable, compacted or mismatched: silent.
- A cx counter reset gives no delta (`ask_budgets.ask_tokens`), so no T and no estimate.
- Session used outside PeerHub: cc idle and C are stale. Accepted; the line shows the idle time it assumed.
- A CLI upgrade can drop the cache and cannot be detected: the stored CLI version is null (`session_receipts.py:304`).
- A fresh session may need to re-read more than the median. Correctness and independent review come first.

## Tests first
In `tests/communication/package/test_cache_estimate.py`, with rates input 4, cached 0.2, write 2.0, R=48k. No test calls a provider. All fail today except the valid-override half of `test_env_values` and `test_broken_config_keeps_reply`, which guard the change.

| Test | Proves |
| --- | --- |
| `test_warm_large_context_advises_fresh` | C=600k, T=9.6M: X=1.92, Y=0.528, `fresh` |
| `test_under_2x_gives_no_verdict` | C=200k, T=3.2M (ratio 1.2): not costly (500k rule says costly) |
| `test_cold_flips_to_fresh` | same C and T, idle 3601 s: X=2.2, `fresh` |
| `test_small_context_advises_resume` | C=100k, T=100k: `resume` |
| `test_read_rate_moves_break_even` | C=300k, T=4.8M: none at cached 0.2, `fresh` at 0.4 |
| `test_boundaries` | exactly 2x advises; idle equal to ttl is cold |
| `test_unknown_after_ttl_needs_both_bounds` | cx past ttl shows a range; advises only if both bounds agree |
| `test_missing_fact_is_silent` | each of ttl, write, rate, C, T, R (4 samples), model removed |
| `test_stale_or_dead_session_is_silent` | negative idle, LOST, last delivery without telemetry |
| `test_t_is_the_delta_of_two_deliveries` | cx: stored cumulative counters give the right T; the raw total would not |
| `test_cc_counters_are_the_asks_own` | cc, old and new label: T is the receipt, not a difference |
| `test_cc_five_minute_writes` | a 5m-only turn is silent, also after a larger one; ttl=300 override gives an estimate |
| `test_cx_context_from_rollout` | rollout supplies C for default and account roots; wrong key is silent; health `context_tokens` stays null |
| `test_env_values` | valid: old rule, stderr and `health_line` still warn; invalid: estimate used |
| `test_prints_only_when_costly` | after-ask and health print on `fresh`, stay quiet on `resume` |
| `test_broken_config_keeps_reply` | bad `[cache]` or `[model_rates]`: the ask returns its reply; in part 2, `diag --plan` and `monitor` still render |
| `test_dry_run_and_session_list` | texts and JSON keys; `show` unchanged; no runtime call |
| `test_one_lead_line` | two qualify, one line; busy, compacted, small, early give none; ttl=300 window; both texts; each printed line at most 80 characters |

Update `tests/communication/package/test_peer_resume_budget.py:30-32`: it expects `resume_costly` true with no price or context, and compares the whole dict. Its override test (`:40-56`) stays.

**Backtest** (acceptance): `tools/cache_backtest.py` opens a store read-only, with one fixture-store test.
- For each resumed cc turn it uses only facts known before the turn (previous C, T, `n`; idle to the `session_call` `started_at`). It reports verdict counts and modelled X - Y saving, labelled as modelled.
- It reports silent turns by reason, including no model, no rate and no turn input.
- **Result on 2026-12-23** (copy of one store, 818 MB, cc usage per ask): GATE PASS. Of 566 resumed cc turns, 131 had an estimate: `resume` 94, no verdict 35, `fresh` 2 (2%, limit 20%). Silent turns: no turn input 356 (older rows have no usage), no rate 49, no context 14, no model 14, no fresh size 2.
- **What it is worth:** following the two `fresh` verdicts would have saved a modelled 1.15 USD, so the advice rarely pays by itself. The warm and cold prediction does match the measured uncached input per cc turn: median 6k tokens under 5 minutes idle (101 turns), 15k at 5-30 minutes (52), 26k at 30-60 minutes (3), but 912k at 1-3 hours (3) and 770k above (2). The cold groups are very small.
- Cost: `fresh_size` takes 72-116 ms on the first read of that store and 7-14 ms after it.
- For cc and cx, per idle bucket, it reports measured uncached input next to the predicted warm, cold or unknown state.
- cx verdicts are not backtested, because past contexts are not stored. **cx advice ships unbacktested.**
- Run `python -m tools.cache_backtest PATH_TO_core.db`. Only `GATE PASS` (exit 0) allows the wiring; `GATE FAIL` is exit 1, and no estimated cc turn or no store is exit 2.

## Order of work
1. Part 1a: `[cache]` data with loader, and the pure cost function with its tests. These two can run in parallel.
2. Part 1b: `session_estimate` and the backtest. Run it on a real store before wiring. Stop and revisit `n` if `fresh` fires on more than 20% of cc turns that have an estimate (a chosen limit, not a measured one).
3. Part 1c: wire `last_turn_cost`, health, dry-run, `session list`, advisory. One PR with 1a and 1b.
4. Part 2: lead line, a second PR. It needs only 1a, so it can run in parallel with 1b and 1c.
5. The `lead.md` guidance needs no code and can merge at any time.

## Left out
- Keep-alive pings: subscription draw is unknown and Gemini gives no guarantee. Measure first.
- ag, ca, oa, ga estimates: no trusted context or usage, or no session to resume.
- cx lead line: its lead reading has no model (`monitor_activity.py:574-576`), so no rate.
- Per-model `[cache]` entries: each provider has one write price today.
- Storing a model-call count: would replace `n = T / C`; needs a telemetry change.
- Output cost, quota or PACE effect, automatic `--fresh`, and any change to the HEAVY turn budget.

## Documents to update
- `docs/roles/lead.md` (guide): compact at a task boundary and before a long wait; keep model and effort for a session; batch tool calls; resume for follow-up on the same files; start fresh for a new task or independent review.
- `docs/config-hierarchy.md`: add `[cache.<runtime kind>]` beside model rates (`:161`); rewrite the env variable line (`:324`).
- `docs/requirements.md`: rewrite row `R-resume-costly` (`:412`); add `R-cache-estimate` (and, with part 2, `R-lead-cache-line`) naming the tests above.
- `changelog.d/cache-aware-resume.md`: the visible changes above.
- `docs/design/README.md`: link this file.
- `peerhub guide` text (`peerhub/cli/guide.py`): no change; it has no resume advice to correct.
