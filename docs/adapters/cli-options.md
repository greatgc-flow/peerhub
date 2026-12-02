# Provider CLI options inventory

Captured **2026-12-03** against `claude 2.1.334`, `codex-cli 0.173.0`, `agy 1.5.22` and PeerHub `0.30.2`.
**Evidence tags:** `help` = captured `--help` / subcommand help; `bin` = binary string only (not proof of behaviour); `code` = `peerhub/extensions/adapters/*.py` line.
**Verdicts:** **ADOPT** (safe, clear gain, per launch only) · **TEST FIRST** (one deciding check) · **OWNER CHOICE** (trade-off in §2) · **SKIP** (why).

---

## 1. Per-CLI MECE Inventory

### 1.1 Claude Code (`claude` 2.1.334)

| Category | Option | What it does (evidence) | PeerHub today | Verdict |
|---|---|---|---|---|
| **Model & effort** | `--model`, `--effort` | Select model alias/ID and effort `low..max` (`help`) | Used (`code`: `cc.py:68-71`) | Keep |
| | `--fallback-model` | Comma list of fallback models when main is busy (`help`) | Not used | **OWNER CHOICE** (§2.4) |
| | `--betas` | API beta headers, API-key users only (`help`) | Not used | **SKIP** (subscription default) |
| | Env `CLAUDE_CODE_DISABLE_THINKING`, `_DISABLE_1M_CONTEXT`, `_DISABLE_ADAPTIVE_THINKING`, `_DISABLE_FAST_MODE`, `_EFFORT_LEVEL`, `_SUBAGENT_MODEL`, `MAX_THINKING_TOKENS` | Model/thinking overrides (`bin`) | Not used | **SKIP** (profiles own model/effort) |
| **Permissions & sandbox** | `--permission-mode` | `acceptEdits`, `auto`, `bypassPermissions`, `manual`, `dontAsk`, `plan` (`help`) | Used: `acceptEdits` when writable (`code`: `cc.py:72-73`) | Keep |
| | `--permission-prompts <host\|none>` | With `-p`, `none` auto-denies anything that would prompt (`help`) | Not used | **TEST FIRST**: verify `permission_denials` still populates and exits immediately |
| | `--restricted` | Removes Bash/PowerShell/WebFetch, ignores user/project/local settings, confines file tools to workspace+`--add-dir`, refuses bypass (`help`) | Not used | **OWNER CHOICE** (§2.2) |
| | `--tools <list\|""\|default>` | Restrict built-in tool set (`help`) | Not used | **OWNER CHOICE** (§2.2) |
| | `--allowedTools` / `--disallowedTools` (`--allowed-tools`, `--disallowed-tools`) | Per-launch allow/deny tool rules (`help`) | Not used | **TEST FIRST**: test `--allowedTools "Bash(cd:*)"` on `cd <ws> && git status` vs risk of `cd` outside ws |
| | `--dangerously-skip-permissions`, `--allow-dangerously-skip-permissions`; subcmd `auto-mode` | Bypass checks / manage user auto-mode rules (`help`) | Not used / N/A | **SKIP** (unsafe / global config) |
| **Session & resume** | `-r, --resume` | Resume session by UUID/name (`help`) | Used (`code`: `cc.py:35,66-67`) | Keep |
| | Env `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` | Removes `run_in_background` from Bash (`bin`, `cc.md:15`) | Used (`code`: `cc.py:40`) | Keep |
| | `--no-session-persistence` | Skip writing session to disk (`-p` only; `help`) | Not used | **OWNER CHOICE** (§2.5) |
| | `-c/--continue`, `--fork-session`, `--from-pr`, `--session-id`, `-n/--name`, `--teleport`; `--bg/--background`; subcmds `agents`, `attach`, `logs`, `respawn`, `rm`, `stop\|kill`, `purge` | Implicit/interactive/background session lifecycle (`help`) | Not used / N/A | **SKIP** (PeerHub owns explicit UUIDs & foreground proc) |
| | `--cloud`, `--environment`, `--desktop`, `--remote-control`, `--remote-control-session-name-prefix`, `--tmux`; subcmd `ultrareview` | Cloud/GUI/remote/tmux sessions (`help`) | N/A | **SKIP** (interactive/cloud) |
| **Output & format** | `-p/--print`, `--output-format`, `--verbose` | Headless pipe mode + `stream-json` (`help`) | Used (`code`: `cc.py:65`) | Keep |
| | `--input-format`, `--replay-user-messages`, `--json-schema`, `--include-partial-messages`, `--include-hook-events`, `--forward-subagent-text`, `--prompt-suggestions`, `--ax-screen-reader`, `--brief`, `-d/--debug`, `--debug-file` | Streaming stdin, schema, extra stream events, TUI/debug (`help`) | Not used | **SKIP** (extra stdout/truncation risk or TUI-only) |
| **Context & tools** | `--strict-mcp-config`, `--disable-slash-commands`, `--append-system-prompt`, env `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` | Block inherited MCPs, disable skills/commands, append `HEADLESS_NOTE`, block auto-memory (`help`, `bin`, `cc.md:15`) | Used (`code`: `cc.py:40-41,74`) | Keep |
| | `--no-chrome` (`--chrome`) | Turn off Chrome integration per launch (`help`) | Not used | **ADOPT** (safe, zero risk headless) |
| | `--setting-sources <user,project,local>` | Choose which settings scopes load (`help`) | Not used | **OWNER CHOICE** (§2.1) |
| | `--exclude-dynamic-system-prompt-sections` | Move cwd/env/memory/git status to 1st user msg for cross-worktree cache reuse (`help`) | Not used | **TEST FIRST**: 2 fresh asks in different worktrees; compare `cache_creation_input_tokens` |
| | `--system-prompt-snapshot <on\|off>` | `off` re-renders `--append-system-prompt` on resume instead of reusing snapshot (`help`) | Not used | **TEST FIRST**: resume pre-note session; verify new `HEADLESS_NOTE` reaches model & measure cache hit |
| | `--settings <file-or-json>` | Per-launch settings overlay (`help`) | Not used | **TEST FIRST**: verify per-launch JSON overrides user settings without global writes |
| | Env `CLAUDE_CODE_DISABLE_CLAUDE_MDS` | Skip `CLAUDE.md` auto-load (`bin`) | Not used | **OWNER CHOICE** (§2.3) |
| | Env `DISABLE_PLUGIN_AUTOLOAD`, `CLAUDE_CODE_DISABLE_FILE_CHECKPOINTING`, `CLAUDE_CODE_DISABLE_BUNDLED_SKILLS`, `CLAUDE_CODE_SKIP_PROMPT_HISTORY` | Skip plugin autoload, file checkpoints, bundled skills, prompt history (`bin`) | Not used | **TEST FIRST**: verify `init` event & startup time with each |
| | `--bare`, `--safe-mode` | Minimal/safe mode; `--bare` drops OAuth/keychain, both drop hooks (`help`) | Not used | **SKIP** (breaks subscription auth & #514 hooks) |
| | `--system-prompt`, `--agent`, `--agents`, `--mcp-config`, `--plugin-dir`, `--plugin-url`, `--ide`, `--file`; subcmds `mcp`, `plugin\|plugins` | Full prompt replace, custom agents, MCP/plugin/IDE/cloud files (`help`) | Not used / N/A | **SKIP** (unused by peers / global config) |
| **Workspace** | `--add-dir` | Extra accessible dirs (`help`) | Not used (`code`: `cli_runtime.py:64-65`) | **OWNER CHOICE** (§2.8) |
| | `-w, --worktree` | Create git worktree (`help`) | Not used | **SKIP** (PeerHub/lead manages worktrees) |
| **Network, updates, telemetry** | Env `DISABLE_AUTOUPDATER=1` | Disable self-update (`bin`, `cc.md:14`) | Used (`code`: `cc.py:39`) | Keep |
| | Env `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` (or `DISABLE_TELEMETRY=1`, `DISABLE_ERROR_REPORTING=1`) | Disable telemetry, error reporting, update traffic (`bin`) | Not used | **TEST FIRST**: compare `init` tools/model with & without (check if feature flags freeze) |
| | Subcmds `update\|upgrade`, `install`, `gateway`, `doctor`, `import` | Maintenance/enterprise (`help`) | N/A | **SKIP** (human-only) |
| **Limits & timeouts** | `--max-budget-usd` | API dollar cap (`-p` only; `help`) | Not used | **OWNER CHOICE** (§2.4) |
| | `--autocompact`; env `CLAUDE_CODE_MAX_TURNS`, `_MAX_OUTPUT_TOKENS`, `_MAX_RETRIES`, `BASH_DEFAULT_TIMEOUT_MS` | Compaction window (`help`); turn/token/retry caps (`bin`) | Not used | **SKIP** (PeerHub tracks `HEAVY` & timeouts); `MAX_TURNS` **TEST FIRST** if runaway turns occur |
| **Auth & accounts** | Env `CLAUDE_CONFIG_DIR`; subcmds `auth`, `setup-token` | Config/auth root (`permissions.md:32`, `help`) | Used for account isolation (`code`: `cli_runtime.py:131-138`) | Keep env; **SKIP** subcmds |
| **Other** | `-v/--version`, `-h/--help` | Discovery probes (`help`) | Used (`code`: `cli_runtime.py:199-219`, `common.py:424`) | Keep |

---

### 1.2 Codex CLI (`codex` 0.173.0)

| Category | Option | What it does (evidence) | PeerHub today | Verdict |
|---|---|---|---|---|
| **Model & effort** | `-m/--model`, `-c model_reasoning_effort=...`, subcmd `debug models` | Model, reasoning effort, model catalog (`help`) | Used (`code`: `cx.py:31,72-75`) | Keep |
| | `--oss`, `--local-provider`, `--cyber-access-program`; `debug app-server\|prompt-input` | Local OSS provider, experimental program, debug (`help`) | Not used | **SKIP** (unused) |
| **Permissions & sandbox** | `-s/--sandbox`, `-c sandbox_mode=...` | OS sandbox (`read-only`, `workspace-write`, `danger-full-access`; `help`) | Used (`code`: `cx.py:68-71`) | Keep |
| | `-c sandbox_workspace_write.network_access=false` | Block network in writable sandbox per launch (`permissions.md:50-51`) | Global `config.toml` only | **ADOPT** on writable asks (enforces baseline per launch) |
| | `-a/--ask-for-approval`, `--approve-for-me`, `--dangerously-bypass-approvals-and-sandbox`, `--dangerously-bypass-hook-trust`, `--trust`, `--ignore-rules`; subcmd `sandbox` | Approval/bypass flags, persistent project trust, skip `.rules`, standalone sandbox (`help`) | Not used / N/A | **SKIP** (`--trust` writes disk; others unsafe or interactive) |
| **Session & resume** | `exec` (`e`), `exec resume <ID>` | Headless execution and native resume (`help`) | Used (`code`: `cx.py:69,71`) | Keep |
| | `--ephemeral` (`exec`) | Do not persist session files (`help`) | Not used | **OWNER CHOICE** (§2.5) |
| | `exec fork\|review`, `--thread-source`; top-level `review`, `resume`, `fork`, `agents`, `queue`, `archive`, `unarchive`, `delete`, `apply`, `migrate-rollouts`, `migrate-nfs-db` | Fork/review/TUI session management & DB maintenance (`help`) | Not used / N/A | **SKIP** (PeerHub drives `exec` & owns streams) |
| **Output & format** | `--json` (`exec`) | JSONL events on stdout (`help`) | Used (`code`: `cx.py:76`) | Keep |
| | `-c hide_agent_reasoning=true`, `-c model_reasoning_summary="none"` | Suppress reasoning items on stdout (`bin`, `r1.out:85`) | Not used | **TEST FIRST**: verify reasoning items vanish while `agent_message` is unchanged (cuts truncation) |
| | `--color`, `-o/--output-last-message`, `--output-schema`, `--no-alt-screen` | ANSI color, file output, schema, TUI (`help`) | Not used | **SKIP** (`--json` parses stdout) |
| **Context & tools** | `-c/--config`, `--disable <FEATURE>` (`apps`, `plugins`, `browser_use`, `computer_use`, `image_generation`, `tool_suggest`) | Per-launch TOML override & feature disables — cut input tokens 28% (`help`, `cx.md:15`) | Used (`code`: `cx.py:33-41,69,75`) | Keep |
| | `--disable daemon_auto_start --disable daemon_updates` | Stop shared background daemon start/update (`bin`, `r1.out:83`) | Not used | **TEST FIRST**: run 1 `exec` and check no `codex` daemon stays resident (RAM & WinError 32) |
| | `-c features.skip_host_skill_discovery=true`, `-c features.omit_skill_descriptions=true` | Skip host skill scan / shrink skill prompt (`r1.out:38-39`, under dev) | Not used | **TEST FIRST**: check input token delta & whether repo skills still resolve |
| | `--enable`, `--no-daemon` (top-level only), `--search`, `-i/--image`, `-p/--profile`, `--ignore-user-config`, `--strict-config`; subcmds `mcp`, `plugin`, `features` | Feature enable, TUI flags, images, profiles, skip/strict TOML, global config cmds (`help`) | Not used / N/A | **SKIP** (`--ignore-user-config` drops sandbox/trust; `mcp_lazy_stdio_startup` already on) |
| **Workspace** | `--skip-git-repo-check`, `--add-dir` / `-c sandbox_workspace_write.writable_roots=...` | Non-git cwd & extra writable roots (`help`) | Used (`code`: `cx.py:69,71`, `cli_runtime.py:344-347`) | Keep |
| | `-C/--cd`, `--worktree` | Working root / managed worktree (`help`) | Not used | **SKIP** (`BoundedProcess` sets `cwd`; lead manages worktrees) |
| **Network, updates, telemetry** | `-c check_for_update_on_startup=false` | Disable startup update check (`bin`, `cx.md:14`) | Used (`code`: `cx.py:33`) | Keep |
| | `-c analytics.enabled=false` | Opt out of Codex analytics per launch (`help`: `cx-sub.txt:399`) | Not used | **ADOPT** (in `launch_args`) |
| | `--disable unbounded_connection_retries` | Bound stream reconnect attempts (`r1.out:86`) | Not used | **OWNER CHOICE** (§2.6) |
| | `--remote`, `--remote-auth-token-env`; subcmds `update`, `doctor`, `app`, `app-server`, `remote-control`, `cloud`, `exec-server`, `completion` | Remote servers, desktop app, cloud, maintenance (`help`) | N/A | **SKIP** (interactive/daemon/cloud) |
| **Limits & timeouts** | Keys `tool_output_token_limit`, `features.token_budget`, `features.rollout_budget` | Internal budget/truncation keys (`bin`) | Not used | **SKIP** (unverified; PeerHub enforces wall/silence timeouts) |
| **Auth & accounts** | Env `CODEX_HOME`; subcmds `login`, `logout` | Auth/config dir (`permissions.md:46`, `help`) | Used for account isolation (`code`: `cli_runtime.py:131-138`) | Keep env; **SKIP** subcmds |
| **Other** | `-V/--version`, `-h/--help`, subcmd `help` | Discovery probes (`help`) | Used (`code`: `cli_runtime.py:199-219`, `common.py:424`) | Keep |

---

### 1.3 Antigravity (`agy` 1.5.22)

| Category | Option | What it does (evidence) | PeerHub today | Verdict |
|---|---|---|---|---|
| **Model & effort** | `--model`, `--effort`, subcmd `models` | Model slug, reasoning effort `low..max`, catalog (`help`) | Used (`code`: `ag.py:47,80-83,94-97`) | Keep |
| | Env `AGY_CLI_MODEL_MAX_OUTPUT_TOKENS`, `AGY_CLI_AUTO_COMPACT_OVERRIDE` | Output/compact overrides (`bin`) | Not used | **SKIP** (unverified) |
| **Permissions & sandbox** | `--mode <accept-edits\|auto\|plan>` | `plan` (read-only) vs `accept-edits` (writable) (`help`) | Used (`code`: `ag.py:18-19,84,98`) | Keep |
| | `--sandbox` | Run in sandbox with terminal restrictions (`help`) | Not used | **OWNER CHOICE** (§2.7) |
| | `--settings <json\|path>` | Session-only `settings.json` overrides, never saved (`help`) | Not used | **TEST FIRST**: pass `permissions.allow` & check `denied_actions`, plus test if MCP can be disabled |
| | `--dangerously-skip-permissions` | Auto-approve all tools (`help`) | Not used | **SKIP** (forbidden, `ag.md:115`) |
| **Session & resume** | `--conversation` (`-r`, `--resume`) | Resume conversation by ID (`help`) | Used (`code`: `ag.py:46,85-86,99-100`) | Keep |
| | `-c/--continue`, `-i/--prompt-interactive`, `--remote-agent`, `--remote-control`; subcmds `conversations`, `remote-control` | Implicit/interactive/remote sessions (`help`) | Not used / N/A | **SKIP** (PeerHub binds explicit IDs) |
| **Output & format** | `-p/--print` (`--prompt`), `--input-format`, `--output-format` | Headless print mode + `stream-json` / `json` (`help`) | Used (`code`: `ag.py:79,93,101`) | Keep |
| | `--json-schema`, `--log-file`; env `AGY_CLI_HIDE_LOGO`, `_NONINTERACTIVE_HEADLESS`, `_THEME` | Schema, log path (`model_ping` uses `--log-file`, `ag.md:31`), TUI/unverified (`help`, `bin`) | Not used in `ag.py` | **SKIP** |
| **Context & tools** | `--disable-slash-commands` | Disable slash/skill expansion in print mode (`help`) | Used (`code`: `ag.py:50,79,93`) | Keep |
| | `--agent`; subcmds `agent`, `agents`, `mcp`, `plugin\|plugins` | Agent listing & global MCP/plugin management (`help`) | Not used / N/A | **SKIP** (global config writes; test `--settings` for per-launch MCP) |
| **Workspace** | `--add-dir` | Add workspace directory (repeatable; `help`) | Not used (`code`: `cli_runtime.py:64-65`) | **OWNER CHOICE** (§2.8) |
| | `--project`, `--new-project` | Project ID/name grouping (`help`) | Not used | **SKIP** (remote/UI grouping) |
| **Network, updates, telemetry** | Env `AGY_CLI_DISABLE_AUTO_UPDATE=1` | Disable self-update (`bin`, `ag.md:14`) | Used (`code`: `ag.py:49`) | Keep; **TEST FIRST**: time `agy --version` under load with/without it |
| | Subcmds `acp` (incl. `--disable-telemetry`, `--include-default-customizations`, etc.), `update`, `install`, `changelog`, `mic-serve` | ACP stdio server & human maintenance (`help`) | N/A | **SKIP** (`--disable-telemetry` is `acp`-only; check if `--settings` supports telemetry off) |
| **Limits & timeouts** | `--print-timeout <dur>` | Print-mode time limit, `0s` = none (`help`) | Not used | **TEST FIRST**: pass short timeout; verify validated terminal `result` (`CANCELED`/`INTERRUPTED`) vs uncertain kill |
| **Auth & accounts** | Subcmd `usage` (`--json`, `--output-format`); env `AGY_ACCOUNT`, `AGY_CLI_FORCE_FILE_TOKEN_STORAGE` | Quota read (`help`); keyring/account overrides (`bin`) | `usage` used by quota observer; no account isolation (`code`: `cli_runtime.py:70-71`) | Keep `usage`; **SKIP** env unless multi-account `ag` is requested |
| **Other** | `-v/--version`, `-h/--help`, subcmd `help`; PeerHub env `PEERHUB_AG_TRANSPORT=argv` | Discovery & transport fallback (`help`, `code`: `ag_transport.py:12,44,100`) | Used | Keep |

---

## 2. Owner Choices

1. **Claude `--setting-sources project,local`** (`help`: `cc-help.txt:228`)
   - *Options:* (A) keep default `user,project,local`; (B) pass `--setting-sources project,local` on every `cc` ask.
   - *Recommendation:* **(B)** after 1 check (`git status` allowed, `git push` denied).
   - *Cost:* (A) "read-only" `cc` peers inherit the lead's user-level push/merge allows, user hooks and user plugins; (B) any peer relying on user-level allow rules breaks (documented read/test rules are already project-local, `cc.md:74`).
2. **Claude `--restricted` / `--tools` for read-only non-test lanes** (`help`: `cc-help.txt:195,257`)
   - *Options:* (A) keep default `-p` deny-by-default; (B) pass `--restricted` (or `--tools Read,Glob,Grep` / `""` for votes) on non-test read-only asks.
   - *Recommendation:* **(B)** for pure review/vote lanes; keep **(A)** when reviewers run `pytest`/`git`.
   - *Cost:* (A) policy-only, file tools not confined to workspace; (B) strips shell and ignores project/local settings, so PeerHub needs a lane/capability distinction between "read files only" and "run read/test commands".
3. **Claude `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`** (`bin`: `claude-env.txt:328`)
   - *Options:* (A) keep auto-loading `CLAUDE.md` & `CLAUDE.local.md`; (B) disable via `turn_env` (after testing).
   - *Recommendation:* **Test then (B)** if lane prompts carry needed repo rules.
   - *Cost:* (A) every `cc` peer spends tokens on lead-only `CLAUDE.md` / `CLAUDE.local.md`; (B) also drops `@AGENTS.md` import.
4. **Claude `--fallback-model` & `--max-budget-usd`** (`help`: `cc-help.txt:96,131`)
   - *Options:* (A) omit both; (B) pass `--fallback-model` on busy errors and/or `--max-budget-usd` on API-key seats.
   - *Recommendation:* **(A)** for `--fallback-model`; **(B)** for `--max-budget-usd` only on API-key accounts.
   - *Cost:* (A) busy main model fails the ask cleanly; (B) silent fallback breaks profile/pool attribution; tight budget caps cut long tasks short.
5. **Non-resumable one-shot / vote persistence (`cc --no-session-persistence`, `cx --ephemeral`)** (`help`: `cc-help.txt:144`, `cx-sub.txt:141`)
   - *Options:* (A) persist all sessions (current); (B) pass these flags on explicitly non-resumable lanes (e.g. votes).
   - *Recommendation:* **(B)** for votes only; keep **(A)** for standard streams.
   - *Cost:* (A) leaves unused session files on disk; (B) makes native resume impossible if a follow-up is wanted later.
6. **Codex `--disable unbounded_connection_retries`** (`r1.out:86`, `code`: `cx.py:11-13`)
   - *Options:* (A) keep unbounded retries (PeerHub silence timeout kills); (B) disable unbounded retries (after testing).
   - *Recommendation:* **Test then (B)** for faster failure with a clear reconnect cause.
   - *Cost:* (A) hangs until silence timeout; (B) more early failures on transiently flaky networks.
7. **Antigravity `--sandbox`** (`help`: `ag-help.txt:29`)
   - *Options:* (A) keep `--mode plan|accept-edits` without `--sandbox`; (B) add `--sandbox` to `ag` asks (after Windows check).
   - *Recommendation:* **Test then (B)** on read-only asks first; test writable separately.
   - *Cost:* (A) `ag` remains policy-only (`ag.md:47`); (B) terminal restrictions may break allowed Windows `pytest`/`git` commands.
8. **Cross-provider `--add-dir` (`cc`, `ag`)** (`help`: `cc-help.txt:11`, `ag-help.txt:3`; `code`: `cli_runtime.py:64-65`)
   - *Options:* (A) keep `--add-dir` restricted to writable `cx`; (B) wire `--add-dir` for `cc` and `ag` too.
   - *Recommendation:* **(A)** until a concrete `cc`/`ag` multi-root lane needs it.
   - *Cost:* (A) provider asymmetry; (B) widens file access on policy-only adapters.

---

## 3. Adopt Now (per-launch only, in owning adapter, no global config writes)

- **`peerhub/extensions/adapters/cc.py` (`CcSpec.turn_args`)**
  - Add `"--no-chrome"` (`help`: `cc-help.txt:143`) alongside `"--strict-mcp-config"` and `"--disable-slash-commands"` (`cc.py:41`). Prevents Chrome integration startup on headless peers.
- **`peerhub/extensions/adapters/cx.py` (`CxSpec.launch_args` and `CxSpec.argv`)**
  - Add `"-c", "analytics.enabled=false"` to `CxSpec.launch_args` (`cx.py:33`; `help`: `cx-sub.txt:399`). Disables analytics per launch on asks and probes.
  - When `writable=True`, append `"-c", "sandbox_workspace_write.network_access=false"` in `CxSpec.argv` (`cx.py:68-71`; documented baseline in `permissions.md:50-51`). Enforces no-network per launch instead of relying on `~/.codex/config.toml`.
- **`peerhub/extensions/adapters/ag.py`**
  - No new unverified flags to adopt now (`AGY_CLI_DISABLE_AUTO_UPDATE=1` and `--disable-slash-commands` are already in `ag.py:49-50`). Run the **TEST FIRST** checks for `--settings`, `--print-timeout`, and `agy --version` timing next.

## 4. Owner decisions (2026-12-03)

The packaged table is `[launch_options.<peer>]` in `model-defaults.toml`. Each row below names its key and default.
The equivalents column refers to the captured inventory. An existing related mode is listed with the difference
that matters for peer asks.

| Named option | Default | Scope and provider switch | Equivalents |
|---|---|---|---|
| `cc.no_chrome` | on | Model turns use `--no-chrome`. | cx already disables `browser_use`; ag has no equivalent. |
| `cx.disable_analytics` | on | Asks and probes pass `-c analytics.enabled=false`. | cc has separate telemetry settings; ag's `acp --disable-telemetry` is ACP-only, with no ask equivalent. |
| `cx.disable_workspace_network` | on | Writable asks pass `-c sandbox_workspace_write.network_access=false`. | cc and ag have no equivalent network switch in the inventory. |
| `cc.setting_sources` | probe | Model turns use `--setting-sources project,local` when restricted mode is inactive. | cx `--ignore-user-config` is broader and is skipped per §1.2. ag has no equivalent. |
| `cc.restricted` | probe | Eligible read-only asks use `--restricted` (rule below). | cx `-s read-only` and ag `--mode plan` are already used for read-only asks. Neither is a shell-tool removal flag. |
| `cc.disable_claude_mds` | probe | Model turns set `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`. Lane briefs supply the role instructions. | cx and ag have no equivalent instruction-file switch in the inventory. |
| `cc.no_session_persistence`, `cx.ephemeral` | probe | Votes use `--no-session-persistence` or `--ephemeral`, respectively. They start fresh and provide no native resume handle. | ag has no equivalent. |
| `cx.bounded_retries` | probe | Asks use `--disable unbounded_connection_retries`. | cc's `CLAUDE_CODE_MAX_RETRIES` is a binary-only general retry cap, with no verified reconnect equivalent. ag has no equivalent. |
| `ag.sandbox_read_only`, `ag.sandbox_writable` | probe | ag uses `--sandbox` with plan or accept-edits mode, independently verified. | cx already uses its OS sandbox. cc uses permission policy and has no equivalent terminal-sandbox flag in the inventory. |
| `cc.add_dir`, `ag.add_dir`, `cx.add_dir` | on | An explicit `--add-dir DIR` adds an existing directory using the native flag. cx requires `--writable` and uses writable-roots config on native resume. | All three CLI adapters support additional roots. |

The restriction applies to cc asks without `--writable` when the recorded class is `vote`, or when the recorded
class is `review` and the brief contains the standalone line `READ-ONLY. No tools; answer in chat.` from the
[inline reviewer packet](../collaboration.md). Matching is case-insensitive. A review that needs Git or pytest
omits that line and keeps its usual read-only permission policy. The read-only flag alone cannot tell the two
kinds of review apart. Restricted mode ignores project and local settings, so the two settings-scope switches
are never counted together.

To switch an option off, add or change its key in the [workspace or global models.toml](../config-hierarchy.md#launch-options).
For example, to stop passing `--no-chrome` in one workspace:

```toml
[launch_options.cc]
no_chrome = "off"
```

`on` applies an option whenever its scope matches. `off` overrides any saved verification. `probe` requires a
saved PASS for that exact peer and option. Missing, failed or malformed evidence leaves that option off.
For `add_dir`, `off` rejects an explicit `--add-dir` ask before launch. These switches apply to new attempts.
Use `peerhub profile stats --json [--class CLASS]` and each profile's `launch_option_cohorts` to compare
recorded outcomes and costs. An empty array means the adapter selected zero named switches. JSON `null`
means the latest attempt has no recorded option set.

### Lead verification

```powershell
python -m tools.cli_option_probe --live --ag-workspace <trusted-parent>
```

The tool runs one real launch per selected option and writes each PASS or FAIL with its evidence to
`launch-option-probes.json` in the global PeerHub configuration directory. Use `--only PEER.OPTION`,
repeatable, to verify or rerun one option. The Antigravity read-only probe runs first when both are requested.
The disposable ag workspaces must be trusted under the specified parent, with the provider's normal, narrow
permission for `git status --short`. Both ag checks require observed terminal work, and the writable check also
requires an exact edit in the fixture. These checks measure compatibility with each launch mode.
The Claude scope probe uses a local, nonexistent remote and dry-run push, the restricted probe checks the
init tool inventory, and the instruction-file probe checks a disposable marker. The vote checks look for the
emitted ID under the selected CLI's session directories. The reconnect check uses a disposable Codex home and a
loopback Responses endpoint that closes every stream, so the retry count and terminal cause are observable.
The command exits 1 for a failed check or 2 when it cannot save a result. Run it again after changing the installed CLI
or its relevant permissions. The saved results are local; report any verified gap here.

`--fallback-model` remains omitted so the recorded profile and pool retain their original attribution.
