# Review effort benchmark, 2026-12-02

## Purpose

The [hard profile benchmark](../profiles-hard-2026-11-10/README.md) clustered most tested model and effort configurations at 98–100. This suite tests whether lowering the reasoning effort on the same model costs review quality. Each module has a public contract, six independent defects and three pieces of correct code that can attract false findings.

## Method

Send [prompt.md](prompt.md) with exactly one numbered module in place of `{{MODULE}}`. Start a fresh session for each run, disable tools, and give reviewers only the rendered prompt. Keep the key, verifier, prior replies and the benchmark worktree out of reviewer context. Keep the model, CLI version, timeout and other settings fixed within each pair.

| Profile | Model family | Higher effort | Lower effort |
|---|---|---|---|
| `cc.effort` | Sonnet | high | medium |
| `cx.deepthink` | Sol | xhigh | high |
| `ag.deepthink` | Hydrogen | high | medium |
| `cc.deepthink` | Opus | xhigh | high |

Run at least three paired rounds per task, with one fresh run at each effort in every round. Alternate which effort goes first. Record the task, pair, round, resolved model and effort, CLI version, wall time and quota used with its provider-reported unit for every run. Mark quota unavailable when the provider does not report it.

Lower the effort only when it loses no defects across the paired rounds. For every task and round, the set of defect IDs found at lower effort must include every ID found at higher effort. Keep false findings and scores alongside those sets to show changes in review precision.

## Scoring

The grader scores the first 12 well-formed `FINDING` lines. An exact decoy line counts as a false finding. A line within two lines of a defect range credits the closest defect, with ties resolved in key order. A repeat hit or a finding outside all ranges counts as false. The reply's severity and sentence are required by the prompt, and points come from the key's class. Grading uses the source line and leaves interpretation of the sentence to the reader.

Each SAFETY defect earns 15 points and each EDGE defect earns 10. Each false finding costs 5 points. The grader floors the raw total at zero and scales the 75-point maximum to 100, rounded to the nearest integer.

## How to run

Run from this directory with Python 3.11 or later. Change `render_budget` to `settings_overlay` or `parcel_events` to generate another task. Number every source line, including blank lines.

```text
python -c "from pathlib import Path; src = Path('tasks/render_budget.py').read_text(encoding='utf-8'); numbered = '\n'.join(f'{n:3} | {line}' for n, line in enumerate(src.splitlines(), 1)); template = Path('prompt.md').read_text(encoding='utf-8'); Path('prompt.txt').write_text(template.replace('{{MODULE}}', numbered), encoding='utf-8', newline='\n')"
python grade.py render_budget reply.txt
```

Submit the generated `prompt.txt` contents verbatim and save the reviewer reply as UTF-8. Use `grade_reply(load_key()[task], reply).matched` from `grade.py` to collect defect IDs locally for the paired comparison.

The local checks require only the standard library and spend no provider quota.

```text
python grade.py --selftest
python verify_defects.py
```

## Results

### Stage 1 (2026-12-02): one run per task per setting, 48 runs

Installed CLIs: Claude Code 2.1.334, Codex 0.173.0, agy 1.5.21. Each run was one `peerhub ask` in its own empty folder
(the reviewer never saw the key), with `--model` and `--effort` overrides (ag effort is part of the model slug). The
machine was under heavy load (CPU near 100%), so the times are relative, not absolute. Raw grades:
[`results-stage1.txt`](results-stage1.txt); every finding outside a seeded defect range:
[`out-of-key-findings-stage1.txt`](out-of-key-findings-stage1.txt).

| Setting | Defects found (of 18) | Mean score | Mean time per run |
| --- | --- | --- | --- |
| Sonnet 5.5 low / medium / high | 18 / 18 / 18 | 84.3 / 95.7 / 100 | 0.4 / 0.5 / 0.4 min |
| Opus 5.5 low / medium / high / xhigh | 18 / 18 / 18 / 18 | 95.3 / 93.0 / 93.3 / 100 | 0.2 / 0.4 / 1.1 / 3.0 min |
| GPT-6.2 Sol low / medium / high / xhigh | 18 / 18 / 18 / 18 | 95.3 / 97.7 / 95.7 / 100 | 0.5 / 0.7 / 0.8 / 1.0 min |
| Gemini 4 Neon low / medium / high | 18 / 18 / 18 | 100 / 100 / 100 | 0.8 / 1.5 / 3.0 min |
| Gemini 4 Hydrogen medium / high | 18 / 18 / 18 | 100 / 100 | 0.6 / 1.7 min |

**Finding: recall is saturated.** Every setting found every seeded defect, so this task set cannot show an effort
loss either. Score differences come only from findings outside the key, and those are not reliable penalties: most
are a second finding on an already matched defect, and one class (`render_budget`: `inspect` with an older timestamp
moves `updated_ms` backwards, reported by four runs at different efforts) looks like a real defect the author did not
seed. Under the decision rule no effort may be changed on this evidence; only time separates the settings (higher
effort costs 1.5-4x the time with no recall gain on modules of this size).

**Next (stage 2):** a harder task set: larger modules (500+ lines), defects that need cross-function reasoning, more
decoys, the out-of-key findings above adjudicated into the key, and duplicates on a matched defect not counted as
false. Pairs limited to the decisions at stake: Sonnet medium vs high (cc.effort), Sol high vs xhigh (cx.deepthink),
Opus high vs xhigh (cc.deepthink), Hydrogen medium vs high (ag.deepthink).

## Earlier evidence for the packaged efforts

- Claude Code recorded Sonnet, Opus and Fable high runs in the [hard benchmark](../profiles-hard-2026-11-10/runs/results.txt) and [regex benchmark](../profiles-top-2026-11-10/runs/results.txt). The [December 1 live check](../../model-profiles/live-check-2026-12-01.md) records acceptance of the effort flag. The answering model is visible in `modelUsage`. The reasoning budget is unverified.
- Codex completed turns at the packaged settings in the [December 2 live check](../../model-profiles/live-check-2026-12-02.md). GPT-6.2 Astra at ultra [timed out on one probe](../../model-profiles/live-check-2026-12-01.md). The published [November 8 comparisons](../profiles-2026-11-08.md) used earlier bindings.
- The [hard benchmark](../profiles-hard-2026-11-10/runs/results.txt) records Neon Medium at 98/100 and High at 100/100, and Hydrogen Medium at 98/100 in 58 seconds and High at 100/100. Hydrogen High's [top regex run](../profiles-top-2026-11-10/runs/results.txt) scored 18/115. These samples cover the indicated tasks and bindings.
- The ag Claude Sonnet Medium and Opus High choices remain unmeasured. The [December 2 catalog](../../model-profiles/live-check-2026-12-02.md#3p-catalog-claude-through-agy) lists both settings and records the 3P quota block.
