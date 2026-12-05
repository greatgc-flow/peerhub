# 0.30.5 and 0.30.6 plan: release path, EDGE follow-ups, profile data

This design records the original release-path proposal. Use the [current release workflow](../release-workflow.md) for a cut. The Spike B rehearsal and timing targets below remain open as tracked in [NOW](../../NOW.md).

Status: accepted 2026-12-03 (cx.astra and ag.neon plans merged; cx.astra review 80/100, every defect folded in below).
Supersedes the cut line and lane table of the [0.30.4 TDD plan](../history/design/release-path-0.30.4-tdd.md),
whose [lane contracts](../history/design/release-path-0.30.4-tdd.md#interfaces-and-integration)
are amended in "Design corrections" below. Issues: #551, #561, #562, #563, #564.

## Cut line

| Release | Contents | Path |
|---|---|---|
| 0.30.5 (Tier 3) | Lanes A-D (release path, #562); #561 items 1-5 and 7 and the `test_rel_ci_dag` temp flake; #564 items 1-5 and the tracked-only checklist scan | ordinary PR; post-merge candidate with legacy parity; staged receipt and hosted dry run before the flip |
| 0.30.6 (Tier 1 data) | Lane G: cc expectation 2.1.334 -> 2.1.335, defaults revision, the eight 2026-12-03 PONG records | first production use of the fast path |
| 0.30.5 (shipped) | #563 orphaned-ask deadline. See [current timeout policy](../config-hierarchy.md#ask-timeouts). | [Release notes](../../CHANGELOG.md#0305---2026-12-03) |
| Deferred | #561 item 6 (noncooperating manual editor race): known limit, noted by lane E | - |
| Deferred | #551 stage 2 and the effort grid: after 0.30.6, with quota | - |
| Deferred | Removal of the legacy `full-matrix` job: the first cut after 0.30.5 that touches `ci.yml` | - |

#564 item 6 (two-process cx deadline plus `diag health --stream`, live) runs once during 0.30.5 verification with the
lead's explicit quota opt-in; its result goes on #564.

Fast-path fallback rule (0.30.6 and later): use the ordinary PR and fresh post-merge evidence only when pre-merge
eligibility cannot be established, or after the documented base-move fallback. A failed test, a corrupt artifact, an
invalid receipt, a failed reuse verification or an unresolved review defect holds the cut: diagnose it and renew the
affected evidence before publication. A hold is never a reason to switch paths.

Why data is not in 0.30.5: 0.30.5 changes the protected release controls, so it cannot use the fast path itself. A
data-only 0.30.6 is the cheapest real proof of the fast path and keeps one PR per release. It needs the owner's
approval of the effective delta and the classifier's Tier 1 floor.

## Lanes (disjoint files; the lead alone edits shared files)

Shared files, lead only at assembly: `docs/requirements.md`, `docs/release-workflow.md`, `CONTRIBUTING.md`,
`peerhub/_version.py`, `CHANGELOG.md`, `docs/STATUS.md`, `NOW.md`. Each lane hands back its proposed requirement rows
and CHANGELOG lines in its report. `P` = `tests/communication/package/`. Tests first: write each named test, see it
fail, then implement.

### A. Classifier and receipt (M; cx.effort)

Files: new `tools/release_classify.py`, new `tools/release_receipt.py`, new `P/test_release_policy.py`.

- `test_classification_base_precedes_cut`: input is the eligible published release records with resolved commits;
  drafts, the current tag and later publications are excluded; the predecessor tag and SHA are persisted at intake.
- `test_tier_floor_uses_cumulative_diff_and_labels`: both rename sides, deletions, metadata, pinned tests, unknown and
  mixed paths, a classifier self-edit is Tier 3, `risk:full` and `guide-impact` floors, red or unknown main.
- `test_promotion_uses_clean_approved_bindings`: overlay masking, stale approvals, alias drift; mixed code and data
  never claims Tier 1 data.
- `test_receipt_canonical_bindings`: compact sorted UTF-8 JSON; NUL-delimited path, mode and OID digest; renames as
  delete plus add; an altered head, parent, base, label set or evidence digest is rejected.

Done when: `python -m pytest -q P -k release_policy`; pyright on both tools.

### B. CI routes and eight shards (L; ag.effort)

Files: `.github/workflows/ci.yml`, `tools/ci_platform.py`, new `ci/release-shard-plan.json`, `P/test_ci_workflow.py`,
`P/test_rel_matrix.py`, new `P/test_release_shards.py`.

- `test_light_pr_checks_freeze_and_exact_head`: `plan` receives `EVENT_HEAD` (`pull_request.head.sha || github.sha`),
  the base SHA and `PEERHUB_RELEASE_FREEZE`. Eligibility is decided with the integration base's manifest and trusted
  code before any downstream job switches to the PR head; a match of head, base and version alone grants nothing. On
  the light route smoke, oracle and `ci-pass` check out `EVENT_HEAD`. A stale or ineligible freeze keeps ordinary
  `github.sha` routing.
- `test_push_reuse_checks_sha_and_outcome`: `plan` (`actions: read`, 5 min) checks metadata, required jobs and
  protected-path equality and emits `reuse=true` with the original candidate run ID and attempt. The
  `candidate-reuse` job downloads and fully verifies the artifacts of that run and attempt; only a successful
  verification may turn `ci-pass` green or authorize adoption; a failure turns it red.
- `test_push_record_is_run_bound` (R17 handoff to C): every main push run uploads a record of repository, ref,
  `before`, `after`, run ID and attempt.
- `test_shard_union_detects_dropped_and_duplicate_ids`: shard and serial reports must match independent per-cell
  collection, including parametrized IDs and misbound SHA, run, attempt or cell.
- The full per-cell union and each pytest compatibility oracle report must show a pass for each node ID in
  `ci/release-required-cases.txt`. The manifest lists all REL-005 oracle and pytest hook contract cases and is covered
  by the `ci/**` protected path. Update it when intentionally adding, renaming or retiring a required case.
- The soak workflow also selects `pyproject.toml` explicitly and runs outside the release gate.
- `test_shard_plan_is_deterministic`: committed weights from 0.30.4 candidate JUnit durations, LPT packing, ties
  broken by full node ID, a fixed default weight for a new case.
- `test_candidate_keeps_inventory_and_legacy_cut`: uv install, the 3.14 inventory job (pyright, marker inventory,
  skip and xfail rejection), legacy `full-matrix` gated on 0.30.5 for both cells. Only the verified merge publishes
  `junit-g2-rc-matrix-*`; legacy artifacts carry distinct names; artifact names are unique; a missing legacy cell
  fails.
- `test_doc_tests_includes_helper_reader` (#561 item 2; unresolved helpers fall back to selecting the test) and
  `test_docs_step_uses_pytest_args_file` (#561 item 7).

Done when: `python -m pytest -q P -k "ci_workflow or rel_matrix or release_shards"`; pyright `tools/ci_platform.py`.

### C. Hosted trust and publication (L; ag.effort)

Hosted Publish runs the verifier from pinned main and reads the source catalog from the verified candidate checkout.
Replays therefore use the catalog from the release being verified.

Files: `tools/release_ci.py`, `tools/release_evidence.py`, new `ci/release-protected-paths.json`,
`.github/workflows/publish.yml`, `P/test_release_ci.py`, `P/test_cut_candidate_evidence.py`, `P/test_rel_ci_dag.py`,
new `P/test_release_publish.py`.

- First, reproduce the `test_rel_005_live_and_soak_tests_are_deselected_by_the_default_command` flake (#561), then
  give the child pytest its own `--basetemp`, `TEMP` and `TMP` under `tmp_path`, keeping its deselection asserts.
- `test_hosted_rejects_wrong_ancestry_or_controls`: keeps the shipped first-parent gate; rejects side parents, a wrong
  integration base, a shallow clone, missing blobs, changed modes and protected renames.
- `test_protected_paths_cover_control_reads`: audit-hook `open` events of hermetic plan and verify runs, plus the
  workflow `run:` paths, are all listed in `ci/release-protected-paths.json`.
- `test_hosted_revision_skew`: the base-tag classifier, the fetched-main verifier and the candidate's shard plan each
  come from their own source. `publish.yml` checks out full history, fetches main and tags, and runs the verifier and
  the classifier from detached worktrees at pinned resolved commits, each with its own working directory and import
  path; the shard plan is read from the verified candidate tree. 0.30.5 is Tier 3 bootstrap from base v0.30.4; after
  it a missing base classifier fails closed.
- `test_selection_requires_effective_jobs`: plan-expanded required jobs; stale attempts and `candidate-reuse` runs are
  never selected as candidates.
- `test_r17_dispatch_needs_matching_push_record`: a dispatch's evidence is accepted only with B's push record whose
  `before` equals the candidate's first parent; a missing record or a record from another run holds.
- `test_publish_preserves_gates_and_deduplicates_upload`: receipt rejection, G5 before OIDC, matching, partial and
  conflicting PyPI files, original-event replay.
- `test_dry_run_verifies_staged_draft`: a manual dispatch reads the draft by release ID (draft-read access) and
  verifies its target, receipt and assets against the exact dispatched SHA.

Done when: `python -m pytest -q P -k "release_ci or cut_candidate_evidence or rel_ci_dag or release_publish"`, the
package suite twice under `-n 6` on Windows; pyright on both tools.

### D. Prepare, integrate, publish, recover (L; cx.effort; starts when A and C land)

Files: `tools/release_flow.py`, new `tools/release_cli_capture.py`, `P/test_release_flow.py`.

- `test_prepare_binds_cli_reviews_and_g3`: sanitized command variants, missing output, stale approval, independent
  review families, score, G3 prerequisites.
- `test_prepare_reruns_on_merged_sha`: after a squash, `prepare` runs again on the merged SHA and the head-bound
  checks and reviews must be satisfied for it.
- `test_freeze_replaces_pr_and_bounds_retries`: `rel/<ver>-ff<N>`, cancels both runs, lost push race, two-base-move
  squash fallback, fresh prepare after a UI merge.
- `test_select_ci_stops_at_reuse_without_dispatching`; keep the R17 test; add
  `test_r17_holds_when_dispatch_races_main`.
- Prepared record: one fixed-name variable `PEERHUB_RELEASE_PREPARED` (JSON map keyed by head SHA), read in workflows
  through `env:` from `vars`. Updates are serialized under the release lock, read back and verified; every
  recoverable head is retained; only closed entries are pruned. Tests: interruption, competing updates, recovery
  after three later cuts.
- `test_publish_stage_only_then_flip_once`: `publish --stage-only` uploads the receipt and reads back exactly one
  matching asset without flipping; after a green hosted dry run, `publish` rechecks the same bytes and gates and flips
  once by release ID; a lost flip reply is reread by ID; a red or active main push blocks.
- `test_definitive_draft_rejection_allows_resume` (#561 item 1): HTTP 422 or 403 clears `create_sent`; a timeout
  keeps it.
- `test_timing_keeps_retries_and_wall_time`: queue, execution, overlap, retries; frozen-head-to-PyPI and
  classify-to-PyPI reported apart.

Done when: `python -m pytest -q P -k release_flow`; pyright on both tools.

### E. Profile tools and checklist (S; ag.standard)

Files: `tools/model_ping.py`, `tools/profile_refresh.py`, `P/test_model_ping_model.py`, `P/test_profile_refresh.py`,
`P/test_profile_checklist.py`, `docs/model-profiles/README.md` (the #561 item 6 known-limit note only).

- `test_missing_cli_identity_retains_quota_cause` (#561 item 3): outcome `fail` with both sanitized causes.
- `test_shadowed_noop_names_workspace_file` (item 4).
- `test_null_verified_rollback_is_conflict` (item 5): a clean conflict, bytes unchanged.
- `test_retired_scan_uses_only_tracked_active_text` (#564): NUL-delimited `git ls-files`; history and symlink
  exclusions kept; an untracked `_review/` capture does not fail the suite.

Done when: `python -m pytest -q P -k "model_ping_model or profile_refresh or profile_checklist"`; pyright on both
tools.

### F. Timeout and settlement EDGE (S; ag.effort)

Files: `peerhub/_model_config.py`, `peerhub/extensions/ask.py`, `peerhub/cli/store_select.py` (only if its test
shows a miss), `tests/communication/test_ask_timeout_policy.py`, `tests/communication/adapters/test_config_discovery.py`.

- Rename `STORAGE_SETTLEMENT_SECONDS` to `STORAGE_ADMISSION_SECONDS` (the budget is admission-only).
- Legacy `runtime_timeout` rows (#564 item 2): prefer named fields; when they are absent, decode a positive finite
  numeric legacy limit and a strictly boolean confirmation independently; leave `kind` unknown without evidence.
  Pin `[17, false]`, missing, truncated and malformed payloads on the first receipt and on replay. The wording of
  `R-timeout-cause-evidence` stays; the pinned-test change is listed for review.
- Settlement reads use `bridge_claims.read_snapshot` (bounded, 30 s busy timeout) instead of raw 5 s `mode=ro`
  connects; sidecar-free preview reads keep their helper. `test_settlement_busy_timeout_is_pinned` asserts the
  effective busy timeout on that connection. `test_each_settlement_write_survives_writer_lock`: a separate writer,
  synchronized by events, holds `BEGIN IMMEDIATE`; each settlement write (`no_terminal`, mark lost, claim release) is
  tested on its own through the lock release, then durable evidence, claim state and uncertainty are asserted.
- `test_store_select_allow_process_missing_workspace_root` (real Git linked worktree): a prospective workspace may
  inherit configuration, but store discovery requires an existing search root; pin that outcome.

Done when: `python -m pytest -q tests/communication/test_ask_timeout_policy.py
tests/communication/adapters/test_config_discovery.py`; pyright on the three modules.

### G. Profile data for 0.30.6 (S; ag.standard)

Files: `peerhub/config_data/model-defaults.toml`, `docs/model-profiles/probe-evidence.json`, generated views under
`docs/model-profiles/`. Advance the cc expectation and the defaults revision; for the eight profiles update checked
dates and evidence references, remove the stale "PONG pending" card text, keep prior attempts and cc
`observed.effort = null`. Done when: `python -m tools.render_model_profiles --check`, the profile checklist tests,
and an online `peerhub profile check` with clean config.

## Order and assembly

A, B, C, E, F start together against the frozen contracts (C stubs A; B stubs C's selection); D starts when A and C
land. Assembly on `rel/0.30.5`: E, F, A, then B and C, then D. Then the lead runs `python -m pytest -q -n 6`,
`python -m pyright`, the platform-sensitive marker run and `verify-junit` on Windows, and fixes the stale R17 line
reference in `docs/requirements.md`.

## Design corrections to `release-path-0.30.4-tdd.md` and `release-workflow.md`

1. Bootstrap: the Tier 3 base-classifier exception and the legacy `full-matrix` gate move from 0.30.4 to 0.30.5 with
   published base v0.30.4; removing legacy parity on a later cut needs both cells reconciled first.
2. Prepared record: the fixed-name variable and retention rule of lane D replace `PEERHUB_RELEASE_PREPARED_<HEAD>`
   (a `GITHUB_TOKEN` cannot read variables through REST; names are uppercase; per-head names accumulate).
3. Shards: eight per cell, deterministic as in lane B.
4. Exact head and reuse split: as in lane B.
5. Hosted verifier and classifier from detached worktrees: as in lane C.
6. Runner concurrency: Spike A measures the actual concurrent wave, queueing and dispatch-to-green with legacy off for
   the recurring budget; serial and merge jobs and overlapping PR checks count. If eight shards miss 8 min, try seven.
7. Timing: dispatch-to-green includes queue, serial work, inventory and merge, with legacy timed apart. Above 8 min
   the fast path stays pending owner re-baseline. Report frozen-head-to-PyPI (target 11-15 min) and
   classify-to-PyPI for approved data (12-19 min) apart.

## Release order

1. Rehearsal in `greatgc-flow/peerhub-release-probe` before merging 0.30.5 (no PyPI publisher, disposable draft):
   Spike A = eight-shard timing and the union verifier. Spike B = seed main with the assembled 0.30.5 controls, then a
   one-commit version change through freeze, light PR, branch candidate, fast-forward, push reuse (zero extra
   matrices), staged receipt and hosted dry run; repeat with a protected change and require the ordinary route. Record
   run IDs, attempts, refs and artifact hashes on #562. Decision at the 0.30.5 cut: Spike A ran on the
   candidate branch in this repository (run 47035251548: 16 shards, serial, inventory and both merges green; shard
   jobs 5-10 min, plan to merge about 12 min). Spike B moves to just before the 0.30.6 cut, because 0.30.5 itself
   takes the ordinary post-merge path and the fast path first runs in 0.30.6.
2. 0.30.5: verify 0.30.4 on PyPI first (classification base). One PR; full local checks, CLI capture review, two
   cross-family reviews on the frozen head (mean >= 80, no functional defect, changed pinned tests listed). Squash
   merge; `prepare` again on the merged SHA; post-merge candidate with both sharded cells and legacy parity; G3 on the
   merged SHA; draft; `publish --stage-only`; hosted dry run against the staged draft; `publish` (flip once);
   closeout (clean install, wheel-to-tag, notes).
3. 0.30.6: lane G through the fast path; measure and record against the targets above.
