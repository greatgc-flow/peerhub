# Review effort benchmark, 2026-12-02

## Purpose

The [hard profile benchmark](../profiles-hard-2026-11-10/README.md) clustered most tested model and effort configurations at 98–100. This suite tests whether lowering the reasoning effort on the same model costs review quality. Each module has a public contract, six independent defects and three pieces of correct code that can attract false findings.

## Method

Send [prompt.md](prompt.md) with exactly one numbered module in place of `{{MODULE}}`. Start a fresh session for each run, disable tools, and give reviewers only the rendered prompt. Keep the key, verifier, prior replies and the benchmark worktree out of reviewer context. Keep the model, CLI version, timeout and other settings fixed within each pair.

The original benchmark paired the following settings.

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
seed. Stage 1 alone was insufficient for an effort change under the decision rule. Higher effort cost 1.5–4× the time
with no recall gain on modules of this size.

Neon High used 2.2× Neon Medium's output tokens. Both found all 18 seeded defects and scored
100. The packaged profiles keep both review settings. Hydrogen Medium also found 18/18
and scored 100 in stage 1. [Current bindings](../../model-profiles/live-check-2026-12-02.md#packaged-binding-evidence)

The owner set `cc.deepthink` to Opus 5.5 medium as a qualitative choice on 2026-12-02. Stage 1
medium and high found all 18 defects and averaged scores of 93.0 and 93.3 at 1.52k and 1.85k
output tokens per review. Shen et al. found Opus 5.5 medium non-inferior to high on false
acceptance within a 15-percentage-point margin across their patch reviews, with a 20% lower
cost. [Shen et al., arXiv:2611.33639](https://arxiv.org/abs/2611.33639)

**Stage 2 proposal:** a harder task set: larger modules (500+ lines), defects that need cross-function reasoning, more
decoys, the out-of-key findings above adjudicated into the key, and duplicates on a matched defect not counted as
false. The original proposal paired Sonnet medium and high, Sol high and xhigh, Opus high and xhigh, and
Hydrogen medium and high.

### Stage 2 design (2026-12-02): why and how

Research before stage 2 (sources read in full text; numbers quoted from the papers):

| Source | What it shows | Used for |
| --- | --- | --- |
| PROBE, arXiv 2610.35987 | 2,457 real maintainer-fixed bugs in 20 repos: the best run reaches under 21% recall and at most 8.1% precision; only 57-63% of one run's findings recur in another run, while recall varies little across runs (SD 0.48-0.66 pp); GPT-5.6 Luna recall 5.3% at low effort vs 17.3% at xhigh ($8 vs $131), precision flat | real, non-local defects; many-to-many matching (duplicates count once); effort mainly moves recall |
| CRBugBench, arXiv 2610.13668 | 1,000 historical bugs with their introducing PRs; best agent 71.9% within its top-5 comments; bugs visible in the diff are found far more often (OR 2.62); Luna detection about 36% at low vs 57% at max effort, at 23x the cost | non-local defects are the discriminating ones; cost per found defect |
| SWR-Bench, arXiv 2509.01494 | 1,000 PRs with full repository context; runs of one model find different subsets; aggregating several reviews raises F1 by up to 43.67% | several runs per setting |
| Shen et al., arXiv 2611.33639 | Effort levels on 90 patch reviews, preregistered: Opus 5.5 false success .67 at low vs .45 at high (exact McNemar p = .0009); medium non-inferior to high on false success (15 pp margin) and 20% cheaper (short of the preregistered 30%) | paired tests, non-inferiority margin, Holm correction |
| Sun et al., arXiv 2610.34491 | Top effort costs up to 42x on tasks every level solves; escalating effort only after a verified failure matches or beats fixed top effort at lower cost for most, not all, models | a "start lower, escalate" policy is a valid outcome |
| Just et al., FSE 2014 | 73% of real faults couple to common mutants; 27% do not | seeded defects follow real bug patterns, not single-token mutants |
| SWE-Bench Illusion, arXiv 2506.12286; LiveCodeBench, arXiv 2403.07974 | Models recall buggy locations of published benchmarks; scores drop on problems after the training cutoff | tasks are fresh and kept private |

Stage 1 saturated for the reasons these sources predict: small single-file modules, local defects, 18 binary items,
and a reply format that announced the categories. Stage 2 therefore uses:

- **Tasks**: new multi-file packages (3-6 files, 600-1,500 lines) with documented behaviour, 5-8 defects each, at
  least 60% non-local (cross-function, stateful, concurrency, security, resource, error path), 3-5 decoys. Each defect
  has a test that fails as shipped and passes with its minimal reference fix; each decoy has a passing test. Packages,
  key and fixes are kept in an offline private archive (contamination); this folder keeps only the method, the tools and
  aggregated results.
- **Prompt**: no defect count and no categories; findings as `FINDING <file>:<line> <sentence>`.
- **Grading**: location window first, then a semantic judge from a family not under test; one defect matched by
  several findings counts once and the extra findings are not false. A finding outside the key counts as a real
  defect only when a failing test is produced for it and a cross-family reviewer agrees; it is then added to the key
  and every run is regraded.
- **Pilot**: 6 packages, 3 settings, 2 runs per package and setting, to calibrate difficulty (target recall 30-70%) and measure how
  often two settings disagree on a defect.
- **Full run (after the quota windows reset)**: size from the pilot's disagreement rate (about 150 defects detect a
  10 pp recall gain when about 20% of defects split the settings); 3 runs per setting; decision pairs Sonnet medium vs
  high, Opus high vs xhigh, Sol high vs xhigh, Hydrogen medium vs high.
- **Decision rule (preregistered)**: the higher effort helps when the 95% cluster-bootstrap CI (over packages) of its
  paired recall gain lies above 0 with a point gain of at least 5 pp and its precision is non-inferior within 5 pp;
  the lower effort suffices when its recall is non-inferior within 5 pp and it costs at least 30% less; otherwise the
  result is inconclusive and the next step is more packages, not more runs. Holm correction across the pairs; exact
  McNemar on each defect's majority result as a sensitivity check.

### Stage 2 pilot

On 2026-12-02, GPT-6.2 Sol reviewed six private multi-file packages with 40 seeded defects. Each package ran twice at
each of three effort settings, for 36 reviews. A blind cross-family semantic judge (`cc.deepthink`) scored the findings.

| Effort | Defects found (of 40) | Output tokens per review | Mean decoy hits per run | Mean unmatched findings per run |
| --- | --- | --- | --- | --- |
| medium | 40 | 1.4k | 0.50 | 3.8 |
| high | 40 | 3.0k | 0.58 | 5.1 |
| xhigh | 40 | 5.5k | 0.58 | 5.0 |

The owner set `cx.effort` to medium and kept the `cx.deepthink` override at high on 2026-12-02. Use `--effort xhigh`
after a verified miss at high. Every setting found every seeded defect, so the pilot could not distinguish recall. The full run with
harder packages is planned after the quota reset. [#551](https://github.com/greatgc-flow/peerhub/issues/551)

## Earlier evidence for the packaged efforts

- Claude Code recorded Sonnet, Opus and Fable high runs in the [hard benchmark](../profiles-hard-2026-11-10/runs/results.txt) and [regex benchmark](../profiles-top-2026-11-10/runs/results.txt). The [December 1 live check](../../model-profiles/live-check-2026-12-01.md) records acceptance of the effort flag. The answering model is visible in `modelUsage`. The reasoning budget is unverified.
- The [December 2 live check](../../model-profiles/live-check-2026-12-02.md) records the initial Codex probes and the lead's PONGs for Sol medium and Astra medium. GPT-6.2 Astra at ultra [timed out on one probe](../../model-profiles/live-check-2026-12-01.md). The published [November 8 comparisons](../profiles-2026-11-08.md) used earlier bindings.
- The [hard benchmark](../profiles-hard-2026-11-10/runs/results.txt) records Neon Medium at 98/100 and High at 100/100, and Hydrogen Medium at 98/100 in 58 seconds and High at 100/100. Hydrogen High's [top regex run](../profiles-top-2026-11-10/runs/results.txt) scored 18/115. These samples cover the indicated tasks and bindings.
- The ag Claude Sonnet Medium and Opus Medium choices remain unmeasured. The [December 2 catalog](../../model-profiles/live-check-2026-12-02.md#3p-catalog-claude-through-agy) lists both settings and records the 3P quota block.
