# Design: Reliable, Explicitly Authorized `ag` Implementation Workers (0.30.4, #537)

**Status:** Design for TDD | **Target:** 0.30.4 | **Scope:** `ag` (`agy` CLI) adapter, `diag permissions`, ask/batch failure receipts, docs.

## Context

On 2026-12-01, a file-edit, build, and test task dispatched to `ag` ended `denied_empty`. Four factors combined: the launcher omitted `--writable`, `agy` ran in `--mode plan`, headless shell commands lacked `permissions.allow` rules, and Windows `agy` runs commands in `cmd` rather than bash.

Verified baseline (`docs/adapters/ag.md`, `docs/permissions.md`, `peerhub/extensions/adapters/ag.py`):

- `AgSpec._turn_options` passes `--mode plan` without `--writable` and `--mode accept-edits` with `--writable` (`R-ag-read-only-plan-mode`).
- Plan mode is a provider policy (`read_only_isolation = "provider_policy"`), not an OS sandbox (#140, #512).
- `accept-edits` approves workspace file edits only; it does not approve shell commands.
- Headless `agy` auto-denies tools needing approval and can still exit 0 with empty `response` plus `denied_actions` (top-level on argv; `result.denied_actions` on stdin stream-json, #371).
- `trustedWorkspaces` and `permissions.allow`/`deny` in `~/.gemini/antigravity-cli/settings.json` are independent of `--writable`. PeerHub never edits CLI settings and never passes `--dangerously-skip-permissions` (#195).
- Per loop review 2026-12-03 (rank 15): start with a verified per-task capability entry, route unsupported drills to the lead or CI, and extend `peerhub diag permissions` only for reproducible gaps.

---

## 1. Capability Entry per Task

PeerHub keeps `--writable` as the sole write gate and does not introduce a second permissions registry. Each task declares its required capability in its brief card and CLI/manifest flags:

| Capability tier | Brief card declaration | PeerHub flags / manifest | `agy` CLI mode | Required `agy` settings |
|---|---|---|---|---|
| **Read-only** (default) | `GRANT: NONE`, `COMMANDS: NONE` | no `--writable` (batch: `"writable": false` or omitted) | `--mode plan` | `-w` under `trustedWorkspaces` (or inline packet, "no tools") |
| **Edit-only** | `GRANT: WRITE:<root,...>`, `COMMANDS: NONE` | `--writable --expect-paths <glob>...` (every turn, incl. sync & resume) | `--mode accept-edits` | `-w` under `trustedWorkspaces` (git worktree under trusted root works) |
| **Edit + Commands** | `GRANT: WRITE:<root,...>`, `COMMANDS: <exact forms>` | `--writable --expect-paths <glob>...` | `--mode accept-edits` | `-w` under `trustedWorkspaces` + narrow `permissions.allow` + `permissions.deny` |

Rules:

1. **No silent upgrade.** A read-only request never becomes `--mode accept-edits`—not from `--class implement`, brief prose, retry, or existing `settings.json` rules.
2. **Consistent turn binding.** Writable tasks pass `--writable` and `--expect-paths` on the T2/T3 sync turn ("no edits this turn") and every resumed turn so session binding stays intact (`docs/collaboration.md#sync-before-work`).
3. **No bypass flags.** `AgSpec` never emits `--dangerously-skip-permissions`.

---

## 2. Command Execution on Windows

### Host requirements (`~/.gemini/antigravity-cli/settings.json`)

- `agy` ignores `GEMINI_DIR` and reads `~/.gemini/antigravity-cli/settings.json`.
- `trustedWorkspaces` must contain `-w` or an ancestor folder (e.g. repository or worktree root).
- `permissions.allow` must use narrow `command(regex:...)` rules with `SAFE_CLASS` (`[^|;&<>$`()\r\n]`)—never `.*` or `command(*)`.
- `permissions.deny` must block git write/publish commands and destructive/network tools (`docs/permissions.md#ag-agy`).
- **Windows `cmd` syntax (#516):** `agy` executes commands via `cmd`, not bash. Bash-shebang wrappers on `PATH` exit 0 with no output, causing `agy` to fall back to another command that rules deny (`denied_empty`). Allow and brief only direct forms such as `python -m pytest <paths> -q -p no:cacheprovider` or `python <absolute script>`, with no `cd`, `&&`, `;`, `|`, redirection, or `cmd /c`.

### What `peerhub diag permissions` checks (reused, static-only)

Extend `_ag()` in `peerhub/extensions/diag_permissions.py` only for reproducible static gaps, keeping `R-diag-permissions` and `R-permissions-fixes` (never runs a provider, never edits files, every finding has a fix):

- **Already covered:** unreadable `settings.json`, workspace outside `trustedWorkspaces`, chainable `command(regex:...)` rules, unrooted file-reader rules, missing `READER_DOTDOT_DENY`.
- **Add in 0.30.4:**
  1. Broad non-regex wildcard `command(*)` (currently skipped by the `command(regex:...)` matcher in `diag_permissions.py`).
  2. Windows shell-wrapper allow rules matching `cmd /c`, `bash`, or `sh` (flag with fix pointing to direct `python -m ...` / `python <abs-path>` forms).
  3. Any `command(...)` allow rule present without git-write/publish deny coverage (propose adding the documented git-write deny rule).

### Lead and CI boundary (unsupported drills)

- **Lead:** editing `settings.json`, running live negative permission checks (`docs/permissions.md#ag-agy`), all Git writes (stage/commit/merge/push), full-suite pytest (`python -m pytest -q -n 8`), multi-step shell pipelines (`&&`, redirection, env setup), and unlisted tools.
- **CI:** full Python/OS matrix (`R-platform-support`), wheel builds, release gates.
- **Route away from `ag`:** bash wrappers, interactive prompts, network commands, outside-workspace writes, and image reads (`docs/adapters/ag.md`).

---

## 3. Failure Reporting (No Bare `denied_empty`)

`denied_action_names()` (`peerhub/extensions/adapters/ag.py`) already extracts de-duplicated tool names from argv flat JSON and stdin stream-json `result.denied_actions`. Keep `denied_empty` as the machine cause (`R-reply-cause`) and preserve `R35` (tool names only; never leak paths or command arguments).

Add one provider-neutral hook on `ProviderSpec` (preserving `R-adapter-boundary`):

```python
def denied_action_hint(self, actions: Sequence[str], *, writable: bool) -> str | None:
    return None
```

`AgSpec.denied_action_hint(actions, writable=...)` returns a bounded next step:

- `writable=False`: `"ran read-only (--mode plan); re-run with --writable for edits, or check peerhub diag permissions"`.
- `writable=True` and any action matches a command/shell tool name (e.g. `run_command`, `shell`, `bash`, `terminal`): `"accept-edits does not approve shell commands; allow the exact command in agy settings.json or run it from the lead, then check peerhub diag permissions"`.
- `writable=True` and other actions (e.g. file read/write): `"verify -w is under trustedWorkspaces with peerhub diag permissions, or start a new stream with content inline"`.

Receipt formatting (ask text/JSON and batch row):

- **Text:** `denied_empty (denied: <tool1>, <tool2>; next: <hint>)`—never a bare `denied_empty` when `denied_actions` is non-empty.
- **JSON:** include `denied_actions: [...]` and `next_step: "<hint>"` alongside the existing cause field.
- Pass all rendered text through the shared cause sanitizer (`R-cause-own-record`).

---

## 4. Proposed Requirements and Pinning Tests

All pinning tests use fake `agy` stdout/stderr or synthetic `settings.json` fixtures (zero live calls).

| ID | Requirement | Proposed pinning tests |
|---|---|---|
| `R-ag-no-silent-writable-upgrade` | A read-only `ag` ask or batch task (no `--writable`) always passes `--mode plan` on both transports, including for `--class implement` and resumed turns; PeerHub never upgrades it to `--mode accept-edits` or passes `--dangerously-skip-permissions`. | `tests/communication/adapters/test_ag_workers.py::test_read_only_implement_class_stays_in_plan_mode_on_both_transports`, `tests/communication/adapters/test_ag_workers.py::test_ag_never_passes_dangerously_skip_permissions` |
| `R-ag-denied-action-receipt` | When `ag` exits 0 with empty `response` and `denied_actions` (argv or stream-json), the ask receipt and batch row report sanitized tool names only (no paths or args) and an adapter-supplied next step instead of bare `denied_empty`, distinguishing read-only from writable denials. Shared code calls `ProviderSpec.denied_action_hint` without naming a provider. | `tests/communication/adapters/test_ag_workers.py::test_denied_empty_read_only_receipt_names_tools_and_writable_hint`, `tests/communication/adapters/test_ag_workers.py::test_denied_empty_writable_command_receipt_names_tools_and_permissions_hint`, `tests/communication/adapters/test_ag_workers.py::test_denied_empty_receipt_never_leaks_paths_or_command_args` |
| `R-diag-permissions-ag-commands` | `diag permissions` flags `command(*)` wildcards, `cmd /c`/`bash`/`sh` wrapper allow rules, and command allowlists lacking git-write deny coverage in agy `settings.json`, proposes concrete fixes, and never runs a provider or edits files. | `tests/communication/unit/test_diag_permissions.py::test_ag_broad_command_wildcard_and_cmd_wrapper_are_flagged_with_fixes`, `tests/communication/unit/test_diag_permissions.py::test_ag_command_allowlist_without_git_write_deny_is_flagged` |

---

## 5. Cut Lines and Open Questions

### Ships in 0.30.4 (minimal, reproducible)

- Per-task capability table and Windows `cmd` / lead-CI boundary in `docs/adapters/ag.md`, `docs/permissions.md`, and `docs/collaboration.md`.
- `ProviderSpec.denied_action_hint` + `AgSpec` implementation + ask/batch receipt formatting for `denied_empty`.
- Three static `_ag()` checks and fixes in `peerhub/extensions/diag_permissions.py`.
- Fake-agy unit/e2e tests and the three `docs/requirements.md` rows above.

### Waits for a sanitized `agy` transcript sample (#504/#516)

- Pinning exact vendor tool names emitted in `result.denied_actions` for plan-mode edit denial vs. writable shell denial.
- Detecting silent zero-output bash-shebang wrapper failures from `step_update` events before a fallback denial.
- Any `--sandbox` interaction with writable `ag` command execution (`sandbox_writable` probe evidence).
- Optional pre-launch `ask --writable` warning for untrusted `-w` paths (defer until Windows worktree path normalization is verified on live transcripts).

### Open questions for the owner

1. **Pre-launch check:** Should `ask ag --writable` stay zero-overhead (relying on `peerhub diag permissions` beforehand), or emit a non-blocking stderr warning if `-w` is outside `trustedWorkspaces`?
2. **Missing git-write deny severity:** When `settings.json` has `command(...)` allow rules without git-write/publish deny coverage, should `diag permissions` report `WARN` or an advisory note?
3. **Brief card `COMMANDS:` line:** Should `COMMANDS: NONE | <allowlisted commands>` be added to the `docs/collaboration.md` brief card template (affecting `R-sync-template-doc`), or live only in `docs/adapters/ag.md`?
4. **Sanitized transcripts (#504/#516):** Can the owner provide one sanitized `stream-json` transcript each for a plan-mode edit denial and a writable command denial on Windows so tool-name classification is pinned to exact vendor strings?
