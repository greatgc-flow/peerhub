# 0.30.4 release path TDD plan

> Historical plan. See the [current release workflow](../../release-workflow.md) for release operations.

> Superseded for the cut line, lanes and release order by [the 0.30.5 plan](../../design/release-path-0.30.5.md), which also amends the lane contracts below.

Implement the approved [release workflow](../../release-workflow.md) at
`888f5efb` in separate worktrees. Write the listed tests first and confirm
red. Stub collaborators only in tests. Production fails closed on missing proof.

Tests live in `tests/communication/package/`. Each Done selector appends
to `python -m pytest -q -p no:cacheprovider tests/communication/package`.

## Parallel lanes

### A. Classification and receipt

Own `tools/release_classify.py`, `tools/release_receipt.py`, new
`test_release_policy.py` and `docs/requirements.md`. Implement
`R-release-tier`, `R-profile-promotion` and the receipt part of
`R-release-close`. Update the registry after assembly. Preserve owner pins.

- `test_classification_base_precedes_cut` covers drafts, current tag and later releases.
- `test_tier_floor_uses_cumulative_diff_and_labels` covers both rename sides,
  deletions, metadata, pins, unknown or mixed scope, classifier changes and
  raised labels. Red or unknown main health preserves tier-local checks.
- `test_promotion_uses_clean_approved_bindings` rejects masked drift, stale
  approval and mixed code/data.
- `test_receipt_canonical_bindings` pins bytes and rejects altered head,
  parent, labels or evidence.

Done `-k release_policy`.

### B. CI routes and shards

Own `.github/workflows/ci.yml`, `tools/ci_platform.py`,
`ci/release-shard-plan.json`, `test_ci_workflow.py`, `test_rel_matrix.py`
and new `test_release_shards.py`. Implement `R-ci-release-pr-light`
(amends `R-ci-prose-doc-tests` and `R-ci-checked-docs`), the push route
in `R-ci-candidate-reuse` and the CI part of `R-release-candidate`.

- `test_light_pr_checks_freeze_and_exact_head` pins base, head and smoke/oracle.
  Ordinary PR checkout and routing stay in force.
- `test_push_reuse_checks_sha_and_outcome` pins permission, wrong-SHA fallback
  and red health on failure.
- `test_shard_union_detects_dropped_and_duplicate_ids` compares independently
  collected parametrized IDs with the shard and serial reports.
- `test_candidate_keeps_inventory_and_legacy_cut` pins uv, pyright, marker check,
  skip/xfail, merged artifacts and 0.30.4 legacy jobs on both cells.

Done `-k "ci_workflow or rel_matrix or release_shards"`.

### C. Candidate trust and hosted publication

Own `tools/release_ci.py`, `tools/release_evidence.py`,
`ci/release-protected-paths.json`, `.github/workflows/publish.yml`,
`test_release_ci.py`, `test_cut_candidate_evidence.py`,
`test_rel_ci_dag.py` and new `test_release_publish.py`. Implement
`R-release-trusted-workflow`, hosted `R-release-on-main` and
`R-release-close`, candidate selection for `R-ci-candidate-reuse` and
required jobs for `R-release-candidate`.

- `test_hosted_rejects_wrong_ancestry_or_controls` covers side parents, wrong
  base, shallow history, missing blobs, renames and changed bytes. Accept
  verified squash pushes and exact-SHA R17 dispatches.
- `test_protected_paths_cover_control_reads` audits hermetic `open` events
  and parses workflow `run:` paths.
- `test_hosted_revision_skew` pins classifier, plan and verifier sources
  plus the Tier 3 bootstrap.
- `test_selection_requires_effective_jobs` rejects stale attempts,
  missing shards and reuse runs.
- `test_publish_preserves_gates_and_deduplicates_upload` pins receipt
  rejection, OIDC, dry runs, matching/partial/conflicting PyPI files and
  original-event replay.

Done `-k "release_ci or cut_candidate_evidence or rel_ci_dag or release_publish"`.

### D. Lead release flow

Own `tools/release_flow.py`, new `tools/release_cli_capture.py` and
`test_release_flow.py`. Implement `R-release-prepare`,
`R-release-fast-forward`, `R-release-timing`, R17 and the local parts
of `R-release-candidate`, `R-ci-candidate-reuse`,
`R-release-on-main` and `R-release-close`.

- `test_prepare_binds_cli_reviews_and_g3` rejects stale captures, missing
  variants, bad reviews and premature G3.
- `test_freeze_replaces_pr_and_bounds_retries` pins new refs, cancellation
  of both CI runs, stale evidence, two-move fallback and re-prepare after UI merge.
- `test_select_ci_stops_at_reuse_without_dispatching` adopts the source
  candidate or holds. Keep `test_dispatches_full_matrix_for_non_candidate_push`
  and add `test_r17_holds_when_dispatch_races_main`.
- `test_publish_resumes_receipt_then_flips_once` covers a lost reply,
  duplicate assets, ancestry, failed push and no wait for active CI.
- `test_timing_keeps_retries_and_wall_time` pins timestamps and overlap.

Done `-k release_flow`.

## Interfaces and integration

- **A → C/D.** `classification_base(history, *, tag: str) -> str` selects
  from `(tag, published_at)` entries. `read_diff(root: Path, base: str,
  head: str) -> tuple[DiffEntry, ...]` supplies raw paths, old/new modes,
  OIDs and content.
  `floor_tier(diff: Sequence[DiffEntry], labels: Sequence[str]) -> int`.
  `classify(diff, labels, *, main_health: str) -> Classification` returns
  track, tier, reasons, pins and required checks.
  `encode_receipt(receipt: ReleaseReceipt) -> bytes`.
  `decode_receipt(raw: bytes) -> ReleaseReceipt`.
- **B ↔ D/C.** `PEERHUB_RELEASE_FREEZE` is JSON
  `{head, integration_base, version, written_at}` (UTC). `ci_platform plan`
  takes event head/base and freeze, emits `release_pr_light`, `reuse`,
  `candidate`, `full_matrix`, `windows_suite`. `candidate-reuse` references
  the original candidate. Protected shard plan JSON
  `{cells: [{os, python, shards: [job], serial: [job], merge: job}],
  inventory: job, aggregate: job, legacy: {version, jobs: [job]}}`.
  Reports bind `node_id` (full pytest ID), SHA, run, attempt and cell.
  Keep merged `junit-g2-rc-matrix-windows-latest-py{3.14,3.15}` artifacts.
- **C → B/D.** `CandidateRef = {head, run_id, attempt, path, reports}`
  uses `pre_merge` or `post_merge` and report names to SHA-256. Stub
  `find_reusable_candidate(repo: str, head: str, *, root: Path) -> CandidateRef | None`,
  `protected_equal(root: Path, base: str, head: str) -> bool` (false if unknown),
  `verify_frozen_candidate(root: Path, ref: CandidateRef, *, integration_base: str) -> None`,
  and `require_on_main(root: Path, head: str) -> None`. The manifest lists
  `protected` and `payload` path globs. `required_jobs(plan: ShardPlan,
  *, version: str) -> set[str]` drives D's `retry_is_safe(jobs, *, required: set[str]) -> bool`.
- **Receipt v1.** `release-receipt.json` has `schema_version: 1`, `version`,
  `head`, `integration_base`, `tier`, `classification`,
  `classification_digest`, `preparation`, `candidate` (`CandidateRef`),
  `g3` (existing asset names to SHA-256). Hash compact sorted-key UTF-8 JSON
  `{base, head, diff_digest, labels}` with full SHAs and unique labels
  sorted by UTF-8 bytes.
  The diff hash uses path-sorted NUL-delimited path/mode/OID fields.
  `preparation = {name, sha256}` points to lead-written Actions variable
  `PEERHUB_RELEASE_PREPARED_<HEAD>` holding the frozen classification and
  check hashes. Keep it through recovery for hosted label verification.

Assemble A, then B/C, then D. Owners update cross-workflow assertions and
run their Done commands on the assembled tree. The lead runs
`python -m pytest -q -n 2 tests/communication/package` and `pyright`
on Windows with working pytest temp dirs. G3 requires lead quota opt-in.

## Step 0 · Lead only

Run both probes before landing fast-forward. Use disposable `$Repo` with
equivalent Actions settings, production
`main-ci-pass`, ordinary lead permissions and no PyPI publisher. Verify
`origin` points there. Seed `main` with the probe wiring and create a
one-commit version bump (`$Head`, `$Branch`). Set `$FreezeJson` per the schema.

```powershell
gh variable set PEERHUB_RELEASE_FREEZE --repo $Repo --body $FreezeJson
git push origin "${Head}:refs/heads/$Branch"
# Expect denial before the PR check exists.
git push origin "${Head}:main"
gh pr create --repo $Repo --base main --head $Branch --title "Step 0 fast-forward" --body "Dry run"
gh pr checks $PR --repo $Repo --watch
gh api "repos/$Repo/commits/$Head/check-runs"
git push origin "${Head}:main"
git ls-remote origin refs/heads/main
```

Stop if the unchecked push succeeds. Set `$PR` from create. Save PR run,
check app/SHA and ref before/after.
Pass when PR `ci-pass` alone satisfies the rule on `$Head` and the plain
push lands it without bypass. Otherwise keep fast-forward disabled.

Use `$SpikeRef` with six shards per Windows cell and the legacy job off
(scratch version after 0.30.4). Measure legacy jobs separately at the cut.

```powershell
gh workflow run ci.yml --repo $Repo --ref $SpikeRef -f full_matrix=true
gh run watch $Run --repo $Repo --exit-status
gh run view $Run --repo $Repo --json createdAt,updatedAt,jobs,headSha,conclusion
```

Set `$Run` to the dispatched run ID. Record dispatch-to-green wall time, queues,
setup, slowest shard, serial, 3.14 inventory and merge. Pass on valid
exact-SHA artifacts within 6–8 minutes. If six shards miss the budget,
re-baseline with the owner before enabling fast-forward.

## Cut line

0.30.4 squash-merges and uses exact merged-SHA evidence. Require legacy CI
alongside shards when sharding ships. The short cut ships C's first-parent
and provenance hardening on unsharded CI with manual draft publication.
Keep tag/checkout/event/candidate bindings, both Windows cells, G0–G5/G7,
artifact digests and G5 before OIDC. Retain the current path if C is unfinished.

Defer pre-merge dispatch, light PR, reuse and auto-flip together to 0.30.5
if a dependency or Step 0 proof is missing. Sharding can wait with the full
suite active. Enable receipt-required publishing with producer and verifier
together. Missing/invalid receipts block upload on that route. Keep G4 in
Publish. Timing and profile automation can follow with existing checks active.
