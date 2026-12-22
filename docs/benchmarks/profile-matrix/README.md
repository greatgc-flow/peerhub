# Measure models and choose profiles

Use this procedure when a provider adds or drops a model, a CLI version changes the catalog, a price changes, or a
profile keeps failing. It answers one question per seat: which model and effort does the job at the lowest cost?
Latest run: [2026-12-22](../profile-matrix-2026-12-22.md).

## Rules

1. **Value, not price or version.** Take the cheapest setting that meets the seat's quality bar. A higher price, a
   newer version or a higher effort is not evidence of quality, and a lower version number is not evidence of a lower
   price. Do not rank by score divided by price: a model 20x cheaper always wins that, even when it fails the task.
2. **Cost = published rate x measured tokens.** Token counts alone mislead: in 2026-12 `gpt-6.2-astra` used fewer tokens
   than `gpt-6.2-sol` and still cost 1.8x as much. Look the rates up again for every run ([rates.json](rates.json)).
3. **Effort multiplies cost.** Start at medium. Each step up costs about 1.4x (low to medium), 1.8x (medium to high)
   and 2.2x (high to xhigh) at the median, and up to 13x for one model (Carbon, low to medium), so the steps compound. Choose high only when it
   finds something medium misses in repeated runs. Profiles stay within medium and high (owner, 2026-12-22); use
   `--effort xhigh` for one ask after a verified miss, never as a profile.
4. **Reliability counts as quality.** One crash or refusal in three runs rules a setting out for code answers.
5. **Compare inside one pool.** Codex credits and USD are different units, and no provider publishes how a
   subscription window is charged per model. Choose between families by quota and pace.
6. **State every exception.** When no free setting meets a seat's bar, keep the cheapest usable one, name the work it
   fails in `avoid_for`, and list it under "Exceptions to the rules" on the dated page.

## Procedure

Set `OUT` to a folder outside the repository. Every command runs from the repository root. A delivered run is skipped,
so repeat the same command to resume. A failed or uncertain run starts again and costs quota again.

1. **Check quota and host.** `peerhub observation refresh --peers cx cc ag`, then `peerhub diag --plan`. Run pools that
   reset soon first. Keep about six asks in flight on one host: more made PeerHub wait for load and slowed grading.
2. **List the catalog.** `codex debug models`, `agy models`, `claude --help`. A new Claude id may be missing from the
   help text; ping it.
3. **Ping every model and effort.** `python -m tools.model_ping --peer PEER --model MODEL --effort EFFORT --evidence
   OUT/ping/NAME.json`. An agy slug already carries its effort. Drop what does not answer `PONG`.
   Add one `{"tag": "PEER.MODEL.EFFORT", "rc": EXIT_CODE, "s": SECONDS}` line per ping to `OUT/ping.jsonl`; step 10 reads it.
4. **Look up the rates** on the pages in `rates.json` and update its values and `checked` date. Search the web for a
   model that is not listed. Use the card for the plan you own, not the Enterprise one.
5. **Screen once.** Write a jobs file with one `ROUND PEER MODEL EFFORT TASK` row per line (`-` for an agy effort) and
   run `python docs/benchmarks/profile-matrix/run_matrix.py OUT/PEER JOBS WORKERS`,
   with one folder per peer. Use `top` (code) and `H2`
   (algorithm) at medium and high. Skip xhigh and above, and agents such as the agy orchestrators: they drain a
   five-hour pool in a few runs.
6. **Grade and price.** `python docs/benchmarks/profile-matrix/grade_matrix.py OUT/PEER`, then
   `python docs/benchmarks/profile-matrix/summarize.py OUT/PEER medium,high`. It prints scores, time and cost per task, and the cost
   growth per effort step.
7. **Repeat the finalists.** Three rounds of `top` and `hard`, one of `H1` and the review modules. Drop settings that
   lose a case to a cheaper one.
8. **Separate review seats** with the `fix_*` tasks ([fixes.json](fixes.json)): real PeerHub defects in the code as it
   was before the fix. `grade_matrix.py` does not score them. The other tasks are saturated at medium. Read the findings yourself: a hit names the defect,
   not only the line. Then add its pattern to `VERDICTS` in `export_results.py`. Repeat a task on which two candidates differ three times.
9. **Choose** with the seat table below, then change `model-defaults.toml` with the
   [profile checklist](../../model-profiles/README.md#profile-change-checklist).
   After step 10, copy the `bench` cards that `python docs/benchmarks/profile-matrix/bench_cards.py DATE` prints into the
   profiles: `diag --plan` and the monitor pick the cheapest profile that passed every code case.
10. **Record** a dated page next to the latest one: CLI versions, rates with sources, results, decisions with the
    reason, quota drawn, limits. Then export every run, failed and quota-blocked ones included:
    `python docs/benchmarks/profile-matrix/export_results.py DATE OUT/ping.jsonl OUT/cx OUT/cc OUT/ag`. The number of
    rows must equal the number of runs in the `timings.jsonl` files. Quota paid for every run, so none is left out.
    `tests/communication/package/test_profile_matrix_consistency.py` then compares the pages and cards with the rows, and the
    [benchmark index](../README.md) must list the new page.

| Seat | Quality bar | Then |
| --- | --- | --- |
| standard | solves short code and algorithm tasks | cheapest |
| effort | no failure in three code rounds | cheapest |
| deepthink | effort's bar, and finds every `fix_*` defect any setting of the family finds | cheapest |
| top tier | deepthink's bar; a different model | cheapest; opt-in, one seat |

## Traps seen

- PeerHub waits up to 120 s for a busy host. Use `peer_s` (turn latency from the store), not wall time.
- A grader under load reports right answers as timeouts. `grade_matrix.py` raises the suite limits for that reason.
- Identical failures across models can be a transport fault. Compare the reply with the provider's own record before
  blaming the model. In 2026-12 the Gemini `nonlocal` slips were real.
- Add new `fix_*` tasks from recent merged fixes. Old ones enter training data.
