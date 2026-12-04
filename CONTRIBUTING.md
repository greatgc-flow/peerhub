# Contributing to peerhub

Thanks for helping improve peerhub, the Python library and CLI for coordinating
multiple AI peers.

## Development setup

Use Windows with Python 3.14 or 3.15. Clone the repository, then install its
development dependencies with the editable install documented in the
[README setup section](README.md#develop-from-this-checkout):

```bash
pip install -e .[dev]
```

The shared Python environment may lack development tools. Create a disposable venv
with `python -m virtualenv <dir>`, activate it, then run
`python -m pip install -e ".[dev]"` from this checkout.

Before opening a pull request, run:

```bash
pytest -q
pyright
```

The full suite takes about 15-17 minutes serially on a 12-core Windows PC. For everyday
work, use `--deselect` to skip `test_rel_005`, which re-runs 10 representative architecture,
fake-peer E2E and Bridge fault cases without provider CLIs, credentials or outbound
network access; CI and releases still run it:

```bash
pytest -q --deselect tests/communication/package/test_rel_ci_dag.py::test_rel_005_deterministic_suite_passes_without_provider_clis_credentials_or_network
```

For an opt-in faster local loop, run the full suite in parallel with pytest-xdist:

```bash
pytest -q -n 8
```

This takes about 8 to 10 minutes on the maintainer host (measured 2026-11-14 and 2026-11-16); the passed count grows with every release, so take it from the last line of your own run. Keep `pytest -q` as the
serial reference command. CI runs the full deterministic suites with xdist
and runs the latency checks separately. If a test is flaky under parallelism,
rerun it serially before treating it as a bug.

For restricted cx test runs, see [the Windows sandbox workflow](docs/adapters/cx.md#windows-sandbox-workflow).
If collection fails on a missing `yaml` or `setuptools` import, check the dev extras in a disposable venv.
Diagnose other collection or setup failures from their output.

Code and requirements registry changes run the full deterministic suite, the
reviewed platform-sensitive inventory and the serial latency checks on Windows
with Python 3.14. Python 3.15 has an installed-package smoke check. Prose-only
pull requests run the Windows documentation tests. CI discovers their pytest
files with `python -m tools.ci_platform doc-tests` by scanning for Markdown
references or references to the repository docs directory. Changes under
`docs/model-profiles/` and to `docs/lessons.md` run the full suite.
The [platform support decision](docs/design/windows-python-support.md)
records the temporary scope and restoration criteria.

## Quota forecast backtesting

Collect an opt-in trace with `peerhub monitor --json --cycles 0 >> quota-trace.ndjson`
(Ctrl-C stops it). Redirected watch reads committed evidence. Use a terminal monitor or explicit observation refresh to collect fresh observations. Quota observations
also accumulate in the selected store. Replay them read-only with
`python -m tools.quota_report --backtest --db <store> [--json]`. The report groups by pool
and stable reset, skipping fewer than five distinct samples or less than 5%
maximum use (idle windows move their reset until first use). Completed windows
are classified as threat/exhausted, false alarm, missed or quiet/ok; only threats
before measured exhaustion count as predictions. Open windows have unknown
outcomes and are not scored. Outcomes reflect sampled evidence only, and zero
completed exhausted windows means accuracy is **not demonstrated**. Window-average
forecasts and inferred anchors have no established predictive accuracy.

## Code and tests

Read [CONVENTION.md](CONVENTION.md) before making code changes. It records the
project's coding rules. Runtime code is grouped into `core`, `extensions` and
`cli`; tests are grouped by communication, continuity and collaboration.
Shared fixtures and fake CLIs live under `tests/communication/harness`.
Every public non-success outcome needs a registry entry in `peerhub/cli/recovery.py`.
Add a row to the [requirements registry](docs/requirements.md) when a maintainer states a durable requirement. A bug fix adds or names its regression test.
Use a unique `R-<topic>` slug and a pinning test for each new durable behavior.
The owner rows listed in `tests/communication/package/owner_requirements.json` and the list itself are frozen.
Peers propose changes to them for owner approval. Edit a test pinned there only when the task changes its requirement,
and name each edited pinned test in the report.

For new M2/M3 extension modules, update the lists in `tests/continuity/test_m2_m3_exit_gates.py` and
the classifications and allowed imports in `tests/communication/architecture/test_arch_extension_graph.py`.
Keep both gates aligned with the extension boundaries. For M1 spec edits, regenerate the [package seal](#release-evidence).

### Repository maintenance tools

Scripts in `tools/` are for development in a checkout. They may import
internal PeerHub Core, extension, and CLI modules. Use public names from
`peerhub.cli` and its submodules. If a tool needs a private CLI name, expose
the operation it needs through a small public helper.

Runtime code in `peerhub/` must never import `tools/`. Wheels and source
distributions exclude `tools/` from both packages and package data.

## Branches, commits, and pull requests

Start from `main` and use a focused, lower-case topic branch. Existing branches
use slash namespaces and commonly include a date, such as
`docs/feedback-loop-2026-09-23`.

Use concise Conventional Commit subjects, following the repository's existing
history: `fix(cli): correct adapter detection`, `docs: clarify setup`, or
`feat(governance): add a workflow`. Open a focused pull request to `main` that
explains the change and the checks you ran.
Finish related changes and tests locally, then open one focused PR. Repeat the
closing keyword for each issue the PR resolves. When deferring a proposal,
record the reason and the condition that would reopen it on its issue.
Update [NOW.md](NOW.md) in the same PR when the state or next steps change.
For security vulnerabilities, see [SECURITY.md](SECURITY.md); for Dependabot PRs, review the changelog and run tests (majors need cx review).

## Knowledge placement

Before a pull request, check [what to update together](docs/co-change.md); `tests/communication/package/test_co_change.py` keeps that map, the documented `PEERHUB_*` variables and the [permission page](docs/permissions.md) in step with the code.

1. **Installed-Release Essentials in Guide**: `peerhub guide` is reserved for installed-release essentials: safe execution, uncertainty/retry handling, session continuity, command discovery, and drift reporting/recovery.
2. **Mechanically Backed Efficiency Only**: Include at most 3 efficiency lines in `peerhub guide`, and only where a concrete PeerHub mechanism directly supports the claim.
3. **Reuse and Profiles Scope**: Explain session reuse with compatible peer, store, stream, and binding. Follow the task-class tier floors in [batch planning](docs/batch.md): pick the lowest tier that meets the task class.
4. **Transport vs Savings**: `--query-file` and `--json` are transport and parsing choices; make no inherent token-saving claim.
5. **Guide Bounds and Size Budget**: `peerhub guide` must remain within 1600 bytes and 14 lines of ASCII text with LF endings for packaged defaults (measured, tested in `tests/communication/e2e/test_cli_guide.py`), ensuring it fits compactly in model context windows without displacing operational context.
6. **Evidence-Dependent Lessons**: Operational lessons hold evidence-dependent advice accompanied by explicit applicability scope, target version, checked date, and verifiable source commands or logs.
7. **No Shipped Personal Preferences**: Personal language, verbosity, and terminal-balancing preferences (e.g. "English between AIs", prompt/reply language rules) belong in user-controlled configuration or instructions, NOT in shipped defaults or code.
8. **Volatile Facts Excluded**: Dynamic prices, changing provider rate limits, and transient measured timings stay out of `peerhub guide` and static docs.
9. **Rigorous Promotion Review**: Promoting advice from a lesson into `peerhub guide` requires reviewed applicability, verifiable evidence, and immediate first-use value; incident frequency or count serves only as a review trigger, never an automatic inclusion criterion.
10. **Safety Preservation Under Cap Pressure**: Under line or byte cap pressure, never drop essential safety guidance. Eliminate duplication, condense prose, or link to docs before removing safety boundaries.
11. **Atomic PR Updates for Safety**: Any code change or fix that alters a safety-relevant fact (peer write boundaries, retry/uncertain handling, store/upgrade hazards, cost side effects, secrets) MUST update guidance and add regression tests in the same PR.
12. **Behavioral and Scenario Testing**: Test coverage for guidance must assert guide bounds, parser-valid example commands, safety scenarios, and generated-data parity; avoid brittle keyword-only correctness tests in favor of executable behavior and scenario assertions.
13. **Facts, Not Decisions**: PeerHub output (plan, monitor, receipts) states facts and leaves the decision to the AI. Every threshold has one named source (packaged config or one named constant), never a scattered literal. Monitor compact and expand views show the same facts at different density (owner, 2026-12-02).

## Reporting issues and requesting features

Use the GitHub bug-report or feature-request templates when applicable. They
collect the reproduction and environment details needed to work on an issue.
Search for existing reports with `gh issue list -R greatgc-flow/peerhub --search KEYWORD`.
Include `peerhub --version`, the OS, the exact command, the outcome or exit code,
and any workaround. Remove secrets and replace shared-store paths, stream
names, labels and prompt or reply text with neutral examples.
Include lessons/feedback from using the docs or CLI: what was confusing, what
you tried, and the wording or behavior that would have helped. See the
[development/operation closed loop](docs/m1_spec/USAGE_GUIDE.md#developmentoperation-closed-loop).
When filing or triaging an issue that alters a safety or caution fact (peer write boundaries, retry/uncertain handling, store/upgrade hazards, cost side effects, secrets), apply the `guide-impact` label (color `#d93f0b`, "Alters safety or caution facts that must be reflected in peerhub guide and docs") to track required updates to `peerhub guide` and documentation.

## Decisions and lessons

- Stay on 0.x until the public API boundary is defined.
- Do not add a `peerhub feedback` command; the issue templates and `diag --json`
  provide enough feedback and diagnostic context.
- Do not provide a winget package; pipx, uv and pip installation are documented.
- `--workspace` belongs to `ask`, `profile list/show/stats/check`. Use global `--db` to select the store for `monitor`
  and `observation refresh`.
- PEP 740 attestations are published by the pinned pypa publishing action;
  publication was verified on PyPI for 0.13.0.
- pytest-xdist is an opt-in local loop (`-n 8`); serial tests remain the CI
  and release reference. See [development setup](#development-setup).
- Windows limits: cx `--writable` cannot write into owner-only-ACL directories,
  and taskkill may report unkillable children. Use normally created directories
  for writable canary tests.
- The legacy v0 109-command disposition and Korean togo roadmap were superseded
  by `docs/m1_spec` and `tools/command_inventory.py`. They were deleted because
  they contained no unique content.

### Experience feedback loop

Experience from AIs using PeerHub comes back into the shipped guidance (#518):

1. **Report.** An AI or a person files an [experience report](.github/ISSUE_TEMPLATE/experience_report.md) with the version, what happened, what worked and any measurement. A bug report is for a defect.
2. **Triage.** Keep reports that carry evidence and apply beyond one project. Strip project names, paths and prompts.
3. **Fold in.** Add or change a lesson in `peerhub/config_data/lessons.toml` with the report's issue number and `updated = "<next release>"`, then regenerate `docs/lessons.md`. A practice that spans several lessons goes to [the collaboration playbook](docs/collaboration.md). A safety fact also updates `peerhub guide`, within its byte budget. Follow [what to update together](docs/co-change.md).
4. **Ship.** The release notes name the lessons that changed.
5. **Catch up.** After an upgrade, an AI runs `peerhub explain lessons --since <old version>` and reads only those lessons, then files new reports from what it finds.

## Rules from incidents

- **LIVE gate fixtures must match provider output.** The unreleased 0.15.1 candidate's LIVE-007 cc
  failure exposed mocked quota fixtures that omitted Claude's real IANA zone
  names, such as `Asia/Seoul`. Include real provider output shapes in mocked
  fixtures and cover missing timezone databases on Windows before release.
  0.15.2 contains the 0.15.1 work; 0.15.1 was never tagged or published.
- **Test emitted bytes.** Check actual CLI output, wire messages and built
  distributions; internal values alone do not prove what users receive.
- **Claims need measured validation.** Bind capability, accuracy and release
  claims to observed results and their source revision; mark unknowns explicitly.
- **Expose the safe next action.** Error messages and recovery recipes must tell
  users how to proceed safely when execution may already have occurred.
- **Explicit store ownership.** Select the intended database explicitly for
  operational work and keep creation, collection and read-only inspection distinct.
- **Disposable declared environments.** Reproduce checks in disposable environments
  with declared dependencies and interpreter versions, and record what was tested.

## Releasing

The [release workflow](docs/release-workflow.md) defines the target state and tiers, and the current procedure stays here until the tooling lands.
Use one focused PR for the release, including the version bump and release bookkeeping together.

Before wiring any library-only component (A2A, MCP, ExtensionHost, Work/Skills, Search, Approval, durable plans) into the CLI, review the closed `deferred` issues and docs/STATUS.md "Known deferred defects"; #225, #234 and #238 must be fixed first (#241).

If an ag pool is exhausted, `PEERHUB_LIVE_AG_MODEL=<model>` swaps the ag model for the gate run; it is recorded per case in the JUnit and in the evidence JSON (`model_override` field). The JUnit files and the evidence JSON on the GitHub release are the record of the swap (#191).

1. Include the version bump in the last feature PR for the release. Update
   `peerhub/_version.py`, the `## Current source: v0.x.y` heading in `docs/STATUS.md`, and the matching
   dated `CHANGELOG.md` section. Stamp changed lessons with `updated = "X.Y.Z"` and regenerate `docs/lessons.md`.
   Set `Updated:` and `Released:` in [NOW.md](NOW.md)
   to the new version and record the release date. Before merging the release PR, run the full
   local suite (`python -m pytest -q -n 6`) and `python -m pyright` on the PR head. When both are green, merge
   once the light PR CI reports `ci-pass` (the `main-ci-pass` ruleset requires it on every PR to `main`).
   Candidate CI on the merged SHA (step 2) remains the hosted gate before anything is published, and a red
   candidate CI blocks the release until a fix PR lands.
   For a topic branch before opening its PR, ordinary hosted CI can be
   started directly with `gh workflow run ci.yml --ref <branch>`; ordinary
   branch pushes do not trigger `ci.yml`.
   A job that reaches the 60 minute `full-matrix` limit is cancelled, which
   fails `ci-pass`.
   This is not a test failure: run `gh run rerun <RUN-ID> --failed`, which
   repeats only the failed and cancelled jobs, and wait for `ci-pass` again.
2. A push that changes the package version on `main` runs candidate CI on
   the pushed commit. Wait for `ci-pass` and both Windows `full-matrix` cells to
   pass on the merged release SHA before publishing the draft. For recovery,
   dispatch `gh workflow run ci.yml --ref <candidate-ref> -f full_matrix=true`
   on a ref pinned to that SHA (`--ref main` while it is still the head of
   `main`). Both source reports must still be available and current when G5 runs.
   To verify the reports before spending quota, download them with
   `gh run download <RUN-ID> --pattern "junit-g2-rc-matrix-*" --dir <REPORT-DIR>`
   and run `python -m tools.release_evidence --verify-ci-junit <REPORT-DIR> --verify-source-catalog --commit <HEAD-SHA> --release-policy docs/m1_impl/release-policy.json`.
   From a **clean checkout of the same merged commit**, run
   `python -m tools.live_gate --yes`. This spends provider quota, refuses CI,
   and requires `agy`, `claude` and `codex` on PATH and logged in. It writes
   `g3.xml`, `g3-slow.xml` and `g3-e2e.xml` under `.peerhub/work/live-gate/`,
   stamped to HEAD, and the live-evidence JSON
   `<date>-v<version>.json` in the same folder; the gate prints the evidence
   file to attach. A full passing run that finds no evidence file for the
   current version exits 1 and names the expected path
   (`.peerhub/work/live-gate/<date>-v<version>.json`). Require a successful run
   of all three stages.
   A failed stage stops the run before later provider calls; each run clears
   old XML for its selected stages so missing evidence cannot appear current.
   The API peers have canaries too, in the canary stage only (they spend API
   credits and are not release evidence):
   `python -m tools.live_gate --yes --only canary --peer ca` (or `--peer oa`,
   `--peer ga`).
   `ca` needs `ant` on PATH and `ant auth login` (without `ant` it is skipped;
   not signed in, it fails). `oa` needs this opt-in and `OPENAI_API_KEY`, and
   `ga` needs it and `GEMINI_API_KEY`; without its key a canary is skipped.
3. Extract the selected CHANGELOG section, then create a draft with four assets
   (`g3.xml`, `g3-slow.xml`, `g3-e2e.xml` and the evidence JSON).
   Run `python -m tools.release_notes --version X.Y.Z > <notes-file>` from
   the merged checkout. The release body must match that section exactly;
   the notes file has LF line endings in a shell that keeps the bytes of a redirect (cmd, bash, PowerShell 7.4 or later); the tool writes UTF-8 bytes itself.
   Replace `<HEAD-SHA>` with the full output of `git rev-parse HEAD` (the
   40-character commit id, not a short id) and
   `<notes-file>` with the notes path; use the bumped version for `vX.Y.Z`:

   ```bash
   gh release create vX.Y.Z --draft --target <HEAD-SHA> --title vX.Y.Z --notes-file <notes-file> .peerhub/work/live-gate/g3.xml .peerhub/work/live-gate/g3-slow.xml .peerhub/work/live-gate/g3-e2e.xml .peerhub/work/live-gate/<date>-vX.Y.Z.json
   gh release edit vX.Y.Z --draft=false
   ```

4. After publishing, wait until the `publish.yml` run has succeeded, then
   verify PyPI (a clean virtualenv with
   `pip install --no-cache-dir peerhub==X.Y.Z`, then `peerhub --version`).
5. Confirm the evidence asset on the GitHub release:
   `gh release view vX.Y.Z --json assets` must list the evidence JSON. If the
   upload failed, keep the local evidence file and re-upload it with
   `gh release upload vX.Y.Z <FILE>` before announcing.
6. Upgrade the maintainer's shared venv: close `peerhub monitor` first (it
   locks `peerhub.exe` on Windows), wait for the running asks of this venv
   (`peerhub diag running`), then
   review `peerhub update --plan` before installing with
   `python -m pip install --no-cache-dir -U peerhub==X.Y.Z`. Hand off the upgrade if the venv is still busy. An ask of another
   venv that shares the store does not block the upgrade; check with the
   process list which venv an ask runs in. Record the `peerhub diag running`
   output with the release.
7. Run the shipped-tag check on `vX.Y.Z` (lesson `review-recipe`): one
   in-repo reviewer and one reviewer from another model family look at what
   shipped (tag tree, wheel against tag, release notes, assets, the documented
   steps). The wheel comparison also covers `licenses/LICENSE`, the long
   description and the RECORD hashes. A defect in the wheel means a patch release; a documentation defect
   goes into the next release PR.

The release is complete only after the evidence asset is confirmed (step 5)
and the shipped-tag check (step 7) is done.

**Automated flow**

From the clean, merged checkout, run `python -m tools.release_flow run --version X.Y.Z`
to adopt the exact-SHA candidate run from the main push, run the local live gate,
and prepare a verified draft. If no candidate push run is visible, the flow
dispatches the matrix on `main`. Use `--ci-run-id <RUN-ID>` to select an
explicit recovery run on `main`.
The live gate spends provider quota. Add `--ci-first` to validate CI reports before
spending quota when `peerhub diag --plan` shows a gate pool is low, or `--dry-run` to print the plan.
Use `--resume` after an interruption
or a live failure. It checks the recorded CI reports and the SHA, hashes and freshness
of the completed live stages, then runs the remaining stages. If reports have expired,
start a fresh flow with a current recovery run.
If draft creation was sent and GitHub discovery cannot find the release, check
the repository's GitHub releases page for the candidate tag. The flow records
the create attempt before sending it. A later resume can adopt the draft once
GitHub discovery returns it.
Publishing the draft stays manual. After the publish workflow succeeds, verify
PyPI as in step 4.

`publish.yml` consumes an already published GitHub Release and does not
generate or edit its body. Supplying the extracted notes via `--notes-file`
is the manual release step; do not substitute auto-generated PR notes.
Before publishing, verify outside the repository that PyPI's Trusted Publisher
matches `greatgc-flow/peerhub`, `.github/workflows/publish.yml`, and the `pypi`
environment. The GitHub `pypi` environment is configured to accept only `v*`
tags, with administrator bypass disabled. It has no required-reviewer rule.
The workflow YAML cannot prove PyPI's OIDC trust configuration; that remains a
release preflight check.

For every release, including a single-fix patch, complete the CLI walk-through
on the merged candidate before starting the live gate or creating the draft.
Run and read by eye every public command and subcommand (use the `--help`
tree as the checklist), `peerhub guide`, every
`peerhub explain <topic>` and `peerhub explain lessons`, `profile list/show/stats/check`, `outcome`,
`update --check/--plan`, and `monitor` in compact and expand, rich and plain, narrow and wide. Fix wording,
contradictions, stale text and layout glitches before publishing, and record what was checked in the release PR.
Every monitor change must look and behave the same in compact and expand.
Include `diag --plan` in text and JSON. Check the compact and expanded monitor with `--snapshot`.
Use a disposable store copy for commands that write.

Publishing the draft triggers `.github/workflows/publish.yml`. The `verify`
job runs the traceability scan. The `candidate-ci` job selects a successful
main-push or dispatched matrix for the candidate SHA and verifies both Windows
reports, including G0/G1/G2 source catalog coverage. The candidate matrix
also runs the G7 invariants and M2/M3 catalog tests. The serial monitor latency
checks run on Python 3.14 and are included in that cell's JUnit.
After source verification, `live-validation` fetches the three G3 JUnit assets,
and `build` produces and tests the wheel and sdist. The local evidence JSON is
a fourth, informational asset. The G4 matrix tests the exact built distributions
on Windows with Python 3.14 and 3.15. `release-evidence`
validates G3 and the digest-bound G4 reports, includes the verified source
reports, and records `ci_run_url` in the evidence bundle.
`publish` uses PyPI OIDC and runs only for a published release.

To exercise the workflow without publishing, first run full-matrix CI on the
same pinned candidate ref:

```bash
gh workflow run publish.yml --ref <candidate-ref> -f evidence_tag=<tag>
```

When the tag's live evidence is bound to a different commit from `<candidate-ref>`,
expect `release-evidence` to HOLD on G3. A manual dispatch never publishes to
PyPI; matching evidence still has to meet the freshness and PASS requirements.

Pushing workflow-file changes through gh-backed authentication requires a token
with the `workflow` scope. Refresh it with:

```bash
gh auth refresh -h github.com -s workflow
```

### Release lessons

- Release only when the stage reviews of this change, from two different model families, find no functional defects and have a mean score of at least 80. These are the reviews for the release decision. Re-run G3 on the final target.
- Before those reviews, list the test functions named in [docs/requirements.md](docs/requirements.md) whose source changed since the last release tag (compare the `tests/` diff against the table). Give the list to a reviewer, who checks each changed test against its requirement row. A lane that rewrites a pinned test must name it in its report (#493).
- When main CI fails in a test the change did not touch, rerun the failed job
  once with `gh run rerun <RUN-ID> --failed`. Treat a repeated failure as a
  defect. Either way, record the failure in an issue with the failing log line
  and the rerun result.
- Regenerate monitor goldens by rendering with each test's own payload and
  dimensions. Even a reordered phrase can change line wrapping and the height
  budget. Review the diff in both layouts.
- Run the full suite after the lanes finish. Run `pytest -m platform_sensitive
  --junitxml <REPORT>` on Windows and check it with `python -m
  tools.ci_platform verify-junit <REPORT>`. Add new modules to
  `ci/platform_sensitive_tests.txt`. Run POSIX-only cases on POSIX outside that
  inventory, whose JUnit check rejects skips.
- If a permission gate blocks merging or publishing, get explicit approval
  for that operation before retrying. Keep it with the lead.
- Record measured numbers in the repository or linked evidence before quoting
  them in the changelog. Take release timestamps from Git or release evidence.
- Update the version pinned by `tests/communication/package/test_release_notes.py` in the same PR as the version bump. A CHANGELOG heading for a never-published version needs `(superseded ...)`.
- The live gate writes `.peerhub/work/live-gate/<date>-v<version>.json` (dates UTC, git-ignored); attach it to the GitHub release instead of committing it. Evidence files committed up to 0.24.12 stay in `docs/implementation/live_evidence/` as history. Before a repeated run for the same date and version, rename the earlier file to `-attemptN`.
- Never type a SHA by hand; derive it from Git.
- Delete a blocked or aborted release and its tag before retrying.
- The Windows `rel_005` sandbox has no Git or provider CLIs, and its oracle forbids skips. Mark tests that need a real Git binary as E2E (the v0.24.1 first attempt failed on this; PR #306 moved real-Git discovery tests to E2E).

## Release evidence

### Local live gate

Real provider tests are excluded from default runs and CI. They require
`PEERHUB_LIVE=1` plus an explicit marker selection. Even with that opt-in,
the live fixtures skip when `CI` is set. Missing peer binaries skip the new
per-peer ask measurements; authentication failures and missing usage fail.

```powershell
# All stages, complete release evidence (requires all three peer CLIs).
python -m tools.live_gate --yes

# Optional measurements for one peer; outside the release catalog.
python -m tools.live_gate --yes --only canary --peer cx

# API peer canaries spend API credits. See the setup link below.
python -m tools.live_gate --yes --only canary --peer ca
python -m tools.live_gate --yes --only canary --peer ga

# Direct opt-in: -m live selects exactly the six M1 live-tier tests.
# Select slow/e2e separately, or canary for optional ask measurements.
$env:PEERHUB_LIVE = "1"
python -m pytest -q -m live tests/communication/live
python -m pytest -q -m "canary and cx" tests/communication/live
```

See [API peer setup and costs](docs/api-credits.md).

The four optional `canary` scenarios measure each of cc, cx and ag through public `ask`
with `--profile <peer>.standard`: text and positive input/output token usage,
default retained-session recall on a normal second turn, `--writable` sentinel creation,
and cancellation after committed STARTED evidence. The recall canary verifies the first response and all injected bodies omit the
random token, alongside native identity and mode evidence. The cancellation test
invokes the CLI in-process and delivers durable `control.cancel` through the
Bridge to the real adapter, since there is no public cancel CLI command.
It requires confirmed process-tree termination and no successful response.

These four scenarios make at most five asks per peer (15 across all peers),
with tiny prompts, bounded output and 240-second provider timeouts. They use
temporary workspaces and databases, make no quota probes or test-level retries,
and leave no persistent measurement files. Existing canaries add their own
calls and sanitized evidence. Standard profiles resolve workspace/global
overrides, so review local profile policy before spending quota. A single-peer
gate run selects peer-marked tests and omits aggregate cases. `--only canary`
writes separate `canary.xml` without a G3 stamp; these scenarios have no
release-catalog IDs and are excluded from default tests, CI and the release
gate. `--only live --peer <peer>` remains available for partial release
evidence; skipped or missing catalog cases cannot satisfy the full G3 gate.

PR3 adds a separately opted-in four-turn default/default/fresh/exact canary.
It makes exactly four asks per selected provider with 240-second timeouts,
bounded output, no retries and no quota probes. It checks handles, native
identity digests, accepted modes, intervening response injection and receipts.
It uses a scratch store under `.peerhub/work/` and stops on uncertainty.
The ordinary canary selection skips this matrix unless its second opt-in is set:

```powershell
$env:PEERHUB_LIVE = "1"
$env:PEERHUB_SESSION_SELECTION_LIVE = "1"
python -m pytest -q -m "canary and cx" tests/communication/live/test_ask_measurements.py::test_fresh_exact_four_turn_session_matrix
```

This command spends up to four cx calls; selecting all peers spends up to 12.
Unset `PEERHUB_SESSION_SELECTION_LIVE` after the bounded check. Optional canary
results remain separate from release evidence.

The API peers `ca`, `oa` and `ga` have five canaries in
`tests/communication/live/test_api_peer_canary.py` (pytest markers `ca`, `oa`
and `ga`), one real call each and no retries: `ca.standard` replies OK; a `ca`
prompt whose first line is `@<temporary file>` comes back with the literal path
and without the file's marker; `oa.standard` replies OK; `ga.standard` replies
OK; `ga.effort` replies OK (every packaged `ga` profile is verified by a live
call). They run in the canary stage only and spend API credits, not a
subscription pool. Without `ant` on PATH the `ca` canaries skip with
`LIVE-PROVIDER-UNAVAILABLE[provider=ca]`, and an `ant` that is not signed in
fails them; without `OPENAI_API_KEY` the `oa` canary skips with
`LIVE-OA-KEY-MISSING[env=OPENAI_API_KEY]`; without `GEMINI_API_KEY` the two `ga`
canaries skip with `LIVE-GA-KEY-MISSING[env=GEMINI_API_KEY]`. Set a key in the
environment of the shell that runs the gate, never on a command line.

`tools/release_evidence.py` requires every blocking M1 catalog test and every
M2/M3 catalog test (`docs/m2/test-catalog.m2.json` and
`docs/m3/test-catalog.m3.json`, gate G2) to pass. Live `LIVE-*` tests must also
pass, including the LIVE-007 slow and LIVE-008 e2e canaries. Skipped or missing
tests do not count as passes; G6 soak is non-blocking.

Candidate identity is the source revision plus sorted package digests. Source
verification and live JUnit files bind to the source revision; G4 package and
matrix evidence also binds to the exact built distributions. Freshness TTL and
clock-skew tolerance come from `docs/m1_impl/release-policy.json`. Package and
matrix tests use `PEERHUB_DIST_DIR` to test the built distributions.
`tests/conftest.py` records `@pytest.mark.catalog_id` markers as JUnit properties.

After **any edit under `docs/m1_spec`**, run:

```bash
python docs/m1_spec/tools/seal_package.py
```

This rebuilds `MANIFEST.json` and `SHA256SUMS.txt`, then validates the package.
A product-maturity item may be `VERIFIED` only with a `git_sha`
`candidate_identity` whose value is a full 40-hex Git SHA.

#### Installed-CLI profile smoke

For a manual smoke check (#148), list profiles with `peerhub profile list` for human-readable output or `peerhub profile list --json` for scripts. Use a dedicated store and a fresh stream and request ID per profile. Ask for a unique nonce and verify the reply matches. See [ask flags](docs/commands.md#ask) and [adapter permissions](docs/adapters/peer-cli-reference.md#sandbox-and-event-limits). Record profile, peer, stream, nonce match, status and verdict together. An exhausted peer stays unverified. Follow the [recovery guidance](docs/guidance-reference.md#ask_uncertain) for uncertain attempts.

## Working with AI peers

Use the [adapter reference](docs/adapters/peer-cli-reference.md#sandbox-and-event-limits) to select permissions.

Keep prompts in English, split large tasks into small requests, and treat peer
output as drafts. Verify every change yourself. For cx reviews, run pytest and
Pyright yourself and apply `.github/` edits yourself: restricted cx sandboxes
can prevent those operations even when file edits are enabled. Sandbox limits
are environment-dependent, rather than a guarantee made by `--writable`.
Plan against stored quota with [batch planning](docs/batch.md). Obtain explicit authorization before live probes or provider calls in maintainer sessions that require it.

Use [independent reviews](docs/lessons.md#independent-review-votes-independent-peer-votes)
on a fixed diff. Give Git writes and shared release files to one lead, and
keep reviewers read-only. For parallel edits, put rules, compatibility,
checks and reply format in one shared `CONTEXT.md`. Give each lane a disjoint
file list and a short prompt pointing to that file and the relevant findings.
Ask lanes to report cross-file changes outside their scope. Start lanes after
their inputs exist. For each review round, send the diff since the prior round
and how its findings were resolved.

## Development notes

- The frozen M1 catalog tests define Bridge behaviour. Fix code to satisfy the
  contract; do not weaken tests to accommodate a bug. Catalog edits under
  `docs/m1_spec` require `seal_package.py` as described above.
- Use LF for new and edited text. Preserve the frozen CSV line endings specified in `.gitattributes`.
- If the Windows Git credential helper blocks a push, check its configured
  executable: the recorded `gh.exe` path (for example
  `C:\tools\gh\bin\gh.exe`) can point to a file that no longer exists.
  With a working `gh` on PATH, clear that helper and use:

  ```powershell
  git -c credential.helper= -c "credential.helper=!gh auth git-credential" push -u origin HEAD
  ```

- `tools/a2a_sdk_interop.py` needs a separate virtualenv with
  `a2a-sdk[http-server]` and `uvicorn`. From this checkout, run
  `python -m tools.a2a_sdk_interop <venv-python>` to start the SDK server with
  that interpreter and check interoperability.
- `python -m tools.model_ping` spends a little quota per profile. Pass profile
  IDs, for example `python -m tools.model_ping cc.effort`, to limit the checks.
- After adding CLI options, run `python -m tools.command_inventory --write` and add an effect proof in `tests/communication/e2e/cli_extension_effects.py`.
- Keep changes simple and verify claims against code or evidence. Capture unresolved objections and get agreement before implementing consequential design changes. See [independent review votes](docs/lessons.md#independent-review-votes-independent-peer-votes) for the review procedure.
- Give each shared threshold, phrase or list a single named source. Derive related tests and generated docs from that source.
- For new concurrency tests, synchronize with events and reserve wall-clock limits for hang guards and designated latency checks. Import lazy modules before patching a dependency they bind with `from ... import ...`.
- Exercise candidate behavior against a disposable copy when checking a real store. Clean up only known scratch paths and disposable stores after checking for active users.
- Near a session limit, record decisions, open work and file references in a handoff and leave one resume prompt.
- Earlier handoff notes are in Git (`git show 7497a70f:docs/HANDOFF.md`). Previous maintainer checkpoints are in the [October session log](docs/history/session-log-2026-10.md) and the [cross-repository handoff audit](docs/history/cross-repo-handoff-audit-2026-10-16.md).
