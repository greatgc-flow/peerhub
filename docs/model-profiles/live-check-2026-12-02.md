# CLI model check, 2026-12-02

Each live probe asked for `PONG` once. Claude returned the answering model in `modelUsage`. The Codex session log confirmed the model and requested effort after a completed turn. The agy CLI log identified the selected model. These initial probes predate the final binding choices.

| CLI | Model probe results |
| --- | --- |
| Claude Code 2.1.334 | Haiku 5.5 (default), Sonnet 5.5 high, Fable 5.2 high and Opus 5.5 high returned PONG. |
| Codex 0.172.0 | GPT-6 Luna low, GPT-6.2 Sol high and xhigh, and GPT-6.2 Astra high returned PONG. The candidate `gpt-6.1-terra` at high also answered. |
| agy 1.5.21 | Neon Low, Neon Medium, `ag.neon` (Neon High) and Gemini 4 Carbon Medium returned PONG. Claude Sonnet 5.5 High got no PONG while the 3P pool was out. |
| agy 1.5.21 candidates | `gemini-4-hydrogen-medium`, `gemini-4-hydrogen-high`, `gemini-pro-orchestrator-argon` and `gemini-pro-orchestrator` all returned PONG. |

The [hard profile benchmark](../benchmarks/profiles-hard-2026-11-10/task.md) ran in agy plan mode without tools. Each candidate ran once. The timings describe these runs and do not rank the models.

| Model | Score | Approximate elapsed time |
| --- | --- | --- |
| `gemini-4-hydrogen-high` | [100/100](../benchmarks/profiles-hard-2026-11-10/runs/ag-hydrogen-high-r2.md) | 1 minute |
| `gemini-pro-orchestrator-argon` (candidate) | 100/100 | 4 minutes |

`ag.hydrogen` uses Hydrogen High as the opt-in top tier for hard read-only analysis, design or review. Its declared Gemini pool mapping is unverified. See the [benchmark results](../benchmarks/profiles-hard-2026-11-10/runs/results.txt) for the recorded Hydrogen run.

## Codex 0.173.0 recheck (later the same day)

Codex updated from 0.172.0 to 0.173.0. `codex debug models` listed every configured cx model (`gpt-6-luna`, `gpt-6.2-sol`, `gpt-6.2-astra`). `python -m tools.model_ping --peer cx` returned PONG at Luna low, Sol high and xhigh, and Astra high. Installed versions at this check were Claude Code 2.1.334, agy 1.5.21 and Codex 0.173.0.

## agy 1.5.22 log check

An archived agy 1.5.22 CLI log records `Resolving model gemini-4-hydrogen-medium` alongside the backend model override.
The model ping reader accepts that record and the 1.5.21 selection line. The lead's 1.5.22 pings for the revised bindings are recorded below.

## 3P catalog (Claude through agy)

The installed agy 1.5.21 catalog lists `claude-opus-5-5` and `claude-sonnet-5-5`, each at low, medium and high. The 3P pool (`3P-5H`, `3P-7D`) was out on 2026-12-02, so no PONG was possible. `ag.sonnet` (`claude-sonnet-5-5-medium`) and `ag.opus` (`claude-opus-5-5-medium`) carry "PONG pending" until the pool resets. The former `ag.deepthink` binding (`claude-sonnet-5-5-high`) completed 3 reviews with 100% OK. The pool mapping stays unverified.

The lead's `ag.opus` probe on agy 1.5.22 logged selection of `claude-opus-5-5-medium`. The provider refused the turn with `RESOURCE_EXHAUSTED` (429), "Third-party quota reached". The probe remains PONG pending on 3P quota.

## Profile stats, 2026-12-02

`ag.neon` (`gemini-4-neon-high`): 237 asks, OK 94%, P50 1 min 54 s. Its hard benchmark scored a full 100 (see the [results](../benchmarks/profiles-hard-2026-11-10/runs/results.txt)).

## Packaged binding evidence

The table records the owner-approved bindings selected in defaults revision `2026-12-02.6` and the
lead's `tools.model_ping` results from December 2. The effort column records the requested setting
or the model slug's suffix. The lead confirmed models for Claude Code and agy, and models and effort
for Codex. The Sol high probe above applies to `cx.deepthink`, which inherits the Sol model from
`cx.effort` and overrides its medium effort. The December 1 check recorded Haiku low flag acceptance.
[December 1 live check](live-check-2026-12-01.md) · [Effort-review results](../benchmarks/effort-review-2026-12-02/README.md#results)

<!-- BEGIN GENERATED archived-live-check -->

| Profile | Model | Effort | Checked | Probe |
| --- | --- | --- | --- | --- |
| cc.standard | claude-haiku-5-5 | low | 2026-12-02 | PONG |
| cc.effort | claude-sonnet-5-5 | medium | 2026-12-02 | PONG |
| cc.deepthink | claude-opus-5-5 | medium | 2026-12-02 | PONG pending |
| cc.fable | claude-fable-5-2 | medium | 2026-12-02 | PONG |
| cx.standard | gpt-6-luna | low | 2026-12-02 | PONG |
| cx.effort | gpt-6.2-sol | medium | 2026-12-02 | PONG |
| cx.deepthink | gpt-6.2-sol | high | 2026-12-02 | PONG |
| cx.astra | gpt-6.2-astra | medium | 2026-12-02 | PONG |
| ag.standard | gemini-4-hydrogen-low | low | 2026-12-02 | PONG |
| ag.effort | gemini-4-hydrogen-medium | medium | 2026-12-02 | PONG |
| ag.deepthink | gemini-4-neon-medium | medium | 2026-12-02 | PONG |
| ag.neon | gemini-4-neon-high | high | 2026-12-02 | PONG |
| ag.hydrogen | gemini-4-hydrogen-high | high | 2026-12-02 | PONG |
| ag.sonnet | claude-sonnet-5-5-medium | medium | 2026-12-02 | PONG pending |
| ag.opus | claude-opus-5-5-medium | medium | 2026-12-02 | PONG pending |

<!-- END GENERATED archived-live-check -->
