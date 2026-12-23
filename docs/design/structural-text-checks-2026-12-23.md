# Structural checks in place of sentence pins (#1286)

Status: draft, design only. Goal: a lesson or guide sentence can be reworded without editing a test. A wrong command, option, link or step order still fails, and safety wording stays exact. Regenerating `docs/lessons.md` and the goldens is not a test edit.

## Problem and counts

A sentence pin here is a literal of three or more words that a test looks for, with `in` or `not in`, in a lesson, the guide, a profile card, recovery advice or a document. The count is a script's reading of the test source, so read it as close, not exact.

| Test file (under `tests/communication/`) | Pins | What they protect | Safety |
| --- | --- | --- | --- |
| `e2e/test_cli_lessons.py` | 48 | ag, cc and cx recipes, votes, setup, README, adapter docs, some CLI output | 5 |
| `e2e/test_cli_recovery.py` | 26 | retry and stream advice, exit text, guidance reference | 6 |
| `package/test_role_files.py` | 21 | role files and collaboration guide | 1 |
| `e2e/test_cli_guide.py` | 19 | guide decisions, vote policy, old changelog text, Windows and remote docs | 2 |
| `e2e/test_cli_parallel_quota.py` | 19 | wave procedure, batch guide, upgrade backup | 5 |
| `e2e/test_cli_profiles.py` | 15 | profile card wording, benchmark notes | 0 |
| `adapters/test_api_peers_wiring.py` | 10 | API peer pages and cards | 0 |
| `package/test_co_change.py`, `package/test_user_docs.py` | 9, 8 | document facts | 0 |
| `adapters/test_cc_permission_denials.py` | 7 | denied-action advice | 0 |
| `diag/test_monitor_order_docs.py`, `e2e/test_wait_job_views.py` | 6, 6 | monitor pages, guide lines | 0 |
| `package/test_guide_currency.py`, `package/test_profile_checklist.py` | 5, 5 | marking rule, tier rule | 0 |
| `adapters/test_ag_stdin_stream.py` | 5 | advice after a denied ag command | 2 |
| `e2e/test_cli_exit_codes_doc.py`, `package/test_lead_output_contract.py` | 3, 3 | exit codes, release procedure | 0 |
| `adapters/test_profile_cards.py` | 2 | the cx clone limitation | 0 |

That is 217 pins in 18 files, about 21 of them safety wording. The four files of the issue hold 88. A further 190 literals in 67 files are mostly screen output, reports and CI YAML; they were not read one by one and are out of scope. Two examples in the issue ("once per turn", "Validation makes no provider calls") and the fixed `updated` version are no longer pinned.

What exists already:

- `tools.command_inventory` derives commands and options from the real parser.
- `tools.check_doc_links` checks relative Markdown links and anchors in `docs/` and `README.md`. CI runs it on changed files. Lesson links are covered only through the generated `docs/lessons.md`.
- Command parsing is checked for the guide (`test_guide_currency.py`), recovery argv (`test_cli_recovery.py`), five chosen lesson examples (`test_cli_lessons.py`) and the README and Windows pages (`test_readme_first_use.py`, `test_windows_docs.py`). There is no general check over lessons, cards or the other pages.
- `tests/golden/cli` holds every `--help` and `explain` output. It does not hold `peerhub guide` or `docs/`.
- `peerhub/config_data/lessons.toml` writes `peerhub <word>` 67 times, 26 of them in backticks (a few of the others are prose).

## Requirements

1. Rewording a sentence needs no test edit.
2. An unknown subcommand, unknown or shortened option, or wrong argument fails.
3. A missing file, anchor or `explain` target fails.
4. Swapped steps fail where order matters.
5. A change to safety wording fails until its pin is edited on purpose.
6. No exception list per lesson. No provider call. No read of a real ask store.

## Decisions

**D1. One general check, built from the two existing tools.** Add `check_command(parser, words)` to `tools.command_inventory` and `broken_targets(text, base)` to `tools.check_doc_links` (it reuses `anchors()`). Extend `test_guide_currency.py` from the guide to the source texts of the guide, lessons, profile cards, recovery entries, help epilogues and the current `docs/` pages plus `README.md`. `docs/history` and `docs/design` are records and are not read. Rejected: a new checker beside these two, or a required-command list per lesson in TOML, which becomes the list that needs upkeep.

**D2. Commands are written in code spans.** Every `peerhub ...` command goes in backticks, or in a shell fence in a document. A `peerhub <subcommand>` outside one fails. A `--flag` anywhere in these texts must be a PeerHub option, unless its span starts with another program (`git`, `rg`, `claude`, `pytest`). Rejected: guessing where an unquoted command ends inside a sentence, which needs exceptions.

**D3. The real parser decides.** Placeholders (`<...>`, upper-case words, `n`, `N`) become the first allowed choice, else `1`. A span with only a command path is a mention: the path must exist. A span with arguments is an example: it must parse. A placeholder in the subcommand position ends the check there. Each option must also be spelled in full, because `argparse` accepts abbreviations. Rejected: comparing with `command_inventory.json`, which has no choices or argument rules.

**D4. Targets.** Every `docs/*.md`, `README.md` and `CONTRIBUTING.md` path, with its anchor, must exist. Every `peerhub explain X` must name a guidance code, profile ID, lesson ID or alias. A keyword match does not count. Web addresses are not fetched.

**D5. Order by anchors.** One helper, `assert_in_order(text, *spans)`, used only where order is the point: the setup steps, the parallel wave, run-and-await, stranded-ask recovery. The anchors are commands and links, never prose. Rejected: inferring order from the whole text.

**D6. Safety wording lives in one table** (`test_safety_wording.py`: text, sentence, what it protects). It covers:

- retry: "Do not retry", "do not pass --fresh", "do not delete claims", "a changed prompt needs a new request-id", "do not resume this stream", "Stop uncertain streams", "do not reroute";
- spend: "Execution spends quota";
- secrets: "Keep secrets, ... out of files", "Keep keys off the command line", "never downloads or runs an installer";
- grants: "does not widen the grant", "only Bash allow path", "read-only asks do not load user settings", "only if the brief grants WRITE", "edits may already have landed";
- backup before upgrade: "printed backup command", "exact path", "must exit 0", "new modified time".

Rejected: relying on goldens only. `cli_snapshot --update` rewrites them without saying which sentence mattered.

**D7. Add `guide.txt` to the goldens,** so that guide pins repeat a golden too.

**D8. One golden per lesson, not per alias.** The parallel-quota body already has one source. It shows in 8 goldens because 7 aliases print it and the snapshot stores each (the ninth hit, `instruction-diet`, shares one sentence). `cli_snapshot` should check that an alias prints the same bytes as its lesson, then store one line, `same output as explain <id>`. This covers 43 aliases; readers lose nothing. Rejected: printing "see parallel-quota" at run time. A caller would need a second call, `--json` would change, and old pointers would no longer print the advice.

**D9. A sentence that two code texts must share is one constant,** filled into both, as `{pool_states}` is now. This fits the stale-quota rule (guide, `diag` help, two lessons) and the marking rule (guide, two lessons; documents compare with the constant).

## What goes and what replaces it

| Pin | Replacement | Loss |
| --- | --- | --- |
| Lesson, recovery or card sentence (about 45 of the 88 in the four files) | existing golden | a reviewer must read the golden diff to see a dropped fact |
| Guide sentence | the new guide golden | the same |
| Command, option or link inside a sentence | D1 to D4, plus the bare command where a lesson must keep it | none |
| Order of prose words | D5 anchors | order of ideas that name no command |
| Number or rule copied from code | read the constant, as the threshold test does | none |
| Old changelog, observation or benchmark sentences | nothing; these are records | none expected |
| Document sentence with no command or link | nothing | only `git diff` and review see a dropped fact |
| `_HELP_SHA256` in `test_integration_manifest.py` (9 hashes) | `cli_snapshot --check` | the second sign-off on a help change |

Keep the exact checks on program output (error lines, exit text), the 1600-byte guide limit, the card length limits, the owner requirement wording and the generated-document parity tests.

## Tests of the new checks

Each plants one fault in a copy of a text and expects a failure that names text and span:

- `peerhub diag --plam`, `peerhub diagg --plan`, and `--max-par` in place of `--max-parallel`;
- an example that parses except for one wrong choice, and one missing a required argument;
- `docs/batch.md#no-such-heading`, `docs/no-such.md`, `peerhub explain no-such-topic`;
- an unquoted `peerhub diag --plan`, and a bare flag that does not exist;
- the setup steps swapped;
- one safety sentence reworded;
- the passing case: a reordered, reworded paragraph with the same spans passes.

## Slow tests

Host: 12 logical CPUs, 99 to 100% busy in the profiled runs. One test per run. CPU load was not sampled for the "first run" column. Nothing was timed under a four-process run.

| Test | Issue | First run | Profiled, busy | Cause | Fix and result |
| --- | --- | --- | --- | --- | --- |
| requirements name existing tests | 57 s | 63.0 s | 36.7 s | 1,562 references to 217 files; each reference reads and parses the whole file again (69.7 MB parsed for 4.9 MB of files; 29 s in `compile`) | parse each file once and keep its test names: 4.9 s, measured |
| rendered profile guidance | 71 s | 51.1 s | 26.6 s | `profile list --workspace docs` finds the main checkout's real store and computes statistics for 17,117 asks (25.8 s; 18.5 s in `_ask_rows`, called once per ask) | pass `--db` on an absent file in `tmp_path`: 0.1 s for the command, measured |
| retired profile IDs | 34 s | 1.9 s | 1.9 s | no repeat inside the test: one `git ls-files` (0.08 s), 1,682 files and 20 MB (first read 1.3 s, again 0.5 s), a regex on every line | search each file's bytes for the names first (0.14 s; 69 files match), then run the line regex on those: about 0.8 s, estimated |

Neither fix checks less. The profile test compares cards only, and today its time grows with the host's ask history. CI has no such store, so it is slow mainly on a lead host.

## Order of work

1. The two measured speed fixes. They do not depend on the rest.
2. Alias lines and the guide golden (D7, D8).
3. `check_command` and `broken_targets` with the planted tests, red first. Then add backticks and fix what the check finds, in one text change.
4. The safety table and the shared constants.
5. Remove pins in the four files of the issue. Do the other 14 files as they are next touched.

## Saving expected

- A rewording with the same commands, links, order and safety wording: 0 test edits (the 0.47.13 tidy-up failed CI on four pins).
- Goldens changed by one edit: parallel-quota 8 to 1, monitor-states 17 to 1, ag-recipe 6 to 1.
- Test time: about 58 s of 65 s at the profiled load for the two measured fixes (36.7 to 4.9, 26.6 to 0.1). The third saves about 1 s.

## Not worth doing

- New length budgets, similarity scores or a phrase whitelist.
- Checking that a valid command is the right advice. Goldens and review do that.
- Rendering one lesson by reference at run time (D8).
- More work on the retired-ID scan, or removing the second guidance-reference parity assertion (milliseconds).

## Not known

- How many current spans in `docs/` the new check rejects. It has not been written or run.
- Why the retired-ID scan took 34 s. Many file opens on a loaded disk is a guess, not measured.
- `profile list` itself took 26 s on a 17,117-ask store. That is a product cost outside this issue.
- Whether other tests reach the real store the same way. Only the three tests above were profiled.
