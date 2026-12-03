# Orchestrator check: environment, permissions and token cost (2026-12-03)

Draft (owner ledger rows 65–66, 70). Companion to the [release plan](plan-and-efficiency-2026-12-03.md). "Lead" means the orchestrator session.

## 0. Cost evidence

[Workspace session audit and cap replay](#workspace-procedure-and-moves)

## 1. Decisions for the owner

- D1–D3 and D6: [Workspace procedure and acceptance](#workspace-procedure-and-moves).
- D4: Ship the lesson with #557 in the single 0.31.0 PR.
- D5: Schedule the cc reader for 0.31.1 subject to §6.

## 2. Workspace procedure

[Applied settings, restart acceptance, handoff and rollback](#workspace-procedure-and-moves)

## 3. PeerHub changes

### 3.1 Changing facts live in data

Keep §7.2 data separate from lesson wording. At profile refresh review, use `peerhub/config_data/model-defaults.toml` `[observed_versions]` as the CLI inventory. Each row needs paired schema/help evidence, version and date. Demote missing/changed keys, clear typed facts and update `settles`.

### 3.2 Lesson (exact text for `peerhub/config_data/lessons.toml`)

Aliases permit a lesson longer than five lines.

```toml
[[lessons]]
id = "orchestrator-check"
guide_order = 12
updated = "0.31.0"
title = "Orchestrator self-check: environment, permissions and token cost of the lead session"
aliases = ["lead-check", "orchestrator-env", "token-check"]
keywords = ["orchestrator", "lead", "check", "environment", "settings", "token", "tokens", "context", "compact", "compaction", "output", "cap", "diff", "MCP", "skills", "permissions", "polling", "background", "brief", "session", "quota", "efficiency"]
symptom = "A lead session spends time and tokens on repeated calls, large context or output, polling, permission prompts or quota surprises."
fix = """Run once per lead session and after upgrades. Reduce extra calls first, then context and output. Check managed, user, project, local, launch and environment layers. Treat unresolved layers and keys absent from your version's schema or help as unknown. Leave managed settings to the owner.
- Settings: {settings}
- Workspace settings, lead wait and /clear procedure: https://github.com/greatgc-flow/peerhub/issues/574
- Handoff: carry forward the task, grants, relevant commit and receipt IDs, and unresolved effects.
- Permissions: peerhub diag permissions checks peers.
- Briefs: name role, grant, legal tools, symbols and ranges, tests and reply format. For writable asks use one --expect-paths per glob. Choose a class from peerhub ask --help. Keep stdout and stderr apart.
- Sessions and quota: read peerhub diag --plan before launch. Use fresh streams for independent reviews and check peerhub diag health --stream ID before resuming the same objective. Defer exhausted pools and reconcile uncertainty before retry. See peerhub explain parallel-quota and peerhub explain collaboration."""
issue = "owner request 2026-12-03; docs/design/orchestrator-check-2026-12-03.md"
```

### 3.3 Guide line

`guide_order = 12` extends the existing topic line by 20 ASCII bytes. Pin the entire line:

```text
More: `peerhub profile list`; peerhub explain <topic> for: setup, ask-basics, writes-and-uncertain, store-and-upgrade, parallel-quota, discovery-commands, report-issues, ag-recipe, api-peers, collaboration, orchestrator-check; `peerhub explain lessons`.
```

In `setup.fix`, replace `peerhub explain collaboration before delegating.` with `peerhub explain collaboration before delegating; a lead session also runs peerhub explain orchestrator-check once.` Always set both lessons' `updated` to the shipping version. Preserve onboarding order.

In 0.31.3 append this exact line in `peerhub/cli/guide.py::render_guide` before Uncertain:

```text
Lead: Chain read-only tasks; read receipts first. See orchestrator-check.
```

At 0.31.3 bump the lesson's `updated` and append `- Chain: run peerhub batch run MANIFEST --chain --batch-id ID --max-parallel 1 for dependent read-only tasks. Read the receipt first. Open the stored reply when more evidence is needed. Start writes separately after review.` Regenerate the reference. In `tests/communication/e2e/test_cli_guide.py::test_no_fixed_parallelism_in_guide_docs_or_lessons`, exempt only the exact serial command. Removing `--chain` must fail the guard.

### 3.4 Check command (D5, after the lesson)

`peerhub diag orchestrator --cli cc [--workspace PATH] [--cli-version X.Y.Z] [--scope {unknown,local,managed}] [--cap-target N] [--json]`. Use explicit lead evidence (§7.3) because the cache can describe a different executable. Ship the unreadable-layer fix for `diag permissions` with it.

## 4. Release placement

1. [Workspace rollout and lead-local checks](#workspace-procedure-and-moves).
2. 0.30.6 is #551 profile data after Spike B. Controls follows (#567/#568/#559/#562 plus §7.4).
3. 0.30.7 stays isolated to #563.
4. 0.31.0 combines #557 and §7.2 in one PR, with ordinary PR CI and fresh post-merge evidence. PACE/reset review stays with #557. The lead must sync this placement into the companion plan's release table before cutting 0.31.0.
5. 0.31.1 carries §7.3 after #552, #551 preview and #504 on fixture proof. B1 owns shared diag entry points.
6. 0.31.2 ships receipts and briefs. 0.31.3 ships single-use read-only chains and guidance (§7.7). Both Tier 3. Preserve 0.31.0's protected-metadata path.

One PR per release. Other issue gates and quota-opt-in probes stay in the companion plan.

## 5. Measurements

`peerhub profile stats --class C` is the aggregate baseline across stored history. Windowed comparisons belong to the [tracked peer measurement work in #574](https://github.com/greatgc-flow/peerhub/issues/574), outside these cuts. Filter by UTC ask creation time in `[since, until)` in `peerhub/extensions/profile_stats.py::_ask_rows` before grouping and aggregation. NEW `tests/communication/e2e/test_ask_metrics.py::test_profile_stats_filters_utc_window_before_aggregation` seeds rows immediately before, at and after each bound; only at/after the start and before the end enter counts, coverage and sums. Compare disjoint windows matched by task class, binding, effort and retry policy. Report counts and token coverage, keep missing per-call metrics unknown and preserve the HEAVY resume guard. [Feedback loop](../feedback-loop.md) · [Collaboration](../collaboration.md) · [Workspace aggregate method and join](#workspace-procedure-and-moves)

## 6. Decision gates

For D5 the workspace owner uses the existing manual procedure in three seeded sessions with verified local-scope fixtures. The oracle is default `30000` with no setting, effective `9000` with a local override, and `UNKNOWN/unreadable` with a malformed layer. Count UTF-8 bytes of all displayed evidence per session, including rereads. Build D5 if any result mismatches the oracle or any single session exceeds 4,096 bytes. Defer if all three match and each stays at or below 4,096 bytes. [Workspace acceptance handoff](#workspace-procedure-and-moves)

## 7. TDD plan

### 7.1 Requirements registry and ownership

Copy into `docs/requirements.md` per cut. All nine are proposed **non-owner rows**, absent from its 165 slug rows (`rg "^\| R-" docs/requirements.md`) and `tests/communication/package/owner_requirements.json`.

| ID | Behaviour | Pinning tests |
|---|---|---|
| R-orchestrator-settings-data | The installed wheel and sdist contain versioned provider settings facts. The lesson renders verified defaults, ranges and units. Advisory and unverified entries render verification steps without actionable values. | `tests/communication/package/test_orchestrator_settings.py::test_orchestrator_settings_validate_and_render`, `tests/communication/package/test_rel_build_install.py::test_rel_008_wheel_and_sdist_contain_all_runtime_data_and_every_module_and_no_dev_junk` |
| R-orchestrator-check-lesson | The orchestrator self-check opens by ID and alias and is discoverable from setup, the offline guide within its byte and line bounds, and the upgrade lesson index. The generated reference matches the installed lesson source. | `tests/communication/e2e/test_cli_lessons.py::test_orchestrator_check_lesson_and_upgrade_discovery`, `tests/communication/e2e/test_cli_lessons.py::test_lessons_generation_drift`, `tests/communication/e2e/test_cli_guide.py::test_guide_lists_orchestrator_check_within_budget` |
| R-diag-orchestrator | The orchestrator diagnostic reports allowlisted settings with bounded text and JSON. Managed, uncertain or stale evidence yields no edit instruction. Unsupported CLI readers report unsupported. Inspection opens no store, starts no process and writes no files. | `tests/communication/unit/test_diag_orchestrator.py::test_orchestrator_layer_resolution`, `tests/communication/unit/test_diag_orchestrator.py::test_orchestrator_path_scope`, `tests/communication/unit/test_diag_orchestrator.py::test_orchestrator_cli_output_is_bounded_and_offline` |
| R-cc-permissions-unreadable | An unreadable Claude settings layer makes the peer permission result unknown when no known risk is found. A readable sibling's known risk remains a warning. | `tests/communication/unit/test_diag_permissions.py::test_cc_unreadable_layer_preserves_known_risks` |
| R-release-active-push | CI selection waits within a fixed budget for the exact active main push and refuses failed, cancelled, missing or superseded evidence without dispatching a duplicate candidate. | `tests/communication/package/test_release_flow.py::test_select_ci_waits_for_pinned_main_push` |
| R-reviewer-mece | The reviewer role instructs gate reviewers to report each defect once and name a fix location and negative test for each affected sibling. | `tests/communication/package/test_role_files.py::test_reviewer_fix_guide_covers_each_affected_sibling` |
| R-workflow-receipt-only | Ask and batch receipt-only output bounds the report, keeps an exact reply locator and flags incomplete evidence for inspection without changing the execution exit. | `tests/communication/test_batch_cli.py::test_receipt_only_preserves_evidence_and_exit` |
| R-seat-brief-assembly | Role-file briefs for asks and manifest tasks assemble one adapter-owned TOOLS line before the task, using the resolved seat and preserving the explicit grant. | `tests/communication/test_batch_cli.py::test_role_brief_matches_resolved_seat` |
| R-batch-chain-completion | A single-use read-only chain runs serially in one invocation, saves gate evidence before each successor and commits one terminal receipt before output. Binding drift, rejection, uncertainty and cancellation stop successors. | `tests/communication/test_batch_run.py::test_chain_orders_gates_and_completes_once`, `tests/communication/test_batch_cli.py::test_chain_preflight_rejects_unsafe_inputs` |

### 7.2 Package the data, lesson and guide (0.31.0)

NEW `peerhub/config_data/orchestrator-settings.toml` and NEW `peerhub/config_data/orchestrator_settings.py::load_orchestrator_settings` (UTF-8 resource) and `render_orchestrator_settings` (validated rows). Substitute `{settings}` in `peerhub/cli/lessons.py::load_lessons`. Add TOML to `pyproject.toml` package-data key `"peerhub.config_data"`. Regenerate `docs/lessons.md` via its header command.

**Schema v1.** Exactly `schema_version = 1` (integer) and ordered `[[settings]]` (empty as `settings = []`). Unique `cli/key/source/status` as below, plus cap/diff demotion to unverified. `checked` is a TOML date, optional `cli_version` a numeric three-part string. Nonempty single-line `effect` and `settles`, the latter omitted only for verified. Verified cap requires integers `default/min/max`, `1 ≤ min ≤ default ≤ max ≤ 128000`, and `unit = "characters"`. Other rows omit these. Only diff allows its literal `env_override`. No workspace pilot table or target value. Invalid schema/rows raise `ValueError("Invalid orchestrator settings data")`; invalid/empty data or read failure renders `Settings data unavailable. Check your CLI schema.`

Rows in order, all `checked = 2026-12-03`. Omit `cli_version` until paired schema evidence exists.

| cli / key | source / status | Other fields | Exact effect | Exact settles |
|---|---|---|---|---|
| cc / bashOutputMaxChars | settings / verified | `default = 30000`, `min = 4000`, `max = 128000`, `unit = "characters"` | Successful Bash and PowerShell output uses an inline preview and a saved file above the cap. | omitted |
| cc / bashEditDiffEnabled | settings / advisory | `env_override = "CLAUDE_CODE_BASH_EDIT_DIFF"` | Controls terminal edit diffs. | Compare the modified-file note and hook payload in auto mode with the override unset. |
| cc / autoCompactWindow | settings / unverified | — | Candidate compaction window. | Verify units and trigger for your CLI version. |
| cx / tool_output_token_limit | settings / unverified | — | Candidate tool-output limit. | Confirm key, units and covered tool output in the CLI's schema or help and a before/after run. |
| ag / AGY_CLI_AUTO_COMPACT_OVERRIDE | env / unverified | — | Candidate compaction override. | Confirm the environment key and trigger in a before/after run. |

Render `CLI KEY: default DEFAULT UNIT (range MIN–MAX; checked YYYY-MM-DD). EFFECT`, `CLI KEY: advisory. EFFECT Check: SETTLES`, or `CLI KEY: unverified, do not set. EFFECT Check: SETTLES`, joined by LF plus two spaces. Append to a verified row ` CLI version VERSION.` or ` Confirm this key in your CLI version.`

**Red → green.** Use in-memory resources and existing `dist` fixture.

1. NEW `tests/communication/package/test_orchestrator_settings.py::test_orchestrator_settings_validate_and_render`. Pin five lines, changed synthetic provider default, cap/diff demotion and CRLF/Unicode. Reject `[workspace_pilot]` (including pending restart evidence), target values, bad schema/keys/identity/status/bounds, bool-as-int, absent table, missing `settles`, typed facts on demotion and misplaced override. Distinguish missing resource from empty list. Green with loader/render. In `tests/communication/package/test_rel_build_install.py`, extend `test_rel_008_wheel_and_sdist_contain_all_runtime_data_and_every_module_and_no_dev_junk` with both TOMLs (7→9). In `test_rel_008_both_artifacts_install_and_the_shipped_data_is_loadable`, run installed `explain orchestrator-check` outside checkout from both artifacts. Pin exit 0, heading and rendered default.
2. NEW `tests/communication/e2e/test_cli_lessons.py::test_orchestrator_check_lesson_and_upgrade_discovery`: exact ID/aliases (mixed case), setup order, value substitution, fallback, both topics since 0.30.7 and absent since shipping version. Green with loader hook, version bump and catalog edits. Regenerate for `test_lessons_generation_drift`.
3. NEW `tests/communication/e2e/test_cli_guide.py::test_guide_lists_orchestrator_check_within_budget`. Pin §3.3's full line, one occurrence, ASCII, LF, ≤1600 bytes and ≤14 lines. Compare JSON `guide` to text without final LF and open the topic via `main`. Green with order 12.

### 7.3 Offline checker and permission regression (0.31.1)

**Entry points.** In `peerhub/cli/app.py::main` skip store selection even with `--db`. Add action in `peerhub/cli/diag_cmd.py::register_diag_parser`; dispatch in `run_diag` after parent validation, before store imports/path resolution. Help: `Check lead settings from local evidence (read-only)`. Require cc/cx/ag. Defaults: workspace cwd (relative base), absent version (malformed exits 2), unknown scope, absent `--cap-target`. Unconditionally reject a supplied target outside integer `1..128000` at parse time (exit 2). Apply provider bounds only after verified local scope and matching version. `local` attests matching CLI schema and no unseen overrides. `managed` signals policy may apply. Add §3.4 syntax to `docs/commands.md`: `Checks Claude Code settings from local evidence. A completed report exits 0. See peerhub explain orchestrator-check.`

Add leaf in `tests/communication/e2e/test_cli_contract.py::test_inventory_file_equals_the_real_parser`; regenerate `docs/implementation/command_inventory.json` with `python tools/command_inventory.py --write`. NEW `orchestrator_effect` in `tests/communication/e2e/cli_extension_effects.py` (nearest `permissions_json`): CLI support, workspace changes effective value, version mismatch RECHECK, managed suppression, target absent/match/gap, JSON exact envelope.

NEW `peerhub/extensions/diag_orchestrator.py::orchestrator_report`, `format_orchestrator` (nearest `peerhub/extensions/diag_permissions.py::permissions_report`, `format_permissions`). Inputs: CLI, version, scope, optional target, workspace, home, env, injectable reader. Layers: user `CLAUDE_CONFIG_DIR/settings.json` (unset/empty: `~/.claude/settings.json`), project `<workspace>/.claude/settings.json`, local `<workspace>/.claude/settings.local.json`. Relative config dir unsafe. Read only config dir and diff override env. Equal case aliases collapse; conflicts give affected row UNKNOWN/unsafe. Empty override is present. Register in both extension gates' `m1` sets.

**Reads.** Reject remote drives before filesystem access, plus UNC/device/extended/drive-relative forms, streams, `..`, reserved Win32 names even with extensions, trailing dots/spaces, and drive aliases whose backing volume/root cannot be proven. Descend from verified local volume via single components (`NtCreateFile`, `RootDirectory`, `OBJ_DONT_REPARSE`, `FILE_OPEN_REPARSE_POINT`), holding directories without delete sharing. Compare directory-entry and opened volume/file IDs before reads; reject reparse/replacement/unproved containment. Regular files only, deny write/delete sharing; changed ID/size/mtime is unsafe. Missing/non-directory workspace unsafe; absent optional files/dirs under valid root empty. Case aliases dedup to higher layer. Read ≤256 KiB + 1, UTF-8/BOM LF/CRLF. Access/decode/JSON errors, duplicate keys, non-object or oversize are unreadable. Ignore unknown keys; require in-range integer cap.

**Row precedence.** Unsupported skips reads. In cc catalog order demotion gives UNKNOWN/unverified before env checks. Diff gives ADVISORY/advisory or ADVISORY/env_override, conflict UNKNOWN/unsafe. Verified cap gates: managed/unknown scope → UNKNOWN/managed or UNKNOWN/scope; absent version → UNKNOWN/version_missing; absent/stale evidence → RECHECK/version_mismatch. Then validate target against verified bounds before reads (usage 2), and reject config alias conflict. UNKNOWN priority unsafe > unreadable > invalid_value. Otherwise local > project > user > default. Target omitted → OK/observed, `want:null`. With target use OK/match or GAP/different. Verify layer precedence and defaults before stamping CLI evidence.

**Output.** Ordered compact ASCII JSON, example with explicit target and one row: `{"schema_version":1,"cli":"cc","status":"CHECKED","rows":[{"key":"bashOutputMaxChars","status":"GAP","layer":"default","effective":30000,"want":9000,"reason":"different","fix":null}]}`. Layer local/project/user/default/env or null; values integer or null; fix always null. `UNSUPPORTED` (cx/ag) or `DATA_UNAVAILABLE` (missing/invalid/empty cc data) has empty rows. Text `Orchestrator CLI: STATUS` then `KEY STATUS effective=VALUE (LAYER) want=VALUE reason=REASON` per row, null as `-`. Exit 0 completed, 2 usage. Both ≤1024 ASCII bytes including LF/CRLF.

**Permissions sibling.** `peerhub/extensions/diag_permissions.py::_cc` keeps ancestor scan and all fixes. Only `FileNotFoundError` means absent. Prepend one `Claude settings file is unreadable; check permissions and JSON` for any unreadable layer. Fix `{"check":"Claude settings files","action":"Check access and JSON, then rerun diag permissions"}`. Omit rejected content. Known risk WARN, unreadable alone UNKNOWN, otherwise OK (non-OK exits 4). Update `docs/permissions.md`.

**Red → green** (NEW nodes use files in §7.1):

1. `test_cc_unreadable_layer_preserves_known_risks`: healthy ag/cx, missing local OK, bad JSON/UTF-8, denied, directory, non-object UNKNOWN/4. With two broken layers and five broad rules expect WARN/4, warning first once in both outputs, all fixes and no content leak. Green with reader fix.
2. `test_orchestrator_layer_resolution`: Windows fixtures, version 2.1.334, cap 7000/7500/9000 then default (no target OBSERVED, target 9000 MATCH/GAP). Pin bounds/type, unknown/sibling configs, override, bad user over good local, absent catalog/version, stale or demoted key. Managed + conflicting config aliases and demoted diff + conflicting override short-circuit without settings reads. Green with pure report.
3. `test_orchestrator_path_scope`: spaced/Unicode root, home/override conflict, CRLF/BOM, case env conflict, missing/file root, missing settings, every rejected path class including unprovable drive alias, junction/replacement race, UTF-8/duplicate/oversize/metadata errors. No outside reads or filesystem access on rejected drive. Green with handle reader.
4. `test_orchestrator_cli_output_is_bounded_and_offline`: global `--db unused.db` with failing selection stub, cwd/explicit workspace, text/JSON both placements, unknown CLI/bad version. Usage 2 for `--plan` with action and plan filters without `--plan`. Target 0 or 128001 exits 2 regardless of evidence. Target 3999 exits 2 for verified local scope and matching cap version, but stale version returns RECHECK/version_mismatch with exit 0. All target cases above read zero settings files. Prohibit process/network/store/transcript/writes. Pin bounded exact output and omit sentinel. Green with dispatch/format/inventory.

### 7.4 Guarded repository changes (Controls PR)

1. NEW `tests/communication/package/test_release_flow.py::test_select_ci_waits_for_pinned_main_push`: fake sharded route, `version_changed=False`, monotonic clock. Compare initially terminal and polled green/failed push. Green ordinary dispatches once; green reuse adopts its exact source with zero dispatch. Vanished/cancelled, newer same-SHA, changed main/push attempt, a candidate-only attempt change during verification, missing jobs or deadline (API/verifier) yield zero adoption and dispatch.
   In `tools/release_flow.py::ReleaseFlow.select_ci` pin run/SHA/attempt and share one terminal validator for both timing paths. Deadline now + `POLL_SECONDS * PUSH_DISCOVERY_POLLS` (30 s) bounds sleeps/API/jobs/artifacts/rechecks/Git, including `ReleaseFlow.first_parent` and `tools/release_ci.py::verify_frozen_candidate`. Pass remaining timeout into each subprocess. In `ReleaseFlow.adopt_reuse` reread the separate source candidate **after** verification under that deadline. Require the pinned source SHA/run/attempt still completed green. Reread remote main/latest push/push attempt before reuse/dispatch. Ordinary route requires green plan/ci-pass and explicit skipped reuse/candidate jobs. Errors: `main push missing`, `main push superseded` (including source drift), `main push ended without success`, `main push routing evidence incomplete`, `main push wait deadline exceeded`. Preserve other routes.
2. NEW `tests/communication/package/test_role_files.py::test_reviewer_fix_guide_covers_each_affected_sibling`. Pin the last fix-guide sentence in `docs/roles/reviewer.md`: `Report the defect once. For each affected sibling, name its fix location and the negative test that proves the fix.`

If Controls adds prepare binding, NEW `tests/communication/package/test_release_flow.py::test_prepare_binds_merged_pr_ci_to_the_run_recorded_while_open`: open run 41 attempt 1 green, merged attempt 2 green; reject before persisting in `tools/release_flow.py::ReleaseFlow.prepare` / `check_pr`.

### 7.5 Workspace verification

[Workspace pilots, wrappers and audit handoff](#workspace-procedure-and-moves)

### 7.6 Verification, release order and scope

Run red nodes first, then on the lead's Windows host:

```powershell
$pkg = "tests/communication/package"
$e2e = "tests/communication/e2e"
$unit = "tests/communication/unit"
$registry = "$pkg/test_requirements_registry.py"
python -m pytest -q -n 6 "$pkg/test_release_flow.py" "$pkg/test_role_files.py" $registry
python -m pyright tools/release_flow.py tools/release_ci.py "$pkg/test_release_flow.py"
python -m pytest -q -n 6 "$pkg/test_orchestrator_settings.py" "$pkg/test_rel_build_install.py" "$e2e/test_cli_lessons.py" "$e2e/test_cli_guide.py" "$pkg/test_release_policy.py::test_tier_floor_uses_cumulative_diff_and_labels" $registry
python -m pyright peerhub/config_data/orchestrator_settings.py peerhub/cli/lessons.py "$pkg/test_orchestrator_settings.py"
python -m pytest -q -n 6 "$unit/test_diag_orchestrator.py" "$unit/test_diag_permissions.py" "$e2e/test_cli_contract.py" "$e2e/test_cli_help_gaps.py" tests/continuity/test_m2_m3_exit_gates.py tests/communication/architecture/test_arch_extension_graph.py $registry
python -m pyright peerhub/cli/app.py peerhub/cli/diag_cmd.py peerhub/extensions/diag_orchestrator.py peerhub/extensions/diag_permissions.py "$e2e/cli_extension_effects.py"
```

Ship in §4 order. Controls are guarded Tier 0; 0.31.0 data/CLI output/metadata and 0.31.1 read-boundary/CLI/registry are Tier 3. Bump `peerhub/_version.py` before upgrades/artifacts. Classify against the previous tag. For 0.31.0 run `tools/release_ci.py::verify_protected_paths` on integration base and candidate per [release workflow](../release-workflow.md#protected-candidate-inputs). Expect `pyproject.toml` mismatch, ordinary PR CI and fresh merged-SHA evidence. Add changelog lines; lead updates handoff.

At freeze, verify from a clean checkout that the #574 link leads to the published workspace procedure. Render `peerhub explain orchestrator-check` and regenerate the reference. Scan both the rendered lesson and its section in `docs/lessons.md` for scratch links, absolute local paths and file URIs. Hold the lesson release if the procedure link fails or any local path remains.

**Out of scope:** classifier changes, automated settings writes, generic config scanning, cx/agy readers, packaged transcript collection, stats windows, arbitrary dependency graphs and automatic retries.

### 7.7 Receipt, brief and chain contracts

**Receipt (0.31.2).** Add `--receipt-only` in both ask/batch parsers. Reject dry-run, final-only, JSON, responses or >8 tasks (2). Suppress live output in `run_ask`; both runners call NEW `peerhub/extensions/batch.py::format_receipt` (nearest `render_text`). Preserve execution exit/stderr. Compact ASCII JSON plus LF: `{"batch_id":null,"rows":[{"task_id":null,"status":"delivered","scope":"observed_clean","verdict":"AGREE","score":90,"report":"Checked tests.","inspect":false,"stream":"s","response_record_id":"r","response_position":51}]}`. Batch supplies IDs in manifest order. Scope is `not_requested`, `observed_clean` (observed, zero outside, complete), `breach` (nonzero outside) or `unknown` (expected but missing, partial or unavailable).

Project `record_id` and `requested_record_id` through worker and recovery rows. In `peerhub/extensions/ask.py::read_batch_terminal` take the latter from the validated request row. Require equal nonempty IDs before parsing a verdict or assigning the locator. A mismatch (including `pending_earlier_record`) yields inspect with null verdict, score, report and locator even for a well-formed earlier OBJECT. In the snapshots in `ask` and `_read_delivery_result`, read positive position by reply ID and stream. Null an unavailable or oversized locator and inspect. Reuse the original store: `peerhub --db DB record read --stream ID --after POSITION_MINUS_ONE --limit 1 --json`; verify exact response ID. Reject wrong store or ID.

Status/scope suffice for non-review/vote; their review fields are null. NEW `parse_review_receipt` requires entire LF-normalized `VERDICT: AGREE|OBJECT\nSCORE: N/100\nREPORT\n<body>\nEND REPORT` plus optional LF, N integer 0–100, nonblank body and no duplicate markers. After stripping indent/list prefix, `SAFETY`, `BLOCKER`, `BLOCKERS` labels (case-insensitive, optional colon/detail), nonterminal/failure, missing/truncated reply, denial, breached/unknown scope and malformed review trigger inspect. Inspect hides report/score; preserve OBJECT only from a complete valid frame attributed to this request. Escaped JSON report ≤768 bytes, row ≤2048, no slicing. NEW `test_receipt_only_preserves_evidence_and_exit`: writer, AGREE+blocker, CRLF/Unicode, 50 KB trailing OBJECT, valid earlier OBJECT (null verdict/locator with inspect), escaped overflow, eight max rows (≤16,512 bytes), mixed exits, denial/scope, replay without position, page 2, later append and wrong store. Keep default/final-only pins.

**Brief (0.31.2).** Ask `--role-file PATH` requires query files. Manifest `role_file: string` in `peerhub/extensions/batch.py::parse_manifest` requires `prompt_file`; paths relative to manifest. Absent preserves prompts. NEW `assemble_brief` beside `peerhub/extensions/adapters/common.py::render_prompt`: UTF-8/BOM, LF, trim section-edge LF. Output `ROLE\n\nTOOLS: ADVICE\n\nTASK`. Reject missing/blank/invalid inputs, case-insensitive indented TOOLS header in any input, or >1 MiB assembled. `ProviderSpec.brief_tools: str | None = None`; None rejects. `CcSpec` `Use tools named in your grant.`, `CxSpec` `Use granted shell reads and named tests only.`, `AgSpec` `Use granted file tools and explicitly granted tests only.` Load role in `read_ask_prompt`; assemble in ask `run_ask` and CLI `run_batch` preflight after seat resolution. NEW `test_role_brief_matches_resolved_seat` (§7.1): alias, exact order, API refusal, Windows spaces/Unicode/CRLF, TOOLS in second query, overflow only after role/line added, missing role and late invalid task (zero launches). Green with adapter data/assembly.

**Chain (0.31.3, read-only and single-use).** No writer, conditional fix, skipped branch, automatic retries or resume in this cut. `register_batch_parser` adds `--chain` (manifest only, max-parallel 1, implies receipts, dry-run allowed, output overrides rejected). In `Task`/`parse_manifest`/`validate_tasks`, accept 2–8 ordered lookup/review/vote tasks, first with no `after`, later always `after: string` naming immediate predecessor. Reject `when`, writable, expected-path globs and policy-only or no-workspace seats: require `os_sandbox` read-only. `peerhub/cli/batch_cmd.py::run_batch` returns 2 on chain manifest/option error, before claim/spawn/event. Dry-run also takes no claim and emits no event.

Preflight freezes prompts, adapter, canonical workspace, effective profile, binding, adapter fingerprint and read-only OS grant (no extra roots). `default_argv_builder` passes expected tuple in a private worker control payload; NEW check in `peerhub/extensions/ask.py::ask` after target construction and before prompt storage/provider dispatch compares that same target and checks the effective sandbox invocation. Mismatch fails before launch. A writable follow-up needs a separate approved invocation because expected paths are only a post-write check.

Extend `peerhub/extensions/batch.py::derive_ids` with keyword `chain=False`. For chains use stream `chain-H` and request `c-H` with respective SHA-256 domains `peerhub:chain:stream:v1\0` and `peerhub:chain:request:v1\0` plus exact ASCII batch ID, NUL, task ID; H is the first 20 lowercase hex digits. Dry-run, worker launch, recovery and receipt lookup all use these IDs, with no fallback to ordinary batch IDs.

In extension `run_batch`, after preflight validate the canonical DB parent and `<canonical-db>.chains` on a local volume using §7.3 no-follow handles. If the claims parent is absent, create it relative to the validated DB parent, then reopen and verify it. Reject aliases/reparse points/unproved containment. Hold the verified claims parent and exclusively create the child relative to it. Child name is full lowercase SHA-256 of `peerhub:chain:claim:v1\0` plus exact ASCII batch ID. Existing claim (even empty) exits 4 with stderr `chain ID already used; inspect saved evidence` and no worker/event. Verify child identity and retain its creation handle without delete sharing until all publication ends. Reject replacement or unproved identity before the first write. Create each temporary file exclusively, flush it, and publish by atomic no-replace rename relative to that same child handle. Commit `claim.json` (schema 1, original batch ID, SHA-256 normalized tasks/bindings) before spawn, `step-N.json` (task ID, status, locator, scope, verdict, advance/block) before advancing, and `final.json` before emitting identical bytes once. Storage error stops; keep claim. Review/vote prompts include the frame. Continue on clean lookup/framed AGREE. OBJECT, inspect, cancellation or unconfirmed termination blocks even after later delivery. Final is receipt plus `event:"chain_completed"` and `status:"completed"|"blocked"`, ≤16,528 ASCII bytes including LF, exit 0/1. After parent loss inspect saved files; rerun launches nothing and emits no event.

NEW `test_chain_orders_gates_and_completes_once`: AGREE → 3 launches/0, middle OBJECT → 2 launches then BLOCKED/1, final OBJECT → 3/1. Cancel during recovery/unconfirmed kill → no successor. Test interruption before/after gate and after final commit before stdout. Pin `.`, `..`, `CON`, trailing dots, case-distinct IDs, aliased parent (reject), same-ID race and changed-manifest retry. Inject child replacement between creation and first write; assert zero outside writes and zero worker starts. Preseed ordinary batch same IDs/prompt and AGREE; it cannot advance chain. Drift profile/workspace/grant → zero next-provider starts. Pin 8 maximal rows, 64-byte ID and exact final.json/stdout bytes. NEW `test_chain_preflight_rejects_unsafe_inputs`: real CLI preview, parallel 2, late bad dependency, writable, object gate or policy-only seat. Invalid exits 2 before worker/event. Green with preflight/binding/claim then gate and final receipt. Extend §7.2 guide/lesson pins.

Register flags in `cli_extension_effects.py`, update inventory, `docs/commands.md` and `docs/batch.md`. Preserve parallel and legacy pins. Verify with §7.6 variables:

```powershell
python -m pytest -q -n 6 tests/communication/test_batch_cli.py tests/communication/test_batch_run.py "$e2e/test_cli_ask_bridge.py" "$e2e/test_cli_contract.py" "$e2e/test_cli_help_gaps.py" "$e2e/test_cli_guide.py" "$e2e/test_cli_lessons.py" $registry
python -m pyright peerhub/cli/ask_cmd.py peerhub/cli/batch_cmd.py peerhub/extensions/batch.py peerhub/extensions/adapters/common.py tests/communication/test_batch_cli.py tests/communication/test_batch_run.py
```

## 8. Ownership: PeerHub or workspace harness

[PeerHub #574](https://github.com/greatgc-flow/peerhub/issues/574) tracks portable contracts and is the stable link to the workspace procedure. Paths below are relative to the owning repo. `T` is `workspace/.claude` in the workspace harness.

| Item | Owner | Boundary | Canonical home | Other repo keeps | Move or follow-up |
|---|---|---|---|---|---|
| Shell cap and edit diff | Workspace harness | Applied harness values | `T/settings.json` | Procedure link | Keep applied values there. Check overflow, complete retrieval and edit notices after restart. |
| Artifacts and connectors | Workspace harness | Workspace tool footprint | `T/settings.json` | Procedure link | Keep workspace choices there. Measure overhead and exercise retained tools after restart. |
| Skill overrides and deployment | Workspace harness | Prune, invoke, restore | `T/settings.json`, `T/skills/`, `env/manifest.toml` | — | Correct the audit to 18 off, 10 user-invocable-only, one name-only. Pin clean restore and retained invocation. |
| Compaction setting and launch preset | Workspace harness | Lead launch scope | NEW `docs/orchestrator-efficiency.md`, lead-local `.claude/settings.local.json` for tests | Procedure link | Move preset, rollback and compaction trial. Prove units and trigger before changing a value. |
| Context-budget reminder and hook overhead | Workspace harness | Claude transcript and hook data | `T/hooks/context_budget.py::main`, Stop in `T/settings.json`, `tools/envsync.py::cycle_repo`, `T/hooks/session_hygiene.py::main` | — | Template/register missing hook. Verify lead scope, latency and attached bytes. |
| Local ask and collect | Workspace harness | Job launch and local captures | `T/skills/cross-check/scripts/{ask.sh,collect.py}` | — | Register for sync and discover interpreter portably. Retire local TOOLS generation and receipt parsing when product equivalents ship. |
| Local chain wrapper | Workspace harness | Background job and wake | `T/skills/cross-check/scripts/{chain.sh,_chain.py}` | — | Disable score-only advancement now. Sync if retained. Delegate supported read-only chains after release and keep unsupported steps manual. |
| Audit and lead measurement | Workspace harness | Local transcripts and lead costs | `T/skills/cross-check/scripts/audit.py::Audit`, NEW `docs/orchestrator-efficiency.md` | Aggregate-method link | Sync one collector and move the audit, restart protocol and acceptance joins there. Keep raw captures private. |
| Peer metrics and budgets | PeerHub | Recorded peer usage, outcomes and session health | `peerhub/extensions/{profile_stats,stream_health,ask}.py`, `docs/{feedback-loop,collaboration}.md` | Command links | Keep UTC cohorts, coverage and resume advisories in #574. Preserve unknown per-call metrics and HEAVY guard. |
| Provider settings facts and diagnostic | PeerHub | Versioned semantics and read-only inspection | NEW `peerhub/config_data/orchestrator-settings.toml`, NEW `peerhub/extensions/diag_orchestrator.py`, CLI inventory in `model-defaults.toml` | Product link | Drop `[workspace_pilot]`. Keep verified defaults/ranges/units and evidence. Take targets from callers. Keep unresolved facts advisory or unknown. |
| Orchestrator lesson and guide | PeerHub | Portable self-check and receipt guidance | `peerhub/config_data/lessons.toml`, `peerhub/cli/guide.py::render_guide` | `peerhub explain orchestrator-check` | Ship discovery, lesson and reference. Link to applied settings and lead procedures. |
| Bounded receipts and exact retrieval | PeerHub | CLI output, exit and reply identity | `peerhub/cli/ask_cmd.py::run_ask`, NEW `peerhub/extensions/batch.py::format_receipt` | Product link | Pin blockers, denials, omissions and retrieval. Preserve final-only and stderr. |
| Dependent batch execution | PeerHub | Admission, gates, durable completion and duplicate prevention | `peerhub/extensions/batch.py::{parse_manifest,validate_tasks,run_batch}` | Product link | Ship single-use read-only chains first. Track conditional writes and recovery separately in #574. |
| Brief assembly and reviewer contract | PeerHub | Adapter-owned TOOLS advice and caller grant | `peerhub/cli/ask_cmd.py::read_ask_prompt`, `peerhub/extensions/adapters/common.py::ProviderSpec`, `docs/roles/reviewer.md` | Product link | Pin ask and batch seat resolution, sibling fixes and negative tests. |
| `/clear`, handoff and lead wait | Workspace harness | Harness checkpoint, wake and re-entry | NEW `docs/orchestrator-efficiency.md`, thin `T/skills/{cross-check,session-close,release-peerhub}/SKILL.md` triggers | Procedure link beside generic handoff | Move settled-effects and `/clear` procedure, verify re-entry. PeerHub retains exact CI selection in `tools/release_flow.py::ReleaseFlow.select_ci`. |
| Owner-request ledger | Workspace harness | Request-to-enforcement map | `docs/owner-requests.md`, rows 62–71 | Link from #574 | Fill Home cells with issue and enforcement links. Each owning repo keeps its requirements and tests. |
| Quota routing | PeerHub | `diag --plan` facts and enforceable dispatch policy | `docs/feedback-loop.md`, `peerhub/config_data/lessons.toml` (`parallel-quota`), `models.toml` | Product link | Remove duplicated routing order from skill. Workspace preferences and review concessions stay in its workflow. |

### Workspace procedure and moves

[Workspace procedure via #574](https://github.com/greatgc-flow/peerhub/issues/574). Move portable procedures and aggregate audit findings into the workspace procedure; keep raw transcripts and audit inputs private. Confirm the published link at freeze. Restart effectiveness remains unverified. The Stop config points to a live-only hook and cross-check points to five live-only scripts including `_chain.py`. Give retained files explicit manifest entries and use portable interpreter discovery.

**Review 4 transfer to #8.**

- Audit input for `Audit`: optional `--replay-file PATH` (private JSONL). Join by session ID and tool-use ID. Each row carries full output, inline preview and refetch events tied to call IDs and half-open ranges in that output. End retained-token credit at the next context reset. `test_audit_matches_session_and_task_totals` pins partial refetch then reset and unavailable estimate without the file. Keep replay and audit denominators separate. Raw files stay private.
- Wrapper grant handoff: `ask.sh` passes `--writable` only for a validated writable grant and one `--expect-paths GLOB` argv pair per validated glob. Preserve saved grant for `collect.py`. Positive fake-worker fixture checks exact argv with multiple globs and accepts clean observed scope. Missing requested scope still inspects.
- Wrapper gate acceptance: score 100 with `OBJECT`, and score 100 with no verdict, both launch zero successors.
- D5 handoff acceptance: run the three fixtures in §6. With matching results and a largest transcript display of 4,096 UTF-8 bytes, defer. With matching results and one 4,097-byte display, build. With all displays ≤4,096 bytes and one mismatched result, build.

**Split.** PeerHub owns provider facts, CLI contracts, peer telemetry and portable guidance. The workspace harness owns applied values, lead transcripts, launch/wait behavior and `/clear` execution. Join by task or receipt ID and share only aggregates. Disable score-only advancement now; after the read-only chain ships, unsupported steps remain manual.
