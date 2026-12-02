# Release workflow

**Current procedure.** Follow [Releasing in CONTRIBUTING](../CONTRIBUTING.md#releasing)
for release commands and gates. The release PR needs the full local suite and
pyright. Candidate CI runs on the merged SHA, the lead walks through the CLI by
eye, and draft publication is manual. Follow the [profile checklist and refresh
recipe](model-profiles/README.md#refresh-from-installed-clis) for profile changes.

**Target procedure.** Use the workflow below as its checks land. The owner
scheduled profile path tooling and Windows support changes for 0.30.3, then
release tiers and `release_flow prepare → run → publish` for 0.30.4. The target
support and test matrix is Windows with Python 3.14 and 3.15 only (draft PR #542,
restoration tracked in #541). The lead owns Git writes and the release. Peers
implement in their worktrees or review a fixed diff.

## 1. Tracks

Apply these rules in order. Classify a PR from its base to its head. For a cut,
classify the cumulative diff from the last version published on PyPI to the
proposed release head, even when the latest PR only bumps the version. Inspect
both paths of renames and the old side of deletions. Carry forward applicable
risk labels and touched requirement pins from the included changes.

| Track | What changes | Destination |
|---|---|---|
| Repository-only | Only allowlisted unshipped changes. Examples include prose outside package metadata, tests, and maintainer tooling or CI with no intended change to installed behavior or distributions. | Tier 0. Integrate without a PyPI upload. |
| Profile/CLI data | Local overlay changes, or an isolated change to packaged CLI profiles, documented bindings, or related policy data. Allow reproducibly generated views, expected-data fixtures, and release bookkeeping alongside them. | Apply an overlay locally. A packaged change takes P, 2, or 3 under the tier rules. |
| Code | Any other shipped change, change to distribution contents or metadata, or path whose impact the classifier cannot resolve. This track also covers mixed code and profile diffs. | Tier 1, 2, or 3. Release when the shipped change is ready. |

An overlay refresh of existing bindings uses the apply-now steps in section 5.
It enters as profile track P and skips the repository release stages. New
profiles, retirements and policy changes use the broader profile tiers when
promoted. A version bump, release notes and state updates take the track of
the underlying change.

## 2. Tiers

Evaluate Tier 0 first, then the full-review triggers, then P and 1. Tier 2
requires a positive subsystem match. Unclassified changes take Tier 3. Use
reviewed path, field, and subsystem maps. Check the changed content where a path
can contain both data and logic. For example, compare the parsed README metadata
input, TOML keys and resolved aliases, and syntax around an edited display literal.

| Tier | Entry criteria | Who can raise the checks |
|---|---|---|
| 0 · Repository only | Repository-only track. Use the guarded stages if a full-review trigger or risk label applies, including changes to CI, evidence policy, shared test infrastructure or a requirement-pinned test. | Classifier sets the floor. Lead confirms release impact. Reviewers can flag a broader impact or a guarded change. |
| 3 · Full review | Any non-0 diff touching shared Core, storage/schema, process or platform boundaries, auth or quota policy, dependencies or build, resolver or launch logic, probe trust, CI or release gates, shared test infrastructure, requirement rows or pinned tests, multiple subsystems, or an unknown scope. `risk:full` or `guide-impact` also applies this floor to a shipped change. | Classifier, lead or either reviewer. The owner must approve superseding a frozen decision. |
| P · Profile data | Existing CLI bindings only. The parsed diff is confined to allowlisted profile fields, existing alias targets and overrides, observed versions, pool mappings, cards, dated evidence, and generated views. The owner approves the effective delta, including aliases affected indirectly. Tests may change approved expected data, subject to the requirement-pin rule. | Classifier checks the delta. Lead or either reviewer flags scope drift. The owner decides profile policy. |
| 1 · Small fix | Code track. One allowlisted presentation module or wording-only packaged guidance card plus its focused tests and release bookkeeping. Only display literals or approved wording fields change. Parser contracts, output schemas, safety guidance and behavioral changes are outside this tier. | Classifier checks scope. Lead or either reviewer raises it if a contract or behavior changes. |
| 2 · Bounded behavior | One mapped CLI or extension subsystem and its tests, or a data-only profile addition, retirement or seat-policy change. All changed paths and fields are accounted for and no Tier 3 trigger applies. | Classifier sets the floor. Lead records the design decision. Either reviewer can raise the tier. |

The lead records the base, head, labels, track, tier, classification reasons,
changed requirement pins, main CI health and the checks due. A red or unknown
main CI history since the last published tag requires the full local suite and
the full local timing budget, even when the diff qualifies for a narrower tier.
At release intake, list ready fixes on stalled draft PRs and record an explicit
ship, split or defer decision for each.

## 3. Stages and timing

1. **Classify.** Record the classification and acceptance checks. Recompute it
   on the final cumulative diff.
2. **Analyze.** Gather facts, reproduce bounded or risky failures, and identify
   affected contracts and requirement pins. Use [Seats by stage](collaboration.md#seats-by-stage-owner-2026-12-02).
3. **Design.** Record the chosen mechanism. For Tier 2, reuse an accepted
   design that covers the change. For full review, compare alternatives with
   another model family before implementation.
4. **Implement.** Keep the change and its tests in scope. Prepare version, notes,
   STATUS and NOW in the release PR. Freeze the head before collecting evidence.
5. **Verify.** Start local tests and pyright, CLI review, independent peer
   reviews and required PR `ci-pass` together, as applicable. Use focused local
   tests for P/1/2 and the full local suite for full review or unhealthy main CI.
   Routine Tier 0 runs affected local checks, an independent review and light
   PR CI. Prose-only PRs run the Windows documentation tests discovered by
   `python -m tools.ci_platform doc-tests`. Changes to the requirements registry,
   model profile docs or generated lessons use the full Windows suite.
   Guarded Tier 0 uses the full-review checks and CI for the affected
   boundary. Run CLI review when a repository-only change affects CLI capture
   or output evidence.
6. **Integrate.** Once verification passes, the lead queues the fast-forward
   against the recorded base and frozen head. Tier 0 can integrate here. A
   release waits for candidate evidence before advancing `main`.
7. **Candidate.** Start the full candidate matrix and local G3 in parallel on
   the frozen PR head alongside verification. Start G3 from a clean checkout
   after preflight and explicit quota opt-in. `--ci-first` can defer G3 to save
   quota. Require both Windows cells and all mandatory source and live checks.
   Record the trusted workflow, run and attempt, tested SHA and report digests.
   Once verification and candidate evidence pass, fast-forward `main` to the
   tested SHA with a check that the base is still current. The main update and
   publishing reuse the PR-head candidate run. A changed head or base requires
   reclassification and fresh evidence for the new candidate. Retry failures
   against the same SHA only while the retained evidence is current.
8. **Publish.** Automatically publish when the lead-authorized candidate has
   met the bar and its exact SHA is on `main`. Keep the Trusted Publisher
   preflight. Verify notes, tag, active attempt and receipts again in the
   publish workflow. Preserve G0/G1/G2 source coverage, G7 invariants, G3 live
   evidence, and artifact-bound G4.
   G5 must pass before PyPI OIDC upload. A missing, expired or mismatched
   receipt holds publication.
9. **Close.** Check the clean exact-version PyPI install and version. Verify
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
routine / guarded budgets. For release tiers count the longer of Verify and
Candidate, then add Integrate and Publish. Integrate time is the lead's work
and the ref update, excluding the candidate wait. Publish ends at PyPI upload
and Close includes install and artifact checks.

| Stage | 0 · Repository only | P · Promote | 1 · Small fix | 2 · Bounded | 3 · Full |
|---|---|---|---|---|---|
| Classify | 0–1 | 0–1 | 0–1 | 0–1 | 0–1 |
| Analyze | — / 5–12 | — | — | 3–6 | 5–12 |
| Design | — / 6–15 | — | — | 0–6 (skip with accepted design) | 6–15 |
| Implement | 6–13 / 20–45 | 1–3 | 6–13 | 13–27 | 20–45 |
| Verify (parallel checks) | 6–7 / 11–35 | 6–7 | 6–7 | 6–10 | 11–15 |
| Integrate | 1–2 | 1–2 | 1–2 | 1–2 | 1–2 |
| Candidate (overlaps Verify) | — | 6–8 | 6–8 | 6–8 | 6–8 |
| Publish | — | 3 | 3 | 3 | 3 |
| Close | 1–2 | 5–10 | 5–10 | 5–10 | 5–10 |
| **From classify to PyPI** | — | **11–17** | **16–27** | **26–55** | **46–93** |
| **From classify to close** | **14–25 / 44–112** | **16–27** | **21–37** | **31–65** | **51–103** |

Verification budgets below are target minutes per check. Run applicable checks
concurrently and budget for the slowest. Tier 0 also checks docs links and
generated docs when touched. The Tier 3 PR budget assumes the full matrix
runs once in Candidate.

- **0, routine.** Focused checks take 1–3, independent review 3–5, and light
  PR CI 6–7.
- **P / 1.** Local tests and pyright take 2–4 / 2–3, CLI review 2–4, the review
  pair about 5, and light PR CI 6–7.
- **2.** Local tests and pyright take 3–6, CLI review 2–6, reviews 5–10, and
  light PR CI 6–7.
- **3.** Full local tests and pyright take 11–12, CLI review up to 11, reviews
  5–15, and light PR CI 6–7.

The owner target is **10–13 minutes from a frozen routine release head to
PyPI**. The working allocation is 6–8 for overlapping Verify/Candidate, 1–2
for Integrate and 3 for Publish. The 6–8 matrix budget is derived from that
target and must be validated on the new Windows matrix. The advisory replies
measured 80 seconds for G3 and 3 and 5 minutes for the two concurrent reviews.
They also measured 33.7 minutes for an ordinary `windows-platform` PR job. That
job measures a different CI route. The matrix and publish budgets remain targets.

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

### Apply now through the overlay

The target is **4–10 minutes** after a manual CLI upgrade for one to a few
bindings. Larger refreshes need their own measurements. The refresh advisory
supplies these target minutes per step.

1. **Discover (1–2).** Resolve the intended executable, installed version and
   catalog. Resolve affected profiles and alias dependants in each target
   workspace. Workspace fields take precedence over global fields and explicit
   ask flags win over the resolved profile.
2. **Plan (1–2).** Show the effective before/after model, effort, pools, fallback,
   card and winning layer. Binding changes can drop inherited cards. Record
   owner approval of the effective delta, target scope and probe spend.
3. **Verify (1–4).** Stage the overlay and use fresh probes for each distinct
   changed binding, including affected bindings on a changed executable. Run
   scoped online `profile check`. Inspect `PARTIAL` and `UNKNOWN` findings even
   when the command exits successfully. Evaluate each binding against the
   receipt rules below.
4. **Apply (1–2).** Apply the approved fields atomically against the checked
   overlay revision. Preserve unrelated fields, including dispatch exclusions.
   Re-read from the intended workspace and exercise the effective binding in
   a fresh ask. The change applies in that scope to new turns. If the readback
   or ask contradicts the receipt, roll back the applied fields.

### Promote to packaged defaults

Batch owner-approved deltas. Copy the approved fields to packaged defaults and
regenerate the current views and card status from the approved matrix and
structured receipts. Preserve dated evidence. Resolve the packaged values in
a clean configuration without personal overlays. Check alias resolution and
launch arguments against the independently approved effective matrix. A
regenerated snapshot of the edited TOML cannot serve as the approval test.

Apply the [tier rules](#2-tiers) to the cumulative diff and run the normal
release gates. Preserve frozen owner rows and obtain an explicit owner
decision superseding an incompatible dated decision before promotion.

### Drift, rollback and evidence

- Show the current installed version, locally verified revision and packaged
  revision together. Today `profile check` resolves effective bindings and
  compares installed versions to packaged `observed_versions`. Under the
  target flow, a verified overlay can coexist with packaged `version_drift`.
  Monitor can display drift from current executable-keyed cache evidence.
  Missing or stale version evidence stays unknown. Only a fresh probe renews
  local verification after an executable or effective-binding change.
- Roll back only the tool-owned fields that still match the apply receipt.
  Check the current revision before writing, hold for conflicting edits and
  preserve unrelated changes. After upgrading PeerHub,
  offer to prune only fields that still match the apply receipt and now match
  the packaged values.
- Record the approved delta, executable identity and version, probe version,
  time, requested and observed binding, outcome and sanitized provider cause
  with an attempt digest. Verify trusted producer provenance at promotion.
  An exact PONG plus matching observable selection proves delivery and
  observed selection. Record effort observation only where the provider exposes
  it. A recommended effort needs benchmark evidence or an explicit `Unmeasured`
  rationale. A quota refusal can show selection and still leave PONG pending.
  Keep the last verified working default active while a replacement is pending,
  and keep the documented fallback for an explicitly quota-pending seat.

## 6. Enforcement and tooling roadmap

Every row is a proposed [requirements registry](requirements.md) entry and
behavioral pin. Update the current instructions and verifiers when their
replacements land. Preserve frozen owner rows and the exact-SHA evidence policy.

| Tool | Proposed requirement row | Pinning test | Release | Status |
|---|---|---|---|---|
| Structured `model_ping` (#554) | `R-profile-probe-result` — Each probe records requested and observed binding, executable identity and version, probe version, time, outcome and sanitized provider cause. | Selection plus quota refusal stays pending. Wrong model, timeout and a reply containing “no PONG” fail. Effort is recorded only when observed. | 0.30.3 | `planned` |
| Profile refresh tool | `R-profile-overlay-apply` — Plan, verify, apply, drift display and rollback use the approved effective diff and checked overlay revision. | Cover workspace shadow, alias changes, `PARTIAL` with exit 0, version drift after a verified apply, a concurrent edit and a conflicting rollback. | 0.30.3 | `planned` |
| Profile renderer with `--check` | `R-profile-derived-views` — Packaged resolution matches the approved effective matrix and generated views reproduce the cited evidence. | Reject a different catalog-valid model, a hand-edited generated row, replayed evidence and a moved alias target. | 0.30.3 | `planned` |
| CI and package support (#542) | `R-release-platform` — Supported interpreters, candidate source cells and built-distribution cells agree on Windows with Python 3.14 and 3.15. | Compare package support declarations, CI cell sets, required jobs and evidence verifier expectations. Reject either missing cell. | 0.30.3 | `planned` |
| Shared classifier | `R-release-tier` — Preparation derives track, tier and required checks from the cumulative diff, risk labels and main CI health. | Cover both rename paths, deletions, README metadata, mixed batches, unknown paths, pinned tests, red main and an attempted lower label. | 0.30.4 | `planned` |
| `release_flow prepare` and CLI capture | `R-release-prepare` — Integration requires current local checks, applicable CLI approval, PR CI and two qualifying independent reviews for the release head. | Reject a missing variant, traceback, stale approval, same-family reviews, a below-bar mean or an unresolved defect. | 0.30.4 | `planned` |
| P promotion check in `prepare` | `R-profile-promotion` — P verifies the approved data delta in a clean packaged configuration and requires the normal review and exact-SHA gates. | Reject a personal overlay masking a bad default, a mixed code/data diff claiming P, a missing Windows cell and a stale receipt. | 0.30.4 | `planned` |
| Candidate CI and `release_flow run` | `R-release-candidate` — CI installs with uv. A verified candidate needs complete source and live evidence from the trusted run on the frozen PR head. Integration fast-forwards the recorded base to that SHA and reuses the candidate evidence. | Reject a synthetic merge checkout, missing cases or cells, stale attempts, or a moved base. If sharding is used, require each expected test once and include the required serial checks. | 0.30.4 | `planned` |
| `release_flow publish` and closeout | `R-release-close` — Automatic publication independently verifies preparation, candidate, and package evidence on the integrated SHA. Completion records PyPI install, assets, shipped-tag checks and issue disposition. | Block direct publication with missing receipts. Failed post-checks leave closeout open. Resuming closeout never republishes. | 0.30.4 | `planned` |
| Release timing receipts | `R-release-timing` — The flow records stage and attempt timestamps, outcomes and retry provenance for timing reports. | Verify queue and execution intervals and ensure overlapping checks contribute only elapsed wall time to totals. | 0.30.4 | `planned` |

## 7. Measurement

Record UTC timestamps per stage and parallel check for ready, queued, started
and finished. Record tier, track, SHA, attempt, outcome and evidence reference.
For each CI cell retain successful JUnit and setup, call and teardown timings.
If sharding is needed, measure queue pressure, shard imbalance and serial work
before choosing the split. Keep review wait, runner queue, active execution,
quota delays and rework visible. Record failed and retried attempts.

Report sample counts and p50/p95 by tier for frozen head to PyPI and intake to
close. For Tier 0 report intake to close only. Report the apply-now path from
CLI upgrade to verified overlay, by family and binding count. Use wall-clock
elapsed time across parallel work. The target ranges describe a successful
pass. Queueing, quota waits and rework can extend them.

Timing and scope sources are the owner decisions of 2026-12-02/03 (ledger rows
37–46), the release-speed and tier advisories, and the later profile refresh
advisory. The tier advisory supplies stage and verification budgets.
The profile advisory supplies apply-now and promotion preparation budgets.
Where the owner changed the critical path, the table recomputes totals using
the new overlap. The [release lessons](../CONTRIBUTING.md#release-lessons) and
[0.30.2 changelog](../CHANGELOG.md#0302---2026-12-02) record the current review
bar and release procedure.
