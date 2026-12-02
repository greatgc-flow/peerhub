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

The lead records the base, head, labels, track, tier, classification reasons,
changed requirement pins, main CI health and the checks due. Record red or
unknown main CI history since the last published tag. The release candidate
matrix supplies full deterministic coverage on the exact release SHA. Local
test scope follows the tier.
At release intake, list ready fixes on stalled draft PRs and record an explicit
ship, split or defer decision for each.

## 3. Stages and timing

0. **Validate the release path before landing the implementation.** Run a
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
   squashes the branch locally onto current `main`, records that base and
   freezes the resulting PR head before collecting evidence.
5. **Verify + Candidate.** Start local tests and pyright, CLI review, independent
   reviews and PR CI together, as applicable. Use focused local tests for Tiers
   1 and 2 and the full local suite for full review.
   - **PR routing.** A version-changing release PR to `main` runs only installed
     package smoke and pytest oracle compatibility as its test lanes. Its
     `ci-pass` must report on the frozen PR head SHA. The candidate run supplies
     full Windows coverage. For other PRs, prose-only changes run the Windows
     documentation tests discovered by `python -m tools.ci_platform doc-tests`.
     Non-prose changes, including the requirements registry, model profile
     docs and generated lessons, retain the full Windows PR suite. Routine
     Tier 0 runs affected local checks, an independent review and its PR CI.
     Guarded Tier 0 uses full-review checks for the affected boundary. Run
     CLI review when a repository-only change affects CLI capture or evidence.
   - **Trusted candidate.** In parallel with verification, `release_flow run`
     requires byte equality between the frozen head and the recorded base for
     every file below before dispatching branch candidate CI.

     - `.github/workflows/ci.yml`
     - `tools/ci_platform.py`
     - `tools/release_ci.py`
     - `tools/release_evidence.py`
     - `docs/m1_impl/release-policy.json`,
       `docs/m1_spec/08_LIFECYCLE/gate-evidence-policy.json` and
       `docs/m1_spec/08_LIFECYCLE/release-gates.json`

     A difference or unverifiable comparison selects the post-merge candidate
     path from 0.30.3. After PR verification, merge through the ordinary PR
     path, then run candidate CI and collect candidate evidence on the merged
     SHA. A version-changing push to `main` without verified candidate evidence
     starts candidate CI there. Renew any preparation evidence bound to a
     different SHA before publishing. This fallback has a separate timing path.
   - **Candidate coverage.** Require both Windows cells, with mandatory
     deterministic suite sharding in each. Collect the full deterministic
     suite for each cell and assign tests to the shards or the dedicated
     serial checks. Verify each ID assigned to the shards appears exactly once
     across that cell's shard JUnit files. Reject missing reports or cases,
     duplicates and unexpected cases. The Python 3.14 cell runs the reviewed
     platform-sensitive inventory with `pytest -m platform_sensitive` and runs
     `python -m tools.ci_platform verify-junit` against its JUnit report and
     `ci/platform_sensitive_tests.txt`. Missing inventory coverage or a
     skip/xfail blocks candidate evidence. Verify the inventory and serial
     reports separately from the shard count.
   - **G3 and evidence.** Start G3 in a clean checkout of the candidate after
     local tests and preflight pass, the first independent review pass completes
     with no outstanding functional defect, and the lead opts in to quota spend.
     Candidate CI and the remaining verification can continue during G3. Bind
     source and live evidence to the tested SHA.
     Record the trusted CI workflow, run and attempt and the source and live
     report digests. Require all mandatory source and live checks. Retry
     against the same SHA only while the retained evidence is current.
6. **Integrate.** For the fast-forward path the lead waits for verification and
   candidate evidence, checks that `main` still equals the recorded base, and
   runs `git push origin <sha>:main` as a plain fast-forward. Force pushes are
   prohibited. The successful PR run's `ci-pass` on that same SHA satisfies
   `main-ci-pass`. A moved head or base requires reclassification, a new freeze
   and fresh evidence. CI on the resulting push re-verifies the existing
   candidate evidence for that SHA and skips test execution, including a second
   matrix. Hold on re-verification failure. The post-merge path integrates
   after PR verification and requires candidate evidence on the resulting
   `main` SHA before Publish. Tier 0 integrates after verification and goes
   straight to Close.
7. **Publish.** With the Trusted Publisher preflight and candidate checks
   satisfied, `release_flow publish` uploads and verifies one JSON receipt on
   the recorded draft by release ID, then flips that draft to published itself.
   The receipt binds the SHA, tier and classification digest and records
   references to the preparation and candidate evidence. The hosted workflow
   requires the asset and verifies these bindings against the frozen
   classification and exact candidate evidence. It also verifies notes, the
   tag, checkout and event SHA, and the active attempt. Before upload, the
   publish job fetches `main` and requires the candidate SHA to equal its tip.
   Missing, expired or mismatched evidence holds publication.

   Preserve G0/G1/G2 source coverage, G7 invariants, G3 live evidence and
   artifact-bound G4. G5 must pass before PyPI OIDC upload. Keep G4 in Publish
   for the baseline. If the G4 build moves into the candidate run, bind its
   results to the digest of each tested wheel and sdist. Upload those same files
   to PyPI after verifying their digests.

   On retry, look up the same release ID and SHA. After an uncertain flip,
   reconcile its state before retrying. An already published matching release
   resumes verification or closeout. Coalesce duplicate release events for the
   same SHA and prevent a second upload, including the two-event case observed
   in 0.30.2.
8. **Close.** Check the clean exact-version PyPI install and version. Verify
   the shipped wheel against the tag, including license, long description and
   RECORD hashes, and verify notes and release assets. Upgrade the maintainer
   environment when idle. Reconcile NOW and record issue dispositions. For a
   Tier 0 change, close after the repository checks and issue updates.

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
dependencies. Integrate covers the lead's ref update and push evidence
re-verification. Publish ends at PyPI upload. Close includes install and
artifact checks.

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

Verification budgets below are target minutes per check. Run applicable checks
concurrently where dependencies allow and budget for the slowest path. Tier 0
also checks docs links and generated docs when touched. Each release tier
budgets 6–8 for the sharded candidate matrix and 6–7 for smoke, oracle and
their PR `ci-pass`.

- **0, routine.** Focused checks take 1–3, independent review 3–5, and light
  PR CI 6–7.
- **1.** Local tests take 2–4, pyright 2–3, CLI review 2–4, and the concurrent
  reviews about 3 and 5 minutes. G3 took 80 seconds in the advisory. With the
  first review passing at about 3 minutes, G3 finishes by about 5.3 minutes
  when local tests take 4 minutes and preflight and quota approval are ready.
- **2.** Local tests and pyright take 3–6, CLI review 2–6 and reviews 5–10.
- **3.** Full local tests and pyright take 11–12, CLI review up to 11 and
  reviews 5–15.

The Tier 2 and 3 combined ranges allow about 80 seconds for G3 after the
prerequisites, rounding the range out to whole minutes.

**0.30.3 baseline.** PR `ci-pass` took 46.8 minutes, mostly the
`windows-platform` full suite. Candidate CI took 37.7 minutes (run 46958732766)
and `publish.yml` took 4.6 minutes. Observed wall time from frozen head to PyPI
was about 52 minutes. The individual durations overlap.

**Tier 1 target.** From frozen head to PyPI the revised budget is
**11–15 minutes** = 6–8 for Verify + Candidate, 1–2 for Integrate and 4–5 for
Publish. This matches the #562 estimate. The earlier 10–13 minute target
assumed a 3-minute Publish stage. Step 0 tests whether the new matrix can make
the 6–8 minute allocation. The 4–5 minute Publish budget reflects the observed
4.6 minutes.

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
| Release PR routing | `R-ci-release-pr-light` — Amends `R-ci-prose-doc-tests` with a version-changing release PR route to `main`. Its exact-head `ci-pass` requires smoke and oracle only. Candidate CI supplies the full suite. | Given a version change, assert the Windows suite and full matrix are skipped and either smoke or oracle failure fails `ci-pass`. Assert a non-release prose PR still runs discovered docs tests and a non-release code PR still runs the full Windows suite. | 0.30.4 | `planned` |
| Candidate CI and `release_flow run` | `R-release-candidate` — CI installs with uv. The fast-forward path requires the trusted workflow check and runs complete source and live checks on the frozen PR head. The fallback runs them on the merged SHA. Each Windows cell shards the deterministic suite, and Python 3.14 runs the serial checks and platform-sensitive inventory with `verify-junit`. | Reject a synthetic merge checkout on the fast-forward path, missing cells, unexpected, missing or duplicate shard cases, missing serial evidence, skipped or xfailed inventory cases and stale attempts. Hold G3 until local tests, the first review pass, preflight and quota opt-in are complete. | 0.30.4 | `planned` |
| Pre-merge workflow trust | `R-release-trusted-workflow` — For `R-release-candidate`, `release_flow run` requires byte equality with the recorded base for `ci.yml`, the three CI and evidence helpers and the policy JSON files listed in stage 5. If it cannot establish equality, use post-merge candidate CI on the merged SHA. | Permit branch dispatch for equal bytes. Change or remove each protected input in turn and require the post-merge path. Reject branch evidence in that path and accept valid evidence for its merged SHA. | 0.30.4 | `planned` |
| Exact-SHA integration | `R-release-fast-forward` — After the local squash, advance the recorded base by a plain fast-forward to the verified SHA. The successful PR `ci-pass` on that SHA satisfies `main-ci-pass`. | Step 0 dry run proves the protected ref update with the exact-SHA PR check and ordinary permissions. Reject a moved base, stale head, synthetic PR merge check or missing candidate evidence in the implementation. | 0.30.4 | `planned` |
| Candidate reuse on main push | `R-ci-candidate-reuse` — Supersedes [R17](requirements.md) (line 47). A main push with verified candidate evidence for its SHA only re-verifies that evidence, even if the version changes. A version-changing main push without verified evidence runs candidate CI after the merge. | For pushes with valid exact-SHA evidence, assert evidence re-verification and zero new matrix dispatches whether or not the version changes. With a version change, absent or wrong-SHA evidence takes the post-merge candidate path. Failed re-verification blocks release. | 0.30.4 | `planned` |
| Publish tip check | `R-release-on-main` — For `R-release-close`, the publish job fetches `main` and requires the integrated candidate SHA to be its current tip before PyPI upload. | Accept tip equality. Reject a branch-only SHA, a stale ancestor and a failed fetch, even if the tag, checkout and event SHA agree. | 0.30.4 | `planned` |
| `release_flow publish` and closeout | `R-release-close` — `release_flow publish` flips the recorded draft once. Hosted publication requires one JSON receipt asset and verifies its SHA, tier and classification digest. It verifies candidate and package evidence and requires the SHA to equal current main tip before upload. Completion records PyPI install, assets, shipped-tag checks and issue disposition. | Block upload when the receipt is absent or any of its three bindings disagree, or when G4 digests are missing or mismatched. Replay the two release events for one SHA from the 0.30.2 failure mode and simulate a lost flip response. Require one effective draft flip and at most one upload. Failed post-checks leave closeout open. Resuming closeout never republishes. | 0.30.4 | `planned` |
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
