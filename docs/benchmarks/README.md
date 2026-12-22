# Benchmarks and measurements

Every measurement PeerHub keeps, with the data behind it. A page states what was true on its date.

## Checked against the data

`tests/communication/package/test_profile_matrix_consistency.py` compares these with the stored rows on every test run:

| Measurement | Page | Data | What the test compares |
|---|---|---|---|
| Model, effort and cost matrix, 2026-12-22 | [summary](profile-matrix-2026-12-22.md), [all runs](profile-matrix-2026-12-22-full.md) | [profile-matrix](profile-matrix/README.md) `results-`, `findings-` and `pings-2026-12-22.jsonl` | Result, effort-step and defect tables; the generated page; the `bench` card of each profile |

The test finds new dates by their `results-DATE.jsonl` file. It does not judge reasons, decisions or other prose, and rows
that sum up several settings are not compared.

## Records without an automatic check

| Measurement | Page or folder |
|---|---|
| Gemini Helium against Hydrogen, paired rounds, 2026-12-19 | [page](helium-paired-2026-12-19.md), `helium-paired-2026-12-19/` |
| Review effort, 2026-12-02 | [folder](effort-review-2026-12-02/README.md) |
| Profiles, hard task, 2026-11-10 | [folder](profiles-hard-2026-11-10/README.md) |
| Profiles, top task, 2026-11-10 | [folder](profiles-top-2026-11-10/README.md) |
| Profiles, 2026-11-08 | [page](profiles-2026-11-08.md), `profiles-2026-11-08/` |
| Warm initialization, 2026-11-11 | [page](claim-init-2026-11-11.md), `claim-init-2026-11-11.json` |
| gpt-6.1-terra quick benchmark, 2026-10-29 | [page](cx-terra-2026-10-29.md), `cx-terra-2026-10-29/` |
| PeerHub 0.16.0 to 0.21.2, 2026-10-19 | [page](v0.16.0-to-v0.21.2-2026-10-19.md) |
| PeerHub 0.16.0 against 0.18.2, 2026-10-17 | [page](v0.16.0-vs-v0.18.2-2026-10-17.md) |
| Context size, 2026-10-09 | `context-bench-2026-10-09/` |
| Task suite v1 (tasks and graders, not results) | [folder](suite-v1/README.md) |

## Keep a measurement and its page together

1. Store the raw rows first, one per run, failed runs included. Write the page from the rows, not from terminal output.
2. For a model or effort matrix, follow the [procedure](profile-matrix/README.md). Its scripts write the rows, the full page
   and the cards. Copy the column names of the latest summary page, so the test reads the new one too.
3. When a profile moves to another model or effort, measure it or remove its `bench` card. The test fails on a card that
   belongs to the old binding.
4. Add the measurement to this page. The test fails when a page is missing here.
