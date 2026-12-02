# CLI model check, 2026-12-02

Each live probe asked for `PONG` once. Claude returned the answering model in `modelUsage`. The Codex session log confirmed the model and requested effort after a completed turn. The agy CLI log identified the selected model.

| CLI | Model probe results |
| --- | --- |
| Claude Code 2.1.334 | `cc.standard` (Haiku 5.5), `cc.effort` (Sonnet 5.5 high), `cc.fable` (Fable 5.2 high) and the former Opus 5.5 high binding returned PONG. |
| Codex 0.172.0 | `cx.standard` (GPT-6 Luna low), `cx.effort` (GPT-6.2 Sol high), `cx.deepthink` (GPT-6.2 Sol xhigh) and `cx.astra` (GPT-6.2 Astra high) all returned PONG. The candidate `gpt-6.1-terra` at high also answered. |
| agy 1.5.21 | `ag.standard` (Neon Low), `ag.effort` (Neon Medium), Gemini 4 Neon High and Gemini 4 Carbon Medium all returned PONG. The former Claude Sonnet 5.5 High binding got no PONG while the 3P pool was out. |
| agy 1.5.21 candidates | `gemini-4-hydrogen-medium`, `gemini-4-hydrogen-high`, `gemini-pro-orchestrator-argon` and `gemini-pro-orchestrator` all returned PONG. |

The [hard profile benchmark](../benchmarks/profiles-hard-2026-11-10/task.md) ran in agy plan mode without tools. Each candidate ran once. The timings describe these runs and do not rank the models.

| Model | Score | Approximate elapsed time |
| --- | --- | --- |
| `gemini-4-hydrogen-high` | [100/100](../benchmarks/profiles-hard-2026-11-10/runs/ag-hydrogen-high-r2.md) | 1 minute |
| `gemini-pro-orchestrator-argon` (candidate) | 100/100 | 4 minutes |

`ag.hydrogen` uses the Hydrogen High binding for one final-check seat before release or merge. Its declared Gemini pool mapping is unverified. See the [benchmark results](../benchmarks/profiles-hard-2026-11-10/runs/results.txt) for the recorded Hydrogen run.

## Codex 0.173.0 recheck (later the same day)

Codex updated from 0.172.0 to 0.173.0. `codex debug models` still lists every configured cx model (`gpt-6-luna`, `gpt-6.2-sol`, `gpt-6.2-astra`). `python -m tools.model_ping --peer cx` answered with the requested model and effort for `cx.standard` (gpt-6-luna/low), `cx.effort` (gpt-6.2-sol/high), `cx.deepthink` (gpt-6.2-sol/xhigh) and `cx.astra` (gpt-6.2-astra/high). Installed versions at this check: Claude Code 2.1.334, agy 1.5.21, Codex 0.173.0.

## agy 1.5.22 log check

An archived agy 1.5.22 CLI log records `Resolving model gemini-4-hydrogen-medium` alongside the backend model override.
The model ping reader accepts that record and the 1.5.21 selection line. The 1.5.22 live profile pings are pending.

## 3P catalog (Claude through agy)

The installed agy 1.5.21 catalog lists `claude-opus-5-5` and `claude-sonnet-5-5`, each at low, medium and high. The 3P pool (`3P-5H`, `3P-7D`) was out on 2026-12-02, so no PONG was possible. `ag.sonnet` (`claude-sonnet-5-5-medium`) and `ag.opus` (`claude-opus-5-5-high`) carry "PONG pending" until the pool resets. The former `ag.deepthink` binding (`claude-sonnet-5-5-high`) completed 3 reviews with 100% OK. The pool mapping stays unverified.

## Profile stats, 2026-12-02

The former Gemini 4 Neon High seat recorded 237 asks, OK 94%, and P50 1 min 54 s. It scored 100 in the [hard benchmark](../benchmarks/profiles-hard-2026-11-10/runs/results.txt). In [effort-review stage 1](../benchmarks/effort-review-2026-12-02/README.md#results), Neon High used 2.2× Neon Medium's output tokens with the same defect recall and score. Hydrogen Medium and Neon Medium cover Gemini review at the hard and lower-cost tiers.

## Packaged binding evidence

The Hydrogen profiles use the exact candidate results above. The effort column records the
requested setting or the model slug's suffix. The `cc.deepthink` medium PONG is pending. The
[effort review](../benchmarks/effort-review-2026-12-02/README.md#results) records the rationale for medium.
The `cx.deepthink` high binding uses the `cx.effort` probe from 2026-12-02, which returned PONG
with the same model and effort on Codex 0.173.0.

| Profile | Model | Effort | Checked | Probe |
| --- | --- | --- | --- | --- |
| cc.standard | claude-haiku-5-5 | default | 2026-12-02 | PONG |
| cc.effort | claude-sonnet-5-5 | high | 2026-12-02 | PONG |
| cc.deepthink | claude-opus-5-5 | medium | 2026-12-02 | PONG pending |
| cc.fable | claude-fable-5-2 | high | 2026-12-02 | PONG |
| cx.standard | gpt-6-luna | low | 2026-12-02 | PONG |
| cx.effort | gpt-6.2-sol | high | 2026-12-02 | PONG |
| cx.deepthink | gpt-6.2-sol | high | 2026-12-02 | PONG |
| cx.astra | gpt-6.2-astra | high | 2026-12-02 | PONG |
| ag.standard | gemini-4-neon-low | low | 2026-12-02 | PONG |
| ag.effort | gemini-4-neon-medium | medium | 2026-12-02 | PONG |
| ag.deepthink | gemini-4-hydrogen-medium | medium | 2026-12-02 | PONG |
| ag.hydrogen | gemini-4-hydrogen-high | high | 2026-12-02 | PONG |
| ag.sonnet | claude-sonnet-5-5-medium | medium | 2026-12-02 | PONG pending |
| ag.opus | claude-opus-5-5-high | high | 2026-12-02 | PONG pending |
