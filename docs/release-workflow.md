# Release workflow

**Current procedure.** Follow [Releasing in CONTRIBUTING](../CONTRIBUTING.md#releasing)
for release commands and gates. Run pyright and the local tests required by the
release tier. Candidate CI runs on the exact release SHA, either on a trusted
frozen branch before integration or on `main` after a squash merge. The lead
walks through the CLI by eye and publishes the staged draft with `release_flow
publish`. Follow the [profile checklist and refresh
recipe](model-profiles/README.md#refresh-from-installed-clis) for profile changes.

**Procedure since 0.30.5** (cut line, lanes and corrections: [the 0.30.5 plan](design/release-path-0.30.5.md)). Release tiers and
`release_flow prepare → run → publish` follow the owner-approved decisions in
#562. The supported matrix is Windows with Python 3.14 and 3.15, shipped in
0.30.3 (#542, restoration tracked in #541). The lead owns Git writes and the
release. Peers implement in their worktrees or review a fixed diff.

The 0.30.5 cut uses the post-merge path because it changes the release controls.
Main push run 47078210830 on 6bdf22f7 passed both the legacy full matrix and
shards on the same SHA. Issue #571 retired the legacy jobs after that parity run.
A hold (failed test, corrupt artifact, invalid receipt, failed reuse verification,
unresolved review defect) never switches paths. The ordinary path is used only
when pre-merge eligibility cannot be established.

## 1. Tracks

Classify a PR from its base to its head. For a cut, the **classification
base** is the commit tagged by the immediately preceding published release
in release history, ordered by publication time and excluding the current
tag. Before the cut is published, use the latest eligible entry and pin it
at intake. Classify the cumulative diff from that base to the proposed head,
even for a version-only PR. Inspect both paths of renames and the old side
of deletions. Carry forward applicable risk labels and touched pins.

| Track | What changes | Destination |
|---|---|---|
| Repository-only | Only allowlisted unshipped changes. Examples include prose outside package metadata, tests, and maintainer tooling or CI with no intended change to installed behavior or distributions. | Tier 0. Integrate without a PyPI upload. |
| Profile/CLI data | Local overlay changes, or an isolated change to packaged CLI profiles, documented bindings, or related policy data. Allow reproducibly generated views, expected-data fixtures, and release bookkeeping alongside them. | Apply an overlay locally. A packaged change takes Tier 1, 2, or 3. |
| Code | Any other shipped change, change to distribution contents or metadata, or path whose impact the classifier cannot resolve. This track also covers mixed code and profile diffs. | Tier 1, 2, or 3. Release when the shipped change is ready. |

An overlay refresh of existing bindings uses the apply-now steps linked in
section 5 and skips the repository release stages. New profiles, retirements
and policy changes use the broader profile tiers when promoted. A version bump,
release notes and state updates take the track of the underlying change.

## 2. Tiers

Evaluate Tier 0 first, then the full-review triggers, then Tier 1. Tier 2
requires a positive subsystem match. Unclassified changes take Tier 3. Use
reviewed path, field, and subsystem maps. Check the changed content where a path
can contain both data and logic. For example, compare the parsed README metadata
input, TOML keys and resolved aliases, and syntax around an edited display literal.

| Tier | Entry criteria | Who can raise the checks |
|---|---|---|
| 0 · Repository only | Repository-only track. Use the guarded stages if a full-review trigger or risk label applies, including changes to CI, evidence policy, shared test infrastructure or a requirement-pinned test. | Classifier sets the floor. Lead confirms release impact. Reviewers can flag a broader impact or a guarded change. |
| 3 · Full review | Any non-0 diff touching shared Core, storage/schema, process or platform boundaries, auth or quota policy, dependencies or build, resolver or launch logic, probe trust, the release classifier or its rules, CI or release gates, shared test infrastructure, requirement rows or pinned tests, multiple subsystems, or an unknown scope. `risk:full` or `guide-impact` also applies this floor to a shipped change. | Classifier, lead or either reviewer. The owner must approve superseding a frozen decision. |
| 1 · Small fix or approved profile data | **Code.** One allowlisted presentation module or wording-only packaged guidance card plus focused tests and release bookkeeping. Only display literals or approved wording fields change. Parser contracts, output schemas, safety guidance and behavioral changes are outside this tier. **Data.** Existing CLI bindings only. The parsed diff is confined to allowlisted profile fields, existing alias targets and overrides, observed versions, pool mappings, cards, dated evidence and generated views. The owner approves the effective delta, including aliases affected indirectly. Tests may change approved expected data, subject to the requirement-pin rule. | Classifier checks scope and the effective data delta. Lead or either reviewer can raise the tier. The owner decides profile policy. |
| 2 · Bounded behavior | One mapped CLI or extension subsystem and its tests, or a data-only profile addition, retirement or seat-policy change. All changed paths and fields are accounted for and no Tier 3 trigger applies. | Classifier sets the floor. Lead records the design decision. Either reviewer can raise the tier. |

The lead records the classification base, head, labels, track, tier, reasons,
changed requirement pins, main CI health since that base and the checks due.
The candidate matrix supplies full deterministic coverage on the exact SHA.
Local test scope follows the tier.
At release intake, list ready fixes on stalled draft PRs and record an explicit
ship, split or defer decision for each.

## 3. Stages and timing

0. **One-time validation before landing the implementation.** Run a
   protected-branch dry run with the `main-ci-pass` ruleset and the lead's
   normal permissions. Prove that a successful PR `ci-pass` attached to the
   exact proposed SHA lets the lead advance the protected ref by plain
   fast-forward, without a ruleset bypass. Record the PR check's SHA and the
   resulting ref SHA. A check on a synthetic PR merge SHA cannot satisfy this
   design. Keep the post-merge path if the dry run cannot prove the update.
   Step 0 measured six shards per cell at about 8.5 minutes balanced (#562), so
   candidates run eight shards per cell, balanced by committed JUnit weights
   (`python -m tools.ci_platform shard-weights`).
   Measure dispatch-to-green across both cells, including the union verifier
   and Python 3.14 inventory. The eight-shard spike took about 12 minutes from
   plan to merge. Rehearse the recurring path without bootstrap parity and
   meet the 6–8 minute target or obtain the owner's revised budget before its
   first production use.
1. **Classify.** Record the classification and acceptance checks. Recompute it
   on the final cumulative diff.
2. **Analyze.** Gather facts, reproduce bounded or risky failures, and identify
   affected contracts and requirement pins. Use [Seats by stage](collaboration.md#seats-by-stage-owner-2026-12-02).
3. **Design.** Record the chosen mechanism. For Tier 2, reuse an accepted
   design that covers the change. For full review, compare alternatives with
   another model family before implementation.
4. **Implement.** Keep the change and its tests in scope. Prepare version, notes,
   STATUS and NOW in the release PR. For the fast-forward path, the lead
   squashes the branch locally onto current `main` and records that SHA as
   the integration base. Create a branch and PR for each freeze, with branch
   name `rel/<ver>-ff<N>` and a per-version counter starting at 1. Force-push
   is denied, including on freeze branches.
5. **Verify + Candidate.** Start local tests and pyright, CLI review, independent
   reviews and PR CI together, as applicable. Use focused local tests for Tiers
   1 and 2 and the full local suite for full review.
   - **PR routing.** Use the light route only for a version-changing PR
     with `github.base_ref == "main"` and an active freeze record from
     `release_flow freeze`. Before pushing an eligible head, the flow writes
     JSON `{head, integration_base, version, written_at}` to the lead-controlled
     Actions variable `PEERHUB_RELEASE_FREEZE`. The record is stale when
     `head` differs from `pull_request.head.sha` or `integration_base` differs
     from `pull_request.base.sha`. Plan uses the event SHAs and checks the
     version. Only when `ci_platform plan` selects light CI do jobs check out
     `github.event.pull_request.head.sha` for installed-package smoke and
     pytest oracle. The light `ci-pass` asserts HEAD equals that SHA, reports
     on it and permits the Windows skip only when both lanes pass. Other PRs,
     including fallback, test `github.sha`. Prose runs the documentation tests
     selected by `python -m tools.ci_platform doc-tests`. Non-prose and
     checked-docs changes run the full Windows suite, including changes to
     `docs/model-profiles/` and `docs/lessons.md`. Routine Tier 0 runs affected
     local checks, an independent review and its PR CI. Guarded Tier 0 uses
     full-review checks for the affected boundary. Run CLI review when a
     repository-only change affects CLI capture or evidence.
   - **Trusted candidate.** In parallel with verification, `release_flow run`
     checks the [protected candidate inputs](#protected-candidate-inputs)
     before dispatching branch CI. When the inputs change or equality cannot be
     established, squash-merge the verified ordinary PR and run Candidate on
     the resulting `main` SHA with fresh preparation evidence.
   - **Candidate coverage.** Require both Windows cells and the
     [shard and serial evidence](#shard-and-serial-evidence) below. The
     dedicated Python 3.14 inventory job retains pyright and
     `verify-marker-inventory`, then runs `pytest -m platform_sensitive` and
     `verify-junit` against `ci/platform_sensitive_tests.txt`. The inventory
     run is outside the shard partition. JUnit `skipped` covers skip and xfail.
   - **G3 and evidence.** Start G3 in a clean checkout of the candidate after
     local tests and preflight pass, the first independent review pass completes
     with no outstanding functional defect, and the lead opts in to quota spend.
     Use `prepare --g3-only` for that preliminary approval. Tier 3 full review
     and both reviews are required for integration.
     Candidate CI and the remaining verification can continue during G3. Bind
     source and live evidence to the tested SHA.
     `release_flow run` reads stored ag quota before G3. Every other provider's
     tests remain selected. The candidate's pinned ag profiles determine the
     expected pools. A non-pinned or unmapped ag profile prevents deferral.
     The newest capture must come from a successful ag /usage probe and cover
     every mapped pool, with each pool reporting its own measured
     zero or an explicit provider-disabled reading and at least one measured
     zero. Stores with older untagged readings need a fresh capture using the
     candidate's quota collector. G3 defers every live node that spends
     exhausted ag quota, including its runtime canary, quota probe,
     and public ask parameter.
     Slow and e2e deselections inherit the runtime snapshot. Publish uses the
     runtime report stamp to judge quota freshness and applies the candidate's
     quota TTL from each observation time, before any exhausted pool resets.
     Deferral verification requires all three reports. Start a fresh G3 run
     after an incomplete run with deferrals. Every selected live test must
     pass. Run, resume, and publish verify the exact remaining
     node IDs in each stage. The head-bound `g3.xml` records every mapped pool,
     and publish recomputes the pool set from the candidate.
     Update `G3_NODES` when a live node ID changes. A package test compares the
     table with pytest collection for each G3 stage.
     SHA-256 checks snapshot integrity and does not authenticate its origin.
     Rerun each named deferred case after the reset printed by the flow.
     Record the trusted CI workflow, run and attempt and the source and live
     report digests. Require all mandatory source and live checks. Retry
     against the same SHA only while the retained evidence is current.
6. **Integrate.** For the fast-forward path the lead waits for verification and
   candidate evidence, checks that `main` still equals the recorded integration
   base, and runs `git push origin <sha>:main` as a plain fast-forward. The
   successful PR `ci-pass` on that SHA satisfies `main-ci-pass`. On a changed
   head, moved base or lost push race, clear the freeze, close its PR and
   explicitly cancel queued or running candidate and PR CI. PR CI groups by
   PR number, so a new PR cannot cancel the old run. Reclassify after the
   squash and gather evidence and `ci-pass` for the new SHA. After two base
   moves for a release, log both SHA changes and the reason and use the
   post-merge path. A UI merge abandons that cut's existing draft and
   invalidates the freeze. Run `release_flow prepare` again on the merged
   commit. The [push-CI reuse route](#push-ci-reuse) monitors `main` health.
   Tier 0 integrates after verification and goes straight to Close.
7. **Publish.** With the Trusted Publisher preflight and candidate checks
   satisfied, `release_flow publish` looks up the recorded draft by release ID
   and checks for its one `release-receipt.json` asset. Persist the expected
   receipt bytes locally, upload the asset if absent, then read it back and
   verify the binding. If a crash left the matching receipt on the draft,
   reuse it. Multiple receipt assets, different bytes or an uncertain asset
   read block the flip. Fetch `origin/main` and require the SHA on its
   first-parent history. Require a completed green latest exact-SHA `main` push
   and a green hosted dry run for the staged receipt. On a lost flip response,
   reread the release by ID.
   [Hosted publication](#hosted-publication) gates PyPI upload.
8. **Close.** Check the clean exact-version PyPI install and version. Verify
   the shipped wheel against the tag, including license, long description and
   RECORD hashes, and verify notes and release assets. Upgrade the maintainer
   environment when idle. Reconcile NOW and record issue dispositions. For a
   Tier 0 change, close after the repository checks and issue updates.

### Protected candidate inputs

`ci/release-protected-paths.json` is the single manifest for the coverage
test, `release_flow` and the hosted verifier in `tools/release_ci.py`. It
protects itself, all of `.github/workflows/` and `ci/` (including
`ci/platform_sensitive_tests.txt`), `tools/ci_*`, `tools/release_*`,
`pyproject.toml`, every `conftest.py`, shard and collection helpers,
imported CI code, policies, gate definitions and test catalogs. The coverage
test audits Python `open` events during hermetic plan and verify runs and
statically parses paths in workflow `run:` steps. Undeclared control inputs
fail the test. The manifest declares source, version and test payload as
data. It protects control code and policy even alongside that payload.

Use the manifest from the recorded integration base and check protected
paths in both Git trees. Compare Git blob bytes and require paths and modes
to match. A shallow clone, missing base or blob, or a rename affecting either
side of a protected path prevents proof of equality. A mismatch or missing
proof selects post-merge before dispatch and disqualifies branch evidence
at publication.

### Shard and serial evidence

`tools/ci_platform.py` owns shard assignment and verification. Independently
collect the full deterministic per-cell `pytest --collect-only` set before
any shard or serial selection. Preserve full parametrized node IDs in the
reports. Each shard and serial report contributes a disjoint set, and their
union must equal that collection exactly. Verify report provenance and
outcomes before merging. Missing, unexpected or repeated IDs fail the cell,
including a case dropped by the assignment itself.

Merge the verified shard and serial JUnit into the existing per-cell
artifacts `junit-g2-rc-matrix-windows-latest-py3.14` and
`junit-g2-rc-matrix-windows-latest-py3.15`. Keep individual reports for
verification. `tools/release_ci.py` expands `REQUIRED_JOBS` from the
candidate's protected `ci/release-shard-plan.json`. Require all shards,
serial jobs, the dedicated Python 3.14 inventory job, both cell verification
and merge jobs, and `ci-pass`. Full PR and ordinary main push CI run the
same shards, serial timing checks, platform inventory and union verification.
On those runs and on the weekly schedule, the verifier appears as `windows-merge`.
Release selection requires the candidate merge job names, and only candidate
runs upload release artifacts. Prose-only PRs keep the Windows documentation
lane, and prepared release PRs keep the light checks.
`retry_is_safe` uses that same plan. Allow one failed-only retry for a
cancelled shard with only dependent jobs blocked and all other jobs healthy.
Retain successful reports from earlier attempts only within the same run,
SHA and shard plan, and rebuild merged JUnit from the effective successful
jobs. An actual test or verification failure, or a missing required job,
is ineligible for this retry.

### Push CI reuse

On a `main` push, the plan job needs `actions: read` for the
`tools.release_ci` evidence lookup. `ci_platform plan` emits `reuse=true`
only for verified evidence on the exact SHA, sets `full_matrix=false` and
`windows_suite=skip`, and runs only the evidence re-verification job.
`verify_ci_results` accepts that skip only when re-verification succeeds.
A reuse push run never counts as a candidate run. When `select_ci` finds
one, it adopts the original verified candidate or holds if that evidence
cannot be recovered. It stops selection without dispatching another candidate run.

Before considering an unchanged-version dispatch, `release_flow run` waits up
to 30 minutes for the identified exact-SHA main push and attempt to complete.
It polls every 60 seconds and reports progress at most once every five minutes.
A failed, cancelled, foreign or superseded run or a timeout blocks selection.

With absent or wrong-SHA evidence, a version-changing push runs post-merge
candidate CI. For an unchanged version, wait for any identified ordinary
push CI run to succeed. Under R17, dispatch sharded candidate CI with
`gh workflow run ci.yml --ref main -f full_matrix=true` only while the main
tip matches the intended SHA. Require the resulting run's
`head_sha` to equal that SHA. If the tip has moved or the run has a different
SHA, hold and have the lead re-cut. Failed re-verification makes `main` CI
red. `publish.yml` verifies candidate evidence independently of push CI.

### Hosted publication

`publish.yml` is the blocking gate for PyPI publication. It independently
verifies notes, tag, checkout and event SHA, receipt, run and attempts.
Both `release_flow publish` and the hosted gate fetch `origin/main` and
require an exact SHA match in `git rev-list --first-parent origin/main`.
A later main tip is allowed. A side-branch ancestor, failed fetch or
unverifiable history blocks publication.

For a hosted dry run, `release_flow publish --dispatch-dry-run` supplies the
staged release ID and expected tag. The `draft-release` job uses
`contents: write` for GitHub's draft-read permission, with no checkout or
repository code. It checks the draft's ID, tag, state and target SHA, then
checks that the metadata and asset IDs remain stable while it downloads
the staged receipt and three G3 reports. The archive manifest records the
release ID, draft `updated_at`, workflow run ID and run attempt. The
read-only candidate and live-validation jobs download by immutable artifact
ID, verify the archive SHA-256 and compare the manifest with the current run,
attempt and draft reader's timestamp before verifying the release, receipt
and reports. If a partial rerun reuses an older snapshot, dispatch a fresh
dry run to capture the current draft.

Run the verifier code from the fetched `main` checkout. For pre-merge
evidence, the receipt's `integration_base` must be the candidate's parent
on that first-parent history. Prove byte equality of protected inputs
before loading the shard plan from the candidate's protected tree.
Validate same-repository workflow and report provenance. For post-merge
evidence, use the reviewed, squash-merged candidate tree for the plan.
Require the same-repository `main` push run or its exact-SHA R17 dispatch.
Its push `before` must match the receipt's `integration_base` and the
candidate's first parent. Branch dispatches cannot supply post-merge evidence.

Preserve G0/G1/G2 source coverage, G7 invariants, G3 live evidence and
artifact-bound G4. After G5 passes on a published event, the read-only
`prepare-upload` job verifies the staged receipt and live release assets,
checks the G5 bundle, then rechecks the release binding before planning an
upload of the exact packages recorded in that bundle.
The `publish` job has OIDC permission and runs only the pinned download and
PyPI publish actions. It downloads the prepared files by immutable artifact
ID. Keep G4 in Publish for the baseline. If its build moves into Candidate,
bind G4 to the digest of each tested wheel and sdist and upload those same files.

If the hosted workflow fails after the flip, correct the cause and rerun
the original `published` event workflow in Actions with the same tag and
SHA. Every retry of `publish` needs `prepare-upload` in the same attempt,
including a retry after a plan download failure before any PyPI upload.
The fresh plan accounts for files already on PyPI.
`workflow_dispatch` stays a dry run. Retain the G4-bound files by tag
and SHA before attempting upload and reuse them on subsequent runs. The
`pypi-<tag>` group serializes runs. Inside that group, before upload,
check the exact version on PyPI. A run that finds
all expected files with matching digests still verifies the current attempt's
plan and exits successfully. With a matching partial upload, upload only the missing files.
A conflicting digest blocks upload.

### Classification receipt

The JSON receipt contains `head`, `tier`, `classification_digest`,
`integration_base` (the main parent recorded at integration) and references
to preparation and candidate evidence. It stores the inputs to the
classification digest, exactly a JSON object with `base` (the
classification base SHA), `head` (the release SHA), `diff_digest` and
`labels` (the recorded label strings, including their original spelling,
deduplicated and sorted by UTF-8 bytes). Serialize it with
`json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))`.
Hash the UTF-8 bytes with SHA-256 and store the digest as lowercase hex.

`diff_digest` is SHA-256 of the changed tree entries from `base` to
`head`, sorted by raw repository path bytes. For each entry, append the
path, old mode, old object ID, new mode and new object ID in that order,
terminating each field with NUL. Use six-digit octal modes, full lowercase
object IDs, and zero modes and IDs for an absent side. Treat renames as
deletion and addition. Store the digest as lowercase hex.

`publish.yml` verifies the classification-base tag under section 1, matches
the diff digest against Git and verifies the classification digest and
recorded labels against preparation evidence. Run the classifier from the
classification-base tag and require `floor_tier(diff, labels) <= receipt.tier`
using those verified labels. Changes to the classifier or its rules force
Tier 3. For the 0.30.5 bootstrap, the 0.30.4 base predates the classifier,
so the hosted gate sets the floor to Tier 3 directly. An absent base
classifier blocks later cuts.

The CLI review captures the public help tree, `guide`, explain topics, and
documented runtime and display variants against a fixed, sanitized fixture.
Compare against the classification-base tag under the same settings. Fail on missing
variants, unexpected exits, tracebacks or timeouts. The lead reads the changed
output, including both monitor layouts when affected. Read the full capture if
there is no baseline or the capture semantics changed. Bind approval to the
head, baseline, fixture and capture digest.

Every release needs two independent reviews of the change on the frozen head.
Reviewers are independent of the writer and from different model families. The
mean score must be at least 80 and no functional defect can remain. Give the
reviewers the changed pinned-test functions and their requirement rows. One
opt-in top-tier seat can serve in a hard stage when the usual seat falls short.

**Timing matrix.** Every numeric range below is a **target**, in elapsed
minutes for one successful pass. A dash skips the stage. Tier 0 cells list
routine / guarded budgets. Tier 1 cells with two ranges list small fix /
approved profile data. The release totals assume the fast-forward path.
Verify + Candidate counts the longest concurrent path, including G3's start
dependencies. Integrate covers the lead's ref update. Publish ends at PyPI
upload. Close includes install and artifact checks.

| Stage | 0 · Repository only | 1 · Small fix or approved profile data | 2 · Bounded | 3 · Full |
|---|---|---|---|---|
| Classify | 0–1 | 0–1 | 0–1 | 0–1 |
| Analyze | — / 5–12 | — | 3–6 | 5–12 |
| Design | — / 6–15 | — | 0–6 (skip with accepted design) | 6–15 |
| Implement | 6–13 / 20–45 | 6–13 / 1–3 | 13–27 | 20–45 |
| Verify + Candidate | 6–7 / 11–35 | 6–8 | 6–12 | 12–17 |
| Integrate | 1–2 | 1–2 | 1–2 | 1–2 |
| Publish | — | 4–5 | 4–5 | 4–5 |
| Close | 1–2 | 5–10 | 5–10 | 5–10 |
| **From frozen head to PyPI** | — | **11–15** | **11–19** | **17–24** |
| **From classify to PyPI** | — | **17–29 / 12–19** | **27–59** | **48–97** |
| **From classify to close** | **14–25 / 44–112** | **22–39 / 17–29** | **32–69** | **53–107** |

The candidate matrix budgets 6–8 minutes. Smoke, oracle and their PR
`ci-pass` budget 6–7 minutes concurrently. The combined ranges allow about
80 seconds for G3 after its prerequisites.

**0.30.3 baseline.** PR `ci-pass` took 46.8 minutes, mostly the
`windows-platform` full suite. Candidate CI took 37.7 minutes (run 46958732766)
and `publish.yml` took 4.6 minutes. Observed wall time from frozen head to PyPI
was about 52 minutes. Decision 8 uses the measured 4.6 minutes to budget
4–5 for Publish, moving the Tier 1 target from 10–13 to 11–15 minutes.

## 4. Escalation, downgrade and batching

- Reclassify when a new path, changed contract or reviewer finding changes the
  scope. A functional defect holds integration and publication. Fix it, freeze
  the new head and renew the head-bound evidence. A review score below the bar
  holds the release too.
- Labels can raise the floor. Downgrade only after removing the triggering
  scope or documenting a classifier error and recomputing the floor. The lead
  records the reason and any changed checks. Escalate seats using the stage
  rules. A repeated implementation failure can warrant `deepthink`; two
  objections on the same design mechanism warrant redesign or one opt-in
  top-tier seat. Mechanical follow-ups use a fresh `standard` or `effort` lane.
- Batch compatible, ready changes in one version bump, with one classification,
  review pair, candidate run and publish for the cumulative diff. Mixed batches
  inherit the highest applicable review floor. Cut urgent fixes independently
  when the cumulative diff allows it.
- An overlay refresh and a Tier 0 change need no release. A wheel description
  edit, packaged guidance edit or build fix intended to reach users goes
  through a release. Exercise a publish-workflow-only change with an
  [evidence dry run](../CONTRIBUTING.md#releasing).

## 5. Profile track

See [Profile refresh and release](model-profiles/README.md#profile-refresh-and-release) for local overlays, promotion and evidence.

### Issue 562 verification

| Finding | 0.30.5 verification |
|---|---|
| Publish ancestry | [Publish selects using `--require-on-main`](../.github/workflows/publish.yml#L152). [The verifier checks first-parent ancestry](../tools/release_ci.py#L126) and rejects shallow history. |
| Trusted branch workflow | [Protected tree comparison and first-parent check](../tools/release_ci.py#L210) precede branch evidence acceptance. [The freeze path](../tools/release_flow.py#L1277) checks them before dispatch. The [manifest](../ci/release-protected-paths.json) covers the workflow and tools. |
| Platform inventory | [Candidate inventory](../.github/workflows/ci.yml#L286) runs Python 3.14 pyright, marker inventory and platform pytest. [Strict JUnit verification](../tools/ci_platform.py#L806) rejects skip and xfail. |
| Exact-SHA integration | [Freeze](../tools/release_flow.py#L594) and [integrate](../tools/release_flow.py#L1317) check the base and exact-head PR gate before the plain fast-forward. The Step 0 ruleset probe showed the push blocked before `ci-pass` and succeeded after. |
| Candidate budget and coverage | [Eight weighted shards per Windows cell](../.github/workflows/ci.yml#L211) and [independent collection and union verification](../tools/ci_platform.py#L687) landed. Spike A's 12 minutes exceeded the recurring target. |
| Light PR and push reuse | [CI plan](../tools/ci_platform.py#L262) selects the light exact-head route only for a current eligible freeze, or reuse for an exact-SHA candidate. [Candidate reuse](../.github/workflows/ci.yml#L178) verifies the original reports. [R17](requirements.md) governs only the unchanged-version recovery dispatch. |
| Publish budget and receipt | Publish budgets 4–5 minutes. [Canonical JSON](../tools/release_receipt.py#L53) binds the SHA, tier, classification and evidence digests in one staged asset. |
| Automated publication | [The publish command](../tools/release_flow.py#L1456) stages and flips by release ID after dry-run and main push checks. [Hosted upload](../.github/workflows/publish.yml#L418) deduplicates matching PyPI files. |
| Simplifications | Verification and candidate are one stage before Integrate and Publish. Approved profile data is a Tier 1 criterion and its procedure lives in the [profile README](model-profiles/README.md#profile-refresh-and-release). [Classification](../tools/release_classify.py#L571) preserves tier-local checks and candidate coverage after red main. [G3 preparation](../tools/release_flow.py#L77) allows the first defect-free review to unblock opted-in live checks, and [the CLI retires CI-first](../tools/release_flow.py#L1556) for 0.30.5 onward. |

Before using the fast path in production, run Spike B on a disposable protected
repository seeded with the assembled 0.30.5 controls. Rehearse freeze, light PR,
branch candidate, plain fast-forward, push reuse with zero new matrix jobs,
and the staged-receipt hosted dry run. Repeat with a protected change and verify
the post-merge path. Record run IDs, attempts, refs, report hashes and
dispatch-to-green time. If the recurring path still exceeds eight minutes,
measure an alternate shard split or obtain the owner's revised target.

## 6. Enforcement and tooling roadmap

Shipped rows describe delivered behavior. Planned rows propose
[requirements registry](requirements.md) entries and their behavioral pins.
Update the current instructions and verifiers when their replacements land.
Preserve frozen owner rows and the exact-SHA evidence policy.

| Tool | Proposed requirement row | Pinning test | Release | Status |
|---|---|---|---|---|
| Structured `model_ping` (#554) | `R-profile-probe-result` — Each probe records requested and observed binding, executable identity and version, probe version, time, outcome and sanitized provider cause. | Selection plus quota refusal stays pending. Wrong model, timeout and a reply containing “no PONG” fail. Effort is recorded only when observed. | 0.30.3 | `shipped (0.30.3)` |
| Profile refresh tool | `R-profile-overlay-apply` — Plan, verify, apply, drift display and rollback use the approved effective diff and checked overlay revision. | Cover workspace shadow, alias changes, `PARTIAL` with exit 0, version drift after a verified apply, a concurrent edit and a conflicting rollback. | 0.30.3 | `shipped (0.30.3)` |
| Profile renderer with `--check` | `R-profile-derived-views` — Packaged resolution matches the approved effective matrix and generated views reproduce the cited evidence. | Reject a different catalog-valid model, a hand-edited generated row, replayed evidence and a moved alias target. | 0.30.3 | `shipped (0.30.3)` |
| CI and package support (#542) | `R-release-platform` — Supported interpreters, candidate source cells and built-distribution cells agree on Windows with Python 3.14 and 3.15. | Compare package support declarations, CI cell sets, required jobs and evidence verifier expectations. Reject either missing cell. | 0.30.3 | `shipped (0.30.3)` |
| Windows PR routing | `R-ci-prose-doc-tests` — Prose-only PRs install dependencies and run Windows pytest modules discovered from repository docs references. | Pin prose routing, installation before execution, docs test discovery and the full-suite route for non-prose. See the [registry](requirements.md). | 0.30.3 | `shipped (0.30.3)` |
| Shared classifier | `R-release-tier` — Preparation derives track, tier and checks from the cumulative diff and risk labels and records main CI health. Classifier changes force Tier 3. | Cover renames, deletions, README metadata, mixed and unknown paths, pinned tests and an attempted lower label. Select the preceding published tag by history, excluding the current tag. Red or unknown main CI preserves tier-local checks and the full candidate matrix. | 0.30.5 | `shipped` |
| `release_flow prepare` and CLI capture | `R-release-prepare` — Integration requires current local checks, applicable CLI approval, PR CI and two qualifying independent reviews for the release head. | Reject a missing variant, traceback, stale approval, same-family reviews, a below-bar mean or an unresolved defect. | 0.30.5 | `shipped` |
| Profile promotion check in `prepare` | `R-profile-promotion` — Tier 1 data promotion verifies the approved effective delta in a clean packaged configuration and requires the normal review and exact-SHA gates. | Reject a personal overlay masking a bad default, a mixed code/data diff claiming the Tier 1 data criterion, a missing Windows cell and a stale receipt. | 0.30.5 | `shipped` |
| Release PR routing | `R-ci-release-pr-light` — Amends `R-ci-prose-doc-tests` and `R-ci-checked-docs`. Only a version-changing PR to `main` with a current freeze uses the head SHA and smoke/oracle route. Ordinary PR checks use `github.sha`. | Reject a synthetic light checkout or failed lane. Missing freeze, changed head or changed base selects ordinary CI. Cover ordinary prose, checked docs and code. | 0.30.5 | `shipped` |
| Candidate CI and `release_flow run` | `R-release-candidate` — CI installs with uv and uses the frozen or squash-merged SHA. Disjoint shard and serial reports must cover independent per-cell collection, including parametrized IDs. Require the Python 3.14 inventory job with pyright, `verify-marker-inventory`, inventory execution and `verify-junit`. | Drop a parametrized case and reject the reports. Reject missing, duplicate or unexpected cases, missing jobs, stale attempts, either pyright or marker verification failing, and skip/xfail in the inventory. Pin job mapping, artifact merge, safe retry and G3 prerequisites. | 0.30.5 | `shipped` |
| Pre-merge workflow trust | `R-release-trusted-workflow` — Verify protected bytes and the integration parent before accepting branch evidence. Hosted checks use the base-tag classifier, candidate plan and fetched-main verifier. Unproved equality requires post-merge evidence. | Fail on undeclared control inputs, shallow history, absent base, protected renames, unequal bytes or wrong ancestry. In a skew test, advance main to a different classifier and plan. Assert the base-tag classifier and candidate jobs still apply while the verifier runs from fetched main. | 0.30.5 | `shipped` |
| Exact-SHA integration | `R-release-fast-forward` — Advance by plain fast-forward after exact-head PR and candidate checks. Close obsolete PRs, cancel both CI runs and log squash fallback after two base moves. | Step 0 proves the protected update. Simulate two moves and confirm new branches, cancellation and rejection of stale evidence. A UI merge abandons the draft and requires fresh preparation. | 0.30.5 | `shipped` |
| Candidate reuse on main push | `R-ci-candidate-reuse` — `reuse=true` on verified exact-SHA evidence routes push CI to health verification. Reuse runs never qualify as candidate runs. `select_ci` stops at reuse and adopts the original candidate or holds. | Assert candidate selection excludes reuse runs and `select_ci` dispatches no second run. Wrong-SHA or absent evidence routes a version-changing push to post-merge CI. Failed reuse makes main CI red. | 0.30.5 | `shipped` |
| Unchanged-version candidate dispatch | [R17 and R-release-push-route-wait](requirements.md) — Wait for the exact-SHA main push attempt. If ordinary push CI succeeds and verified reuse evidence is absent, dispatch sharded candidate CI for that SHA. If the tip moved or the dispatch lands on a different SHA, hold for a re-cut. | Pin active pushes, reuse, successful ordinary shards, a moved tip and a dispatch race. | 0.30.5 | `shipped` |
| Publish ancestry check | `R-release-on-main` — Hosted Publish fetches full history and requires the exact candidate on the first-parent history of `origin/main` before selecting CI evidence. Evidence comes from `main`, or from a dispatch on the frozen branch at the exact head (0.30.5). | Accept a first-parent SHA after main advances. Reject off-main SHAs including merged side-branch commits, shallow history, a missing `origin/main`, and dispatch evidence from another branch. | 0.30.4 | `shipped (0.30.4)` |
| `release_flow publish` and closeout | `R-release-close` — Verify one receipt before flipping. Require a completed green exact-SHA main push; an active or failed one holds. Hosted publication verifies receipt, Git diff, label-aware floor, candidate provenance and artifact evidence. Retry the original hosted event. | Simulate interrupted receipt upload or flip and duplicate assets. Reject diff, label or integration-base mismatches and a tier below the floor. An already failed push blocks the flip. Replay duplicate events and require no second upload for matching PyPI files. | 0.30.5 | `shipped` |
| Release timing records | `R-release-timing` — The flow records stage and attempt timestamps, outcomes and retry provenance for timing reports. | Verify queue and execution intervals and ensure overlapping checks contribute only elapsed wall time to totals. | 0.30.5 | `shipped` |

## 7. Measurement

Record UTC timestamps per stage and parallel check for ready, queued, started
and finished. Record tier, track, SHA, attempt, outcome and evidence reference.
For each CI cell retain successful JUnit and setup, call and teardown timings.
Measure shard setup, queue pressure, imbalance, evidence aggregation and serial
work in the step 0 spike and in subsequent candidate runs. Keep review wait,
runner queue, active execution, quota delays and rework visible. Record failed
and retried attempts.

Watch hosted runs with `gh run watch --interval 60` (or one `gh run view` per
check). The default three-second poll of a 40-minute full matrix, run beside
other API reads, spent the 5,000-request hourly REST budget during the 0.30.5
spikes, and every release step that reads the Actions API then fails.

Report sample counts and p50/p95 by tier for frozen head to PyPI and intake to
close. Track post-merge fallback releases separately. For Tier 0 report intake
to close only. Report the apply-now path from
CLI upgrade to verified overlay, by family and binding count. Use wall-clock
elapsed time across parallel work. The target ranges describe a successful
pass. Queueing, quota waits and rework can extend them.

Timing and scope sources are the owner decisions of 2026-12-02/03 (ledger
rows 37–46), the release-speed, tier and profile refresh advisories, the
0.30.3 observations and the owner-approved changes in #562. See the
[release lessons](../CONTRIBUTING.md#release-lessons) and
[0.30.2 changelog](../CHANGELOG.md#0302---2026-12-02) for the review bar and
release history.
