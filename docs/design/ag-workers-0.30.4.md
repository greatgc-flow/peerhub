# Design: Reliable, Explicitly Authorized `ag` Workers (0.30.4, #537)

**Status:** Design for TDD (round 1 revised) | **Target:** 0.30.4 | **Scope:** `ag.py`, `diag_permissions.py`, `recovery_render.py`, `ask_cmd.py`, docs.

## Context

On 2026-12-01, an edit/build/test task sent to `ag` ended `denied_empty`: `--writable` was omitted (`--mode plan`), shell commands lacked `permissions.allow` rules, and Windows `agy` runs `cmd`, not bash.

Verified baseline (`ag.py`, `ask.py`, `ask_cmd.py`, `recovery_render.py`, `batch.py`):

- `AgSpec._turn_options` passes `--mode plan` (default) and `--mode accept-edits` (`--writable`, `R-ag-read-only-plan-mode`). Plan mode is a provider policy, not an OS sandbox (#140, #512).
- `accept-edits` approves workspace edits only, not shell commands. PeerHub never edits CLI settings or passes `--dangerously-skip-permissions` (#195).
- Headless `agy` can exit 0 with empty `response` + `denied_actions` (`ask.py:170-182` -> `status = "denied_empty"`; `batch.py:327-328` -> `UNVERIFIED`).
- `ask_cmd.py:414-421` and `recovery_render.py:69-79` already wire `ag_command_denied` (`"command"`) and `ag_read_denied` (`"read_file"`) into `guidance`.

## 1. Capability Entry per Task

Keep `--writable` as the sole write gate (no second permissions registry). Writable `ag` work is scoped to direct `peerhub ask` in 0.30.4 (`batch` cannot carry `--expect-paths`). Keep `COMMANDS:` in `docs/adapters/ag.md` only.

| Tier | Brief (`docs/adapters/ag.md`) | PeerHub flags | `agy` mode | Host `settings.json` |
|---|---|---|---|---|
| **Read-only** (default) | `GRANT: NONE`, `COMMANDS: NONE` | no `--writable` | `--mode plan` | `-w` under `trustedWorkspaces` (or inline, "no tools") |
| **Edit-only** | `GRANT: WRITE:<root,...>`, `COMMANDS: NONE` | `--writable --expect-paths <glob>...` (every turn, incl. sync/resume) | `--mode accept-edits` | `-w` under `trustedWorkspaces` |
| **Edit + Commands** | `GRANT: WRITE:<root,...>`, `COMMANDS: <exact forms>` | `--writable --expect-paths <glob>...` | `--mode accept-edits` | `trustedWorkspaces` + narrow `permissions.allow` + `permissions.deny` |

- **No silent upgrade:** Read-only asks never become `--mode accept-edits` (not from `--class implement`, prose, retry, or `settings.json`).
- **Prose refusals stay `delivered`:** A non-empty reply (e.g. `"I can't edit"`) stays `delivered`; the caller judges completion.
- **Consistent binding:** Writable tasks pass `--writable` and `--expect-paths` on the sync turn ("no edits this turn") and every resumed turn.

## 2. Command Execution on Windows

- **Settings (`~/.gemini/antigravity-cli/settings.json`; ignores `GEMINI_DIR`):** `trustedWorkspaces` covers `-w`; `permissions.allow` uses narrow `command(regex:...)` with `SAFE_CLASS` (`[^|;&<>$`()\r\n]`); `permissions.deny` blocks git writes and destructive/network tools (`docs/permissions.md#ag-agy`).
- **Windows `cmd` (#516):** `agy` runs `cmd`, not bash. Bash-shebang wrappers on `PATH` exit 0 with no output, triggering a denied fallback (`denied_empty`). Allow/brief direct `python -m pytest <paths> -q -p no:cacheprovider` or `python <absolute script>` only; forbid `cd`, `&&`, `;`, `|`, redirection, and `cmd /c`.
- **`peerhub diag permissions` (`diag_permissions.py`):** Run from the actual `-w` folder. `OK` verifies rule safety and workspace trust only—it does **not** prove approval for a given command. Add two static checks (with fixes, zero provider calls):
  1. Broad `command(*)` wildcard (skipped by `command(regex:...)` at `diag_permissions.py:77`).
  2. Windows shell-wrapper allow rules anchored on the command word (`^(?:cmd\s+/c|bash|sh)\b`, never a substring match on `sh`/`bash`).
- **Lead / CI boundary:** Lead owns `settings.json` edits, live negative checks, Git writes, full-suite pytest (`-n 8`), shell pipelines, and unlisted tools. CI owns the Python/OS matrix (`R-platform-support`), builds, and release gates. Route bash wrappers, network/interactive commands, outside-workspace writes, and image reads away from `ag`.

## 3. Failure Reporting (Reuse `guidance`)

Do not add `ProviderSpec.denied_action_hint` or JSON `next_step`. Reuse `ask_denied_empty`, `ag_command_denied`, `ag_read_denied`, and `guidance` (`ask_cmd.py:414-421`, `recovery_render.py:69-79`). Drop any `writable` branch in `recovery_render.py` so replay and batch never depend on an unstored `writable` flag.

- **Sanitize tool names (`ag.py`):** Validate each `denied_actions` entry in `denied_action_names()` against `^[A-Za-z_][A-Za-z0-9_.-]{0,63}$` before storing/rendering; map others to `<other>` (de-duplicated).
- **Empty reply + `denied_actions` (`denied_empty`):**
  - Match vendor names `command` and `read_file`. Unfamiliar names (incl. `<other>`) get neutral `ask_denied_empty` guidance naming observed denials—never the workspace-trust hint.
  - `ag_command_denied` guidance states: `command` was denied; `accept-edits` does not approve shell commands (allow the exact command in `settings.json` or run from lead; run `diag permissions` from `-w`); **edits may already be on disk**—check `git status` or `--expect-paths`. Batch status stays `UNVERIFIED`.
  - Base `ask_denied_empty` guidance reports `--mode plan` and observed denials; re-run with `--writable` **only if the brief explicitly authorizes edits**, and add a `command(regex:...)` allow rule if commands are also needed.
- **Non-empty reply + `denied_actions`:** Status stays `delivered`/`recovered_terminal` (caller judges completion). JSON already carries `denied_actions`; text receipt prints one line naming the sanitized denied tools.

## 4. Requirements and Pinning Tests

All tests use fake `agy` output or synthetic `settings.json` fixtures (zero live calls).

| ID | Change / Requirement | Pinning tests |
|---|---|---|
| `R-ag-read-only-plan-mode` *(extend)* | `--class implement` without `--writable` stays `--mode plan` on both transports; never passes `--dangerously-skip-permissions`; prose "I can't edit" stays `delivered`. | `tests/communication/adapters/test_ag_workers.py::test_read_only_implement_class_stays_in_plan_mode_on_both_transports`, `test_ag_never_passes_dangerously_skip_permissions`, `test_prose_refusal_stays_delivered` |
| `R-ag-denied-action-receipt` *(new)* | `denied_actions` validated as bounded identifiers (`<other>` fallback) on both transports; `denied_empty` guidance handles `command` (incl. edits-on-disk note and `UNVERIFIED` batch), `read_file`, and neutral fallback without unstored `writable`; non-empty replies with `denied_actions` stay `delivered` with one text line naming denied tools. | `tests/communication/adapters/test_ag_workers.py::test_denied_action_names_sanitize_malformed_strings_on_both_transports`, `test_writable_command_denied_empty_names_command_and_edits_on_disk_note`, `test_unknown_denied_action_uses_neutral_guidance_not_workspace_trust`, `test_non_empty_reply_with_denied_actions_stays_delivered_with_one_text_line` |
| `R-diag-permissions-ag-commands` *(new)* | `diag permissions` flags `command(*)` and command-word-anchored `cmd /c`/`bash`/`sh` allow rules (not substring matches) with fixes; never runs a provider or edits files. | `tests/communication/unit/test_diag_permissions.py::test_ag_command_wildcard_and_anchored_shell_wrapper_are_flagged_with_fixes` |

## 5. Cut Lines and Open Questions

- **0.30.4 cut:** Direct-ask capability table + Windows `cmd`/lead-CI docs (`COMMANDS:` in `docs/adapters/ag.md` only); tool-name sanitization (`ag.py`); extended `ask_denied_empty` `guidance` (`recovery_render.py`) + non-empty denial line (`ask_cmd.py`); two static `_ag()` checks (`diag_permissions.py`); fake-agy tests and pins above.
- **Waits for sanitized transcripts (#504/#516):** Exact vendor tool names beyond `command`/`read_file`; silent zero-output bash-wrapper detection in `step_update`; `sandbox_writable` command interaction; optional pre-launch untrusted-`-w` warning.
- **Open questions:**
  1. Should `ask ag --writable` stay zero-overhead (relying on `diag permissions` from `-w`), or warn on stderr if `-w` is outside `trustedWorkspaces`?
  2. Can the owner supply sanitized `stream-json` transcripts (#504/#516) for plan-mode edit denial and writable command denial on Windows?
