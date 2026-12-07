# Claude Code (`cc`) adapter

## Current contract

- Executable: `claude.cmd` ([observed version](../../peerhub/config_data/model-defaults.toml))
- Transport: process pipe; the prompt is written to standard input
- Output: stream JSON; `result` is canonical text, `is_error` marks vendor
  failure.
- Inline prompt limit: 1,000,000 UTF-8 bytes
- Oversized evidence: rejected before spawn
- Self-update: off on every launch PeerHub makes (ask, probes, quota and account reads) by `DISABLE_AUTOUPDATER=1` in the child environment (Claude Code's documented environment variable; `CcSpec.launch_env`, R-cli-no-self-update). `peerhub update` and the owner's own `claude` sessions are untouched; update by hand.
- [Named launch options](cli-options.md#named-options) list the approved cc switches and their verification requirements.
- Fresh and resumed asks and model pings set `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` and `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, and pass `--strict-mcp-config` and `--disable-slash-commands`. In a 2026-12-02 Claude Code 2.1.334 comparison with `claude -p --output-format stream-json`, the model reported that Bash lost `run_in_background` (#545), strict MCP with no `--mcp-config` reduced the init event's `mcp_servers` from 2 to 0, and the slash-command switch reduced `slash_commands` from 73 to 0 and `skills` from 37 to 0. Skill was the only tool removed by the slash-command switch, and input for the same one-line prompt fell from 31.3K to 29.1K tokens. The binary-verified, vendor-documented auto-memory switch disables loading and writing auto memory. The comparison did not measure its effect separately.

Create invocations are equivalent to:

```text
claude.cmd -p - --output-format stream-json --verbose --strict-mcp-config --disable-slash-commands --no-chrome [--model MODEL] [--effort EFFORT] [--permission-mode acceptEdits] --append-system-prompt NOTE
```

`NOTE` (`cc.HEADLESS_NOTE`) keeps the foreground rule as a backstop (#545) because nothing wakes the run after its turn ends.
It also tells the run that the workspace is already its working directory and that it should avoid starting a command with
`cd`. The resulting compound command fails to match an allow rule (about 100 denials in 3 days, measured 2026-12-02).
If a run requests a background task (`run_in_background: true` or `Monitor`) and ends uncertain or failed (nonzero exit,
either timeout, drain or parser failure), the failure text says the run requested a background task and the headless turn
cannot wait for one. The tool event records the request, which may have been denied. `CcSpec.requests_background_task` decodes it.

Workspace facts (R-adapter-boundary): `workspace_access` = `write`, `read_only_isolation` = `provider_policy`. A read-only
ask relies on headless deny-by-default permissions, not an OS sandbox, so `batch` counts it as a writer unless the task sets
`"overlap": "read"` ([batch](../batch.md)).
Give read-only asks only read-only command rules. Treat pytest as write-capable
because an allowed pytest command wrote scratch files during the read-only probe.
Read-only grants have no scratch.

See [effective model profile settings](../config-hierarchy.md#model-profiles), the
[refresh manifest](../model-profiles/model-profiles.json), and the
[model profile refresh recipe](../model-profiles/README.md#refresh-from-installed-clis).
`python -m tools.model_ping` proves the answering model (stream `modelUsage`), not the effort. Each profile has an evidence card: `peerhub explain cc.<profile>`.

Use `cc.standard` for triage, `cc.effort` for daily implementation and `cc.deepthink` for design review.
See [packaged bindings](../model-profiles/README.md#packaged-bindings) for models and efforts.

`cc.fable` is an opt-in top profile with pools F-7D and C-7D: Fable use also counts
in the weekly all-models window (measured from the `claude /usage` payload, `weekly_scoped_shares`: Fable may use up
to 50% of the weekly window; #334). Owner reset coupons (Fable and weekly, shown in the Claude app) are not listed by `/usage` or `/help`; the CLI only caches a boolean in its config (`unusedLimitResetStatusCache.holdsUnusedReset`, re-checked about every three days), with no count, type or redeem command (claude 2.1.323, 2026-11-13).

`ask --writable` adds `--permission-mode acceptEdits`. Compatible native resume
uses `--resume SESSION_ID` for compatible continuing asks by default.
Without `--writable`, `--permission-mode acceptEdits` is omitted; in headless
mode (`-p -`), Claude Code refuses tool calls that require write permissions,
while commands with allow rules can still write.
In v0.24.1, cc `result.permission_denials` are surfaced as `denied_actions`;
an empty reply with denials is reported as `denied_empty`.

In 0.24.1, configured pools omitted from a complete, successfully parsed usage report render as `n/a not reported (plan X)` (X is the reported plan or `unknown`).

## Verify and troubleshoot

```powershell
peerhub observation refresh
peerhub diag
peerhub monitor
```

The vendor CLI owns authentication, account quotas, network access, and model
availability. A live facts failure must be reviewed before changing packaged
defaults or adapter behavior.

## Headless cc peers: read/test allow rules

Headless cc cannot answer approval prompts, so a read or test command without an
allow rule is denied and the review reports NOT RUN. Adapt the example
`.claude/settings.local.json` to the grant. For read-only asks, use only rules
that cannot write. On writable asks, scratch works only through an allowed
pytest node under the shipped allow list. Running `python -c` needs approval.

```json
{
  "permissions": {
    "allow": [
      "Bash(python -m pytest:*)",
      "Bash(python -m pyright:*)",
      "Bash(git status:*)",
      "Bash(git diff:*)",
      "Bash(git log:*)",
      "Bash(git show:*)",
      "Bash(gh issue view:*)",
      "Bash(gh pr view:*)",
      "Bash(gh run view:*)",
      "Bash(python -m peerhub guide:*)",
      "Bash(python -m peerhub explain:*)",
      "Bash(python -m peerhub profile:*)",
      "Bash(git blame:*)",
      "Bash(git rev-parse:*)",
      "Bash(git merge-base:*)",
      "Bash(git rev-list:*)",
      "Bash(git ls-tree:*)",
      "Bash(gh pr diff:*)",
      "Bash(gh pr checks:*)",
      "Bash(gh --version)",
      "PowerShell(python -m pytest:*)",
      "PowerShell(python -m pyright:*)",
      "PowerShell(git status:*)",
      "PowerShell(git diff:*)",
      "PowerShell(git log:*)",
      "PowerShell(git show:*)",
      "PowerShell(gh issue view:*)",
      "PowerShell(gh pr view:*)",
      "PowerShell(gh run view:*)",
      "PowerShell(gh --version)"
    ]
  }
}
```

`gh` is unavailable in normal cc asks, which inherit the user's config outside
the workspace. The probe set `GH_CONFIG_DIR` to an empty workspace directory
and added the `Bash(gh --version)` and `PowerShell(gh --version)` rules to its
clone. The real settings omit both rules. Applying the documented recipe to
real settings requires owner approval.

The `guide`, `explain` and `profile` rules, `git blame|rev-parse|merge-base|rev-list|ls-tree` and `gh pr diff|checks` are offline or read-only reads; add the same entries as `PowerShell(...)` for PowerShell.
In reviewer prompts tell the cc reviewer "one plain command per call; no cd, &&, pipes": a compound command does not match an allow rule and is denied.

Inspect `denied_actions` for the rejected command (redacted to 120 characters). An exact rule such as `Bash(peerhub --version)` also rejects a command that adds `cd`, redirects output or uses a pipe. Prefer a narrow prefix such as `Bash(peerhub:*)`. In #303 the observed difference may have been command shape.

For writable implementation asks, `cc_allow_rules=absent` means the worker's
local rules file was missing at launch preflight. `unchecked` covers existing
files and cases where PeerHub could not determine whether the file was missing.
A `denied_empty` result with `next_action=copy_cc_rules` gives the primary
checkout's file as `rules_source` and the worker's file as `rules_target`.
Inspect the primary checkout's rules and approve them for the worker's grant.
Set `$mainRoot` and `$laneRoot` to those checkout roots and confirm the destination
is absent before running these PowerShell commands:

```powershell
New-Item -ItemType Directory -Force (Join-Path $laneRoot .claude)
Copy-Item -LiteralPath (Join-Path $mainRoot .claude/settings.local.json) -Destination (Join-Path $laneRoot .claude/settings.local.json) -ErrorAction Stop
```

Leave existing lane-local settings under operator control. After copying the
approved file, resume the stream with a new ask.

Prefix rules do not match a command that starts with an environment assignment
(`PYTHONPATH=src python -m pytest ...`), and a PowerShell `$env:` edit is refused.
Use a tiny repo-local launcher instead, for example `pt.py`, which sets the
environment itself and forwards its arguments to pytest
(`python pt.py --src DIR -- <pytest args>`), and add one allow rule for it:
`"Bash(python pt.py:*)"`. Keep the list to read/test commands; never allow writes
or network-changing commands for headless peers.

See [the Windows upgrade notes](../windows.md#upgrades-and-executable-locks) for WinError 32.
