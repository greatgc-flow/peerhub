# Contributing to peerhub

Thanks for helping improve peerhub, the Python library and CLI for coordinating
multiple AI peers.

## Development setup

Use the [supported Python and Windows versions](README.md#install). Clone the
repository and install the development dependencies from the checkout.

```powershell
python -m pip install -e ".[dev]"
peerhub --version
```

The shared Python environment may lack development tools. Create a disposable venv
with `python -m virtualenv <dir>`, activate it, then run
`python -m pip install -e ".[dev]"` from this checkout.

Before opening a pull request, [run the local pre-PR checks](#local-pre-pr-checks-and-close-out).
Run the full local suite when investigating a broader regression. Hosted CI
supplies full deterministic coverage and Pyright evidence for release preparation.

### Checkout bytes and hash pins

Git stores and checks out tracked text with LF through `.gitattributes`, including
on Windows with `core.autocrlf` enabled. Run
`python -m tools.ci_check_tracked_text` to check the index and checkout. Use
`python -m tools.ci_check_tracked_text --fix` to convert flagged checkout files
to LF. For a flagged index entry, stage its normalized file with
`git add --renormalize -- <path>`.

- **Logical text.** Hash UTF-8 bytes after replacing CRLF with LF at pin
  generation and verification. The I00 CLI inventory and help pins use this
  rule for rendered output and the checked-in goldens. Structured JSON digests
  use their existing canonical serializers.
- **Exact bytes.** The M1 manifest and checksums, its sealed CSVs and the
  packaged schema copies bind exact file bytes. Their Git attributes preserve
  the stored bytes. Binary payloads, backups, release archives, reports,
  receipts and protected Git inputs also use exact-byte hashes. A newline
  edit changes their digest.

Code and requirements registry changes run the full deterministic Windows
suite on Python 3.14 and 3.15, with the reviewed platform-sensitive inventory
and serial latency checks on 3.14. Prose-only pull requests and main pushes
whose preceding main push passed `ci-pass` run the Windows documentation tests,
a Python 3.15 installed-package smoke check and the pytest compatibility checks.
Other prose-only main pushes run the full checks. CI discovers the documentation pytest
files with `python -m tools.ci_platform doc-tests` by scanning for Markdown
references or references to the repository docs directory. Changes under
`docs/model-profiles/` and to `docs/lessons.md` run the full suite.
A newer push to `main` cancels an in-progress or queued `main` run except a
release head (a commit that changes `peerhub/_version.py`), whose exact-SHA
run the release flow waits on; scheduled and manually dispatched runs are never
cancelled; each PR keeps only its newest run.
The [platform support decision](docs/design/windows-python-support.md)
records the temporary scope and restoration criteria.

### Local pre-PR checks and close-out

Run `python -m tools.ci_local pre-pr --base origin/main` and repeat `--test NODE`
for each focused pytest node in the brief. Run it before every push, including
follow-up pushes and small edits by the lead; focused tests alone miss Pyright,
help-gap and pinned-text checks. The command reports committed, staged,
unstaged and untracked paths against the local base. For ordinary prose it checks
relative links. Check changed prose claims against source or recorded evidence
and get one fresh reader.

Both routes check tracked text for LF first. The normal route checks recovery
and extension registrations, architecture and
the provider-branch ratchet. It regenerates CLI help and explain snapshots, the
command inventory, guidance and lessons references and model profile views.
Monitor changes also refresh monitor snapshots, and spec changes refresh the
M1 seal. Review the reported generated paths and
any intended API or integration hash changes against their sources before
accepting a new baseline. The command checks generated outputs and integration
hashes, runs strict Pyright for code changes and runs the supplied pytest nodes.

The command exits 1 on a failed check, reports the failure and lists the pending
checks. In a restricted writer session, repeat `--not-run CHECK` using the printed
check names for checks the session cannot run. Report each unavailable check and
its reason in the handoff. An incomplete run without a failed check exits 2.
The lead reruns the command with the same focused nodes and completes all checks
on the host before opening the PR.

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

### Flaky tests

Give each flake an issue and a `@pytest.mark.flaky`-style marker or skip that names the issue. When attempts disagree, rerun full CI rather than only failed tests.

Before wiring any library-only component (A2A, MCP, ExtensionHost, Work/Skills, Search, Approval, durable plans) into the CLI, review the [deferred defects](docs/history/deferred-defects-2026-10-20.md) and fix #225, #234 and #238 first (#241).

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
Finish related changes and tests locally, then open one focused PR. Group small
fixes in one area (for example diag and monitor, or docs and lessons) into one PR
rather than one PR per fix: every PR and every push runs the full CI matrix.
Repeat the closing keyword for each issue the PR resolves; for a partial fix use
`Refs #N` instead and list the remaining items on the issue, because a closing
keyword closes the whole issue. Public issues and PRs use generic wording: no
local paths, host names or private workspace names. When deferring a proposal,
record the reason and the condition that would reopen it on its issue.
Follow the [PR gates](#releasing). For security vulnerabilities, see [SECURITY.md](SECURITY.md).
<a id="changelog-fragments"></a>
Record user-facing changes in one new `changelog.d/<short-slug>.md` file per PR, using `- ` bullet lines.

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

Use the [reporting procedure](docs/feedback-loop.md#reporting-issues-and-experiences)
for bug reports, feature requests and experience reports. See
[SECURITY.md](SECURITY.md) for security vulnerabilities.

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

The [feedback loop](docs/feedback-loop.md#the-loop) covers triage, lesson
updates, release notes and catching up after upgrades.

## Rules from incidents

- **LIVE gate fixtures must match provider output.** Include real provider
  output shapes such as IANA zone names in mocked quota fixtures and cover
  missing timezone databases on Windows. See the [0.15.2 release notes](CHANGELOG.md#0152---2026-10-12).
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

Cut on owner demand or at most weekly. Batch fixes into the next cut unless a
hotfix is needed.

<a id="release-lessons"></a>

Routine code and docs PRs need CI only. Release tooling, safety and data-loss
paths also need one independent PR review. Resolve open SAFETY findings before
merge. Docs-only work stops at merge. The `main-ci-pass` ruleset requires
`ci-pass` and permits merges from branches behind main. A release requires
green CI on its exact main SHA.

For a PR that requires review, give the reviewer the frozen full PR head SHA
and the [reply frame](docs/roles/reviewer.md#scoring-review), and save each
reply unedited with its `Reviewed-SHA` line. Summarize only the original
reply; if it does not parse, get a re-answer in the frame or keep the PR open. Before merging, run
`peerhub review summary --expect-sha SHA PATH [PATH ...]` with the current full
PR head SHA. If a check fails or the head changes, obtain a review of the
current head and verify it before merging. The command passes OBJECT verdicts
too: it proves format and SHA, not approval. Read each verdict and
open SAFETY finding ([reviews and votes](docs/collaboration.md#reviews-and-votes)).

Follow the [release workflow](docs/release-workflow.md) to prepare, verify,
publish or resume a cut.

### Local live gate

Provider tests spend real quota or API credits and require explicit opt-in.
`python -m tools.live_gate --yes` sets `PEERHUB_LIVE=1` and runs the `live`,
`slow`, and `e2e` stages separately. These checks are observational and never
block a release. The tool refuses CI, and the live fixtures skip when run in CI
or without `PEERHUB_LIVE=1`. For a direct pytest invocation, set that variable
and select the intended marker or case under `tests/communication/live`.
Soak requires a separate `PEERHUB_SOAK=1` opt-in.

Use `--only` to select a stage. For the `live` and `canary` stages, add `--peer`
to limit calls to one provider. The optional canary stage measures usage,
native resume recall, writable sentinel creation, and cancellation. For example,
`python -m tools.live_gate --yes --only canary --peer cx` runs just the Codex
canaries. The fresh/exact session selector canary additionally requires
`PEERHUB_SESSION_SELECTION_LIVE=1` and makes four asks per selected provider.

## Development evidence

<a id="restricted-windows-shell-guidance"></a>
### Restricted Windows shell guidance

In restricted Windows cx sessions, run native commands directly, one command per shell call. PowerShell pipelines
that capture native output can fail with WinError 5 on the sandbox's dotnet named pipe. To capture output, redirect
it to a file; when a pipeline is needed, run it through `cmd /c`. Do not use `pytest ... | tail` in this environment.

For focused verification, run `python -m pytest -q --tb=line <files>` directly and inspect its exit code and output.
See the [cx Windows sandbox workflow](docs/adapters/cx.md#windows-sandbox-workflow) for scratch and `tmp_path` limits.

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
