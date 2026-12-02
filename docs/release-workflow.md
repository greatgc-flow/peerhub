# Release workflow

**Current procedure.** Follow [Releasing in CONTRIBUTING](../CONTRIBUTING.md#releasing)
for release commands and gates. The release PR needs the full local suite and
pyright. Candidate CI runs on the merged SHA, the lead walks through the CLI by
eye, and draft publication is manual. Follow the [profile checklist and refresh
recipe](model-profiles/README.md#refresh-from-installed-clis) for profile changes.

**Target procedure for 0.30.4.** Release tiers and
`release_flow prepare → run → publish` follow the owner-approved decisions in
#562. The supported matrix is Windows with Python 3.14 and 3.15, shipped in
0.30.3 (#542, restoration tracked in #541). The lead owns Git writes and the
release. Peers implement in their worktrees or review a fixed diff.

The 0.30.4 cut itself takes the post-merge path because it changes `ci.yml`.
Require the existing unsharded full-suite checks on the merged SHA alongside
the new shard verification. Retain the existing source, serial,
platform-sensitive, live and package gates for this cut.

## 1. Tracks

Apply these rules in order. Classify a PR from its base to its head. For a cut,
classify the cumulative diff from the last version published on PyPI to the
proposed release head, even when the latest PR only bumps the version. Inspect
both paths of renames and the old side of deletions. Carry forward applicable
risk labels and touched requirement pins from the included changes.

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
| 3 · Full review | Any non-0 diff touching shared Core, storage/schema, process or platform boundaries, auth or quota policy, dependencies or build, resolver or launch logic, probe trust, CI or release gates, shared test infrastructure, requirement rows or pinned tests, multiple subsystems, or an unknown scope. `risk:full` or `guide-impact` also applies this floor to a shipped change. | Classifier, lead or either reviewer. The owner must approve superseding a frozen decision. |
| 1 · Small fix or approved profile data | **Code.** One allowlisted presentation module or wording-only packaged guidance card plus focused tests and release bookkeeping. Only display literals or approved wording fields change. Parser contracts, output schemas, safety guidance and behavioral changes are outside this tier. **Data.** Existing CLI bindings only. The parsed diff is confined to allowlisted profile fields, existing alias targets and overrides, observed versions, pool mappings, cards, dated evidence and generated views. The owner approves the effective delta, including aliases affected indirectly. Tests may change approved expected data, subject to the requirement-pin rule. | Classifier checks scope and the effective data delta. Lead or either reviewer can raise the tier. The owner decides profile policy. |
| 2 · Bounded behavior | One mapped CLI or extension subsystem and its tests, or a data-only profile addition, retirement or seat-policy change. All changed paths and fields are accounted for and no Tier 3 trigger applies. | Classifier sets the floor. Lead records the design decision. Either reviewer can raise the tier. |

The lead records the classification base (the last published release SHA),
the head, labels, track, tier, classification reasons,
changed requirement pins, main CI health and the checks due. Record red or
unknown main CI history since the last published tag. The release candidate
matrix supplies full deterministic coverage on the exact release SHA. Local
test scope follows the tier.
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
   Run the timing spike with six parallel shards per Windows Python cell as a
   starting point. The 37.7-minute candidate baseline divided by six is roughly
   6.3 minutes before accounting for setup, queues, imbalance and serial checks.
   Measure the entire candidate run, including the two cells, shard JUnit
   verification and the Python 3.14 checks. Adjust the split using measured
   timings. If the spike cannot reach 6–8 minutes, re-baseline the target with
   the owner before landing the implementation.
1. **Classify.** Record the classification and acceptance checks. Recompute it
   on the final cumulative diff.
2. **Analyze.** Gather facts, reproduce bounded or risky failures, and identify
   affected contracts and requirement pins. Use [Seats by stage](collaboration.md#seats-by-stage-owner-2026-12-02).
3. **Design.** Record the chosen mechanism. For Tier 2, reuse an accepted
   design that covers the change. For full review, compare alternatives with
   another model family before implementation.
4. **Implement.** Keep the change and its tests in scope. Prepare version, notes,
   STATUS and NOW in the release PR. For the fast-forward path, the lead
   squashes the branch locally onto current `main`, records that SHA as the
   integration base, and freezes the resulting PR head before collecting
   evidence. This integration base can differ from the classification base.
5. **Verify + Candidate.** Start local tests and pyright, CLI review, independent
   reviews and PR CI together, as applicable. Use focused local tests for Tiers
   1 and 2 and the full local suite for full review.
   - **PR routing.** Use the light route only for a version-changing PR
     with `github.base_ref == "main"` and an active freeze record from
     `release_flow prepare` for that exact head and integration base. The lead's
     flow writes the record in the lead-controlled Actions repository variable
     `PEERHUB_RELEASE_FREEZE` before pushing the frozen head, after screening
     it for the fast-forward path. Clear or replace the record on invalidation.
     Unrecorded heads and post-merge fallback PRs use ordinary verification.
     Release-PR jobs check out `github.event.pull_request.head.sha`. The plan
     job passes that SHA as `--head` to `ci_platform plan`. The light route
     runs installed package smoke and pytest oracle compatibility. `ci-pass`
     asserts that `git rev-parse HEAD` equals the event's PR head SHA, verifies
     the required lanes and reports on that same SHA. In the current workflow
     `${{ github.sha }}` points to the synthetic merge checkout on a PR.
     Other PRs retain the existing routing. Prose runs the documentation tests
     selected by `python -m tools.ci_platform doc-tests`. Non-prose and
     checked-docs changes run the full Windows suite, including changes to
     `docs/model-profiles/` and `docs/lessons.md`. Routine Tier 0 runs affected
     local checks, an independent review and its PR CI. Guarded Tier 0 uses
     full-review checks for the affected boundary. Run CLI review when a
     repository-only change affects CLI capture or evidence.
   - **Trusted candidate.** In parallel with verification, `release_flow run`
     checks the [protected candidate inputs](#protected-candidate-inputs)
     before dispatching branch CI. When the inputs change or equality cannot be
     established, use the 0.30.3 path. Verify and merge the ordinary PR, run
     candidate CI on the resulting `main` SHA and renew preparation evidence
     bound to a different SHA.
   - **Candidate coverage.** Require both Windows cells and the
     [shard and serial evidence](#shard-and-serial-evidence) below. Retain the
     Python 3.14 platform-sensitive inventory run with
     `pytest -m platform_sensitive` and the existing `verify-junit` check
     against `ci/platform_sensitive_tests.txt`. `verify_junit` rejects JUnit
     `skipped` entries, which also represent xfail. Pin both cases. This
     additional inventory run is outside the deterministic shard partition.
   - **G3 and evidence.** Start G3 in a clean checkout of the candidate after
     local tests and preflight pass, the first independent review pass completes
     with no outstanding functional defect, and the lead opts in to quota spend.
     Candidate CI and the remaining verification can continue during G3. Bind
     source and live evidence to the tested SHA.
     Record the trusted CI workflow, run and attempt and the source and live
     report digests. Require all mandatory source and live checks. Retry
     against the same SHA only while the retained evidence is current.
6. **Integrate.** For the fast-forward path the lead waits for verification and
   candidate evidence, checks that `main` still equals the recorded integration
   base, and runs `git push origin <sha>:main` as a plain fast-forward. Force
   pushes are prohibited. The successful PR run's `ci-pass` on that same SHA
   satisfies `main-ci-pass`. If `main` moves during Candidate or the push loses
   a race, invalidate that freeze and its evidence. Before freezing a
   replacement head or falling back, `release_flow` cancels the old head's
   queued or running candidate CI.
   Reclassify after the squash and bind new evidence and the new PR `ci-pass`
   to the new SHA. After two observed base moves for the same release, log the
   base SHAs and fallback reason and use the post-merge path. The post-merge
   path integrates after ordinary PR verification and collects candidate
   evidence on the merged SHA. The [push-CI reuse route](#push-ci-reuse)
   monitors `main` health. Tier 0 integrates after verification and goes
   straight to Close.
7. **Publish.** With the Trusted Publisher preflight and candidate checks
   satisfied, `release_flow publish` looks up the recorded draft by release ID
   and checks for its one `release-receipt.json` asset. Persist the expected
   receipt bytes locally, upload the asset if absent, then read it back and
   verify the binding. If a crash left the matching receipt on the draft,
   reuse it. Multiple receipt assets, different bytes or an uncertain asset
   read block the flip. Fetch `main` and run
   `git merge-base --is-ancestor <sha> origin/main` before flipping the draft.
   A failed ancestry check leaves the draft intact. On a lost flip response,
   read the recorded release ID again and resume according to its actual
   state. [Hosted publication](#hosted-publication) gates PyPI upload.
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
`pyproject.toml`, every `conftest.py`, and all shard, verification and
collection helpers. Include imported CI helpers and the release policies,
gate definitions and test catalogs they read. A coverage test fails on
undeclared repository reads by the candidate jobs or verifier. The manifest
also declares the candidate source, version file and test payload as data
under test.
Workflow, collection and verification code and policy must be protected even
when it lives alongside that payload.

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
verification, including the separate 3.14 inventory report. The shard plan
in `tools/ci_platform.py` defines job names. `tools/release_ci.py`
`REQUIRED_JOBS` expands to all planned shard jobs, dedicated serial and
inventory jobs, both cell verification and merge jobs, and `ci-pass`. For the
0.30.4 cut it also requires the existing unsharded full-suite jobs.
`retry_is_safe` uses that same plan. Allow one failed-only retry for a
cancelled shard with only dependent jobs blocked and all other jobs healthy.
Retain successful reports from earlier attempts only within the same run,
SHA and shard plan, and rebuild merged JUnit from the effective successful
jobs. An actual test or verification failure, or a missing required job,
is ineligible for this retry.

### Push CI reuse

On a `main` push, `ci_platform plan` emits `reuse=true` only when
`tools.release_ci` finds verified candidate CI evidence for the exact pushed
SHA. The reuse route sets `full_matrix=false` and `windows_suite=skip`.
Run only evidence re-verification as the check lane. `verify_ci_results`
accepts that Windows skip on a main push only when `reuse=true` and the
re-verification succeeds. An ordinary route still needs its usual lanes.
The authorized light PR route separately permits the skip only with a
matching freeze and successful smoke and oracle lanes.

For a version-changing main push with missing or wrong-SHA evidence, run
the post-merge candidate matrix. For an unchanged version with no verified
evidence, retain the R17 full-matrix dispatch from `release_flow run`.
A failed reuse verification makes `main` CI red. `publish.yml` checks the
evidence independently and does not wait for the push re-verification.

### Hosted publication

`publish.yml` is the blocking gate for PyPI publication. It independently
verifies the notes, release tag, checkout and event SHA, receipt, candidate
run and effective attempts. Fetch `main` and use
`git merge-base --is-ancestor <sha> origin/main`. A later advance of
`main` can leave a candidate eligible. A failed fetch or ancestry check
blocks upload.

Run `tools/release_ci.py` from the trusted `main` checkout for candidate
selection before executing code from the release checkout. Admit a
pre-merge candidate run only if its SHA is on `main`, its recorded
integration base is its parent on the first-parent history of `main`,
and every protected input is byte-equal between that base and candidate.
Validate the same-repository workflow and report provenance as well.
A successful `workflow_dispatch` from a branch is insufficient. A
post-merge candidate uses evidence generated on the
integrated SHA by the same-repository `main` push workflow, or the
exact-SHA full-matrix dispatch from `main` for R17 tied to that push.
Record the push's `before` SHA as the integration base and verify it as
the candidate's parent on the first-parent history.
This path uses the workflow as reviewed and merged on `main`, so it can
verify a release that changes protected inputs. Branch runs cannot supply
post-merge evidence.

Preserve G0/G1/G2 source coverage, G7 invariants, G3 live evidence and
artifact-bound G4. G5 must pass before PyPI OIDC upload. Keep G4 in Publish
for the baseline. If its build moves into Candidate, bind G4 to the digest
of each tested wheel and sdist and upload those same files.

If the hosted workflow fails after the flip, correct the cause and rerun
the original `published` event workflow in Actions with the same tag and
SHA. `workflow_dispatch` stays a dry run. Retain the G4-bound files by tag
and SHA before attempting upload and reuse them on subsequent runs. The
`pypi-<tag>` group serializes runs. Inside that group, before upload,
check the exact version on PyPI. A run that finds
all expected files with matching digests exits successfully without
uploading. With a matching partial upload, upload only the missing files.
A conflicting digest blocks upload.

### Classification receipt

The single JSON receipt binds the release SHA, tier and classification digest,
and references the preparation and candidate evidence. The input to the
classification digest is exactly a JSON object with `base` (the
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

`publish.yml` confirms the classification base is the prior published
release SHA and recomputes the diff digest from Git. Require an exact match.
It recomputes the classification digest with the recorded labels, and
independently recomputes the floor tier from the Git diff without using
PR labels. The floor must be less than or equal to the receipt tier.
Missing assets, invalid bindings or stale evidence block upload.

The CLI review captures the public help tree, `guide`, explain topics, and
documented runtime and display variants against a fixed, sanitized fixture.
Compare against the last published tag under the same settings. Fail on missing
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
was about 52 minutes. The individual durations overlap.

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
| Shared classifier | `R-release-tier` — Preparation derives track, tier and required checks from the cumulative diff and risk labels, and records main CI health. | Cover both rename paths, deletions, README metadata, mixed batches, unknown paths, pinned tests and an attempted lower label. Red or unknown main CI leaves the tier's local checks and the release's full candidate matrix in place. | 0.30.4 | `planned` |
| `release_flow prepare` and CLI capture | `R-release-prepare` — Integration requires current local checks, applicable CLI approval, PR CI and two qualifying independent reviews for the release head. | Reject a missing variant, traceback, stale approval, same-family reviews, a below-bar mean or an unresolved defect. | 0.30.4 | `planned` |
| Profile promotion check in `prepare` | `R-profile-promotion` — Tier 1 data promotion verifies the approved effective delta in a clean packaged configuration and requires the normal review and exact-SHA gates. | Reject a personal overlay masking a bad default, a mixed code/data diff claiming the Tier 1 data criterion, a missing Windows cell and a stale receipt. | 0.30.4 | `planned` |
| Release PR routing | `R-ci-release-pr-light` — Amends `R-ci-prose-doc-tests` and `R-ci-checked-docs`. Only a version-changing PR with `github.base_ref == "main"` and an active exact-head freeze record takes the smoke and oracle route. Plan and `ci-pass` verify the PR head SHA. | Reject a synthetic checkout, a missing or stale freeze and either required lane failing. Exercise a registered version bump and the ordinary routes for an unrecorded version bump, prose, checked docs and code. | 0.30.4 | `planned` |
| Candidate CI and `release_flow run` | `R-release-candidate` — CI installs with uv. Source and live checks run on the frozen head or on the merged SHA for fallback. Each cell requires disjoint shard and serial reports whose union equals the independent full per-cell `--collect-only` set, including parametrized IDs. Retain Python 3.14 inventory execution and `verify-junit`. | Drop a parametrized case during assignment and reject the reports. Also reject duplicate or unexpected IDs, missing shards, serial evidence or required jobs, stale attempts and both skip and xfail (JUnit `skipped`) in the inventory. Pin the shard job mapping, artifact merge and safe retry. Hold G3 until its prerequisites pass. | 0.30.4 | `planned` |
| Pre-merge workflow trust | `R-release-trusted-workflow` — `release_flow run` and hosted `tools/release_ci.py` use `ci/release-protected-paths.json` to check byte equality with the recorded integration base. Hosted reuse also requires that base to be the candidate's parent on `main`. Unproved equality requires post-merge evidence. | Fail on an undeclared control-input read, shallow history, a missing base, a protected rename, mismatched bytes, wrong parent or off-main candidate. Accept changed protected files only with valid post-merge provenance. | 0.30.4 | `planned` |
| Exact-SHA integration | `R-release-fast-forward` — Advance the recorded integration base by a plain fast-forward after exact-head PR `ci-pass` and candidate evidence. Cancel obsolete runs, invalidate old evidence and log post-merge fallback after two base moves. | One-time step 0 proves the protected ref update. Simulate two base moves, assert cancellation and fallback, and reject stale PR checks and stale candidate evidence for the new SHA. | 0.30.4 | `planned` |
| Candidate reuse on main push | `R-ci-candidate-reuse` — `ci_platform plan` emits `reuse=true` for verified exact-SHA evidence. The main push only re-verifies that evidence, for main health. A version-changing push without such evidence runs the post-merge candidate matrix. | Assert zero matrix dispatches on reuse, red main CI after failed re-verification and a post-merge matrix on a version-changing push with wrong-SHA or absent evidence. Verify hosted publication independently. | 0.30.4 | `planned` |
| Unchanged-version candidate dispatch | Replacement text for [R17](requirements.md) (line 47) — When a `main` push leaves the version unchanged and has no verified candidate evidence for its SHA, `release_flow` dispatches the full matrix on that SHA. | Keep `test_dispatches_full_matrix_for_non_candidate_push` and pin the no-evidence condition. Exact-SHA evidence takes the reuse route. | 0.30.4 | `planned` |
| Publish ancestry check | `R-release-on-main` — Both the lead flow before draft flip and the hosted gate before upload fetch `main` and require `git merge-base --is-ancestor <sha> origin/main` to pass. | Accept a candidate still in main history after main advances. Reject a branch-only SHA or a failed fetch, leaving the draft intact when the local check fails. | 0.30.4 | `planned` |
| `release_flow publish` and closeout | `R-release-close` — Verify one JSON receipt before flipping the draft. `publish.yml` independently verifies receipt bindings, canonical Git diff, floor tier, candidate provenance and artifact evidence before upload. After the flip, recover by rerunning the original release workflow. Completion records PyPI install, assets, shipped-tag checks and issue disposition. | Simulate a crash between receipt upload and flip, a duplicate or mismatched receipt and a lost flip response. Reject a diff digest mismatch or a receipt below the Git floor. Replay two release events for one SHA and require the second run to succeed without uploading again when PyPI files match. Resume failed closeout without republishing. | 0.30.4 | `planned` |
| Release timing records | `R-release-timing` — The flow records stage and attempt timestamps, outcomes and retry provenance for timing reports. | Verify queue and execution intervals and ensure overlapping checks contribute only elapsed wall time to totals. | 0.30.4 | `planned` |

## 7. Measurement

Record UTC timestamps per stage and parallel check for ready, queued, started
and finished. Record tier, track, SHA, attempt, outcome and evidence reference.
For each CI cell retain successful JUnit and setup, call and teardown timings.
Measure shard setup, queue pressure, imbalance, evidence aggregation and serial
work in the step 0 spike and in subsequent candidate runs. Keep review wait,
runner queue, active execution, quota delays and rework visible. Record failed
and retried attempts.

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
