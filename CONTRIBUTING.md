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

Before opening a pull request, run focused local tests for the changed paths
and `python -m pyright` for code changes. Exact-SHA CI supplies full
deterministic coverage for code.

Code and requirements registry changes run the full deterministic suite, the
reviewed platform-sensitive inventory and the serial latency checks on Windows
with Python 3.14. Python 3.15 has an installed-package smoke check. Prose-only
pull requests run the Windows documentation tests. CI discovers their pytest
files with `python -m tools.ci_platform doc-tests` by scanning for Markdown
references or references to the repository docs directory. Changes under
`docs/model-profiles/` and to `docs/lessons.md` run the full suite.
The [platform support decision](docs/design/windows-python-support.md)
records the temporary scope and restoration criteria.

### Local prose checks and close-out

Run `python -m tools.ci_local prose --base origin/main` before local verification.
It classifies the committed, staged, unstaged and untracked changes against the
given local base. When it prints `docs`, it checks relative links. Check
changed claims against source or recorded evidence.

Record the worktree paths and local branch names created for the delivery, the
lane worker PIDs and the test roots printed by the launcher. After delivery,
give the inventory those exact values. Repeat each flag for additional entries.

```powershell
python -m tools.ci_local inventory --worktree <absolute-lane-path> --branch <lane-branch> --worker-pid <pid> --temp <printed-test-root>
```

The inventory reports ancestry against local `origin/main`, dirty and locked
worktrees, checked-out branches, worker liveness and completed test receipts.
Refresh the target before close-out and check any held paths or refs manually.
After checking worker and descendant liveness, the lead removes only confirmed
paths and refs. Git squash merges require separate confirmation of delivery
because the original lane commit is not an ancestor of main.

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

Before wiring any library-only component (A2A, MCP, ExtensionHost, Work/Skills, Search, Approval, durable plans) into the CLI, review the closed `deferred` issues and docs/STATUS.md "Known deferred defects"; #225, #234 and #238 must be fixed first (#241).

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
Follow the [PR gates](#releasing). For security vulnerabilities, see [SECURITY.md](SECURITY.md).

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

Cut a release on owner demand or at most once a week. Merge feature PRs to
`main` without publishing. Batch single fixes into the next release unless
a fix needs a hotfix release.

<a id="release-lessons"></a>

1. **Gate PRs before merge.** Routine code and docs PRs need CI only.
   Also require one independent review at PR time for release tooling, safety or
   data-loss paths. Resolve open SAFETY findings before merge.
   Docs-only work stops at merge. Skip the version bump, release and PyPI upload.
   Before cutting a release, classify the cumulative diff since the last published release.
2. **Prepare the cut.** Update `peerhub/_version.py`, `docs/STATUS.md`, the
   version pin in `tests/communication/package/test_release_notes.py`, and the
   release section of `CHANGELOG.md`. Extract the notes with
   `python -m tools.release_notes --version X.Y.Z`. Verify the draft target
   against the full commit ID from `git rev-parse HEAD`.
3. **Verify the candidate.** Follow [local checks](#development-setup).
   Require a passing `python -m tools.cli_snapshot --check` for CLI evidence.
   Read only the changed outputs in the golden snapshot diff. Independent
   review happens only at PR time.
4. **Prepare the draft.** From a clean checkout of the candidate, run
   `python -m tools.release_flow run --version X.Y.Z` with explicit quota
   opt-in for the [live gate](#local-live-gate). The flow binds the sharded
   Windows CI reports and live evidence to the candidate. Require green
   candidate CI on the exact release SHA. Use `--resume` after an interruption
   while the evidence is current. On a post-merge cut, gather evidence on the
   resulting `main` SHA.
   When ag quota is exhausted, pass `--owner-ack-ag-exhausted` on run or resume
   to attest that the fresh successful ag `/usage` capture applies to the login
   used by G3. Only ag live nodes may be deferred.
   Rerun each named deferred case after the reset the flow prints
   (R-release-live-quota-fallback).
5. **Publish.** Verify the PyPI Trusted Publisher matches the repository,
   `.github/workflows/publish.yml` and the `pypi` environment. Run
   `python -m tools.release_flow publish --version X.Y.Z --stage-only`, then
   repeat with `--dispatch-dry-run`. After the hosted dry run and exact-SHA
   main push are green, run the command without either flag to publish by
   release ID.
6. **Close.** Require the automated shipped-artifact checks in `publish.yml`
   to pass. To upgrade the maintainer venv, close `peerhub monitor` (it
   locks `peerhub.exe` on Windows), wait for asks in that venv to finish, then
   run `python -m pip install --no-cache-dir -U peerhub==X.Y.Z`. Follow the
   [handoff instructions](NOW.md).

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

See the [collaboration playbook](docs/collaboration.md) for briefs, reviews and
handoffs, and the [adapter reference](docs/adapters/peer-cli-reference.md#sandbox-and-event-limits)
for permissions. Obtain explicit authorization before live probes or provider
calls in maintainer sessions that require it.

## Development notes

- The frozen M1 catalog tests define Bridge behaviour. Fix code to satisfy the
  contract; do not weaken tests to accommodate a bug. Catalog edits under
  `docs/m1_spec` require `seal_package.py` as described above.
- Ordinary text uses LF in the Git index. Preserve each file's existing working
  tree line endings; frozen package files have explicit `.gitattributes` rules.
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
- Give each shared threshold, phrase or list a single named source. Derive related tests and generated docs from that source.
- For new concurrency tests, synchronize with events and reserve wall-clock limits for hang guards and designated latency checks. Import lazy modules before patching a dependency they bind with `from ... import ...`.
- Exercise candidate behavior against a disposable copy when checking a real store. Clean up only known scratch paths and disposable stores after checking for active users.
- For shared stores, follow `peerhub explain caller-ownership`. Near a session limit, record decisions, open work and file references in a handoff and leave one resume prompt.
- Earlier handoff notes are in Git (`git show 7497a70f:docs/HANDOFF.md`). Previous maintainer checkpoints are in the [October session log](docs/history/session-log-2026-10.md) and the [cross-repository handoff audit](docs/history/cross-repo-handoff-audit-2026-10-16.md).
