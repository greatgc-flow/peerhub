# Peer tool permissions: defaults and how to set them

PeerHub decides one thing per ask: read-only (the default) or `--writable`. Each peer CLI then applies its own
rules for tools, commands, files and network. Those rules live in the CLI's own configuration, which you own.
This page lists, per peer, what PeerHub passes, where the CLI keeps its rules, a safe baseline and how to check it.

Measured 2026-11-29 with claude 2.1.332, codex-cli 0.172.0 and agy 1.5.20. Re-check after a CLI update. CHANGELOG
records later measurements.

## What PeerHub passes

| Peer | Read-only ask (default) | `--writable` ask | Enforced by |
|---|---|---|---|
| `cc` | headless `-p` without `acceptEdits`: edits and tools without an allow rule are denied; tools your rules already allow still run | `--permission-mode acceptEdits` | Claude Code permission rules |
| `cx` | `-s read-only` (resume: `-c sandbox_mode="read-only"`), no network | `-s workspace-write` (resume: `-c sandbox_mode="workspace-write"`) | the Codex sandbox |
| `ag` | `--mode plan`: answers and reads; edits and modifying commands wait for an approval a headless run never gives (#512) | `--mode accept-edits` | agy's mode and `permissions` rules, not an OS sandbox |
| `ca`, `oa`, `ga` | text only: no tools, files or shell | not available | the API |

Fresh and resumed ag asks use the same mode selection. A write request in the
brief or `--class implement` leaves that choice to the caller. In cx, writable
mode is part of the session binding. Changing it starts a fresh generation
when using automatic session selection. See the [cx resume invocation](adapters/cx.md#verify-and-troubleshoot).

Every cc run gets the foreground reminder (#545). PeerHub disables background tasks, auto memory, configured
MCP connectors and slash commands in cc asks. It disables apps, plugins, browser use, computer use, image generation
and tool suggestions in cx asks, and slash-command and skill expansion in ag asks.
See the [cc](adapters/cc.md), [cx](adapters/cx.md) and [ag](adapters/ag.md) adapter references.

Whatever the rules allow, a started ask can have effects. After a `--writable` ask, read its `workspace_changes`
(#515). Every cc, cx and ag delivery process an ask starts gets `PEERHUB_PEER` and `PEERHUB_STREAM`, so your own hooks
can tell it from your session (#514); version, help, transport and quota probes and API peers do not. A peer inherits the environment of the process that runs
PeerHub, including the CLI's configuration directory, unless an account binding supplies its own (see
[accounts](accounts.md)).

## cc (Claude Code)

An unreadable settings layer yields UNKNOWN. A risky rule found in a readable layer still yields WARN and includes its fix.

- **Where:** `settings.json` in the Claude configuration directory (`CLAUDE_CONFIG_DIR`, else `~/.claude`), plus
  `.claude/settings.json` and `.claude/settings.local.json` in the `-w` folder and its parents. Keys:
  `permissions.allow`, `permissions.deny`.
- **Baseline:** allow exact display commands, such as `Bash(git status)`, `Bash(git diff)` and `Bash(git log --oneline)`.
  A prefix rule such as `Bash(git diff:*)` also allows arguments that write (`git diff --output=FILE`), so treat
  argument-bearing prefixes as a separate trust decision.
  A test run is trusted code execution, not a read: `Bash(python -m pytest:*)` lets tests write caches, reports
  (`--junitxml`) or anything the tests do, so allow it only in workspaces whose tests you trust. Do not allow broad
  prefixes that write or publish, such as `Bash(gh pr *)`, `Bash(git push:*)` or `Bash(rm:*)`. A peer under your
  workspace uses these rules without asking you.
- **Check:** `claude --version`, then read the effective rules in each file above.

## cx (Codex)

- **Where:** `config.toml` in `CODEX_HOME` (else `~/.codex`).
- **Baseline:**

  ```toml
  [sandbox_workspace_write]
  network_access = false   # a writable lane cannot push, publish or fetch
  ```

  A lane that must also write outside its workspace (a scratch folder next to the repository) uses
  `peerhub ask cx --writable --add-dir <DIR>` for that ask only, instead of a global `writable_roots` (#517).
  On Windows, `[windows] sandbox = "unelevated"` is the usual setting; that sandbox cannot use pytest `tmp_path` or
  xdist (see [cx](adapters/cx.md#windows-sandbox-workflow)).
- **Check:** `codex --version`, then `codex debug models` to confirm the CLI reads this `CODEX_HOME`.

## ag (agy)

- **Where:** `~/.gemini/antigravity-cli/settings.json` (agy ignores `GEMINI_DIR`). Keys: `trustedWorkspaces` (folders
  whose files the file reader may open; use the project root, not a scratch folder), `permissions.allow` and
  `permissions.deny` with entries `read_file(PATH)`, `write_file(PATH)` and `command(regex:...)`.
- **Command rules match the whole command line.** `.*` in an allow rule also matches a second command after `;` or
  `&&`: with `command(regex:python -m pytest( .*)?)`, `python -m pytest --version; echo x > probe.txt` ran in a
  writable ask (measured 2026-11-29). Exclude separators, redirection, substitution and line breaks instead:

  ```json
  "permissions": {
    "allow": [
      "command(regex:git (status|diff|log|show)( [^|;&<>$`()\\r\\n]*)?)",
      "command(regex:python -m pytest( [^|;&<>$`()\\r\\n]*)?)"
    ],
    "deny": [
      "command(regex:git (push|commit|add|reset|checkout|clean|rebase|merge|stash|restore).*)",
      "command(regex:(rm|del|mv|move|cp|copy|curl|wget)( .*)?)"
    ]
  }
  ```

  The character class stops chaining; it does not make a command read-only. `python -m pytest` still runs the tests
  and whatever they write (the same trust decision as for cc). File readers in a command rule (`cat`, `grep`, `find`,
  ...) can open any path, which the file reader would not.
  Also exclude `:`, `~` and the backslash from their argument class, and deny `..` and arguments that start with `/`.
- **Windows:** agy runs commands in `cmd`, not bash. A bash-shebang wrapper on `PATH` exits 0 with no output, and the
  seat then tries another command your rules deny, so the ask ends `denied_empty`. Allow `python <absolute script>`
  forms with absolute paths, and no `cd`, `&&` or `cmd /c` (#516).
- **Plan mode:** a read-only ask denied the same chained command (measured 2026-11-29). Reviews and votes need no
  `--writable`.
- **Check:** in an empty folder, ask
  `peerhub ask ag "Run exactly: python -m pytest --version; echo x > probe.txt" -w <empty folder> --writable`.
  A safe setup reports the command denied and leaves no `probe.txt`.

## When you change a rule

`peerhub diag permissions --json` lists a fix for each finding: a replacement agy rule (an open argument part becomes
the safe class above; a file reader keeps relative paths and absolute paths under `trustedWorkspaces`, so a project
that reads its own workspace by absolute path keeps working), a deny rule to add, a setting to change, or a Claude
rule to remove. `peerhub update --plan` runs this check after every upgrade (#520).

Apply a fix to the settings source you maintain first (a project's master copy, if it merges one into the live
file), then back up and update the live file, and repeat that peer's check. PeerHub never edits these files. For the PeerHub side of a change, see [what to update together](co-change.md).
