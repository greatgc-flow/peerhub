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
- Structured verdicts (#979, `cc.structured_output`, default `probe`): `vote` and `review` asks append `--json-schema SCHEMA`. The Windows `claude.cmd` argv check admits PeerHub's fixed compact schema for that flag. The verdict is read from the result event's `structured_output` field, with the text frame as the fallback.
- Fresh and resumed asks and model pings set `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` and `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, and pass `--strict-mcp-config` and `--disable-slash-commands`. In a 2026-12-02 Claude Code 2.1.334 comparison with `claude -p --output-format stream-json`, the model reported that Bash lost `run_in_background` (#545), strict MCP with no `--mcp-config` reduced the init event's `mcp_servers` from 2 to 0, and the slash-command switch reduced `slash_commands` from 73 to 0 and `skills` from 37 to 0. Skill was the only tool removed by the slash-command switch, and input for the same one-line prompt fell from 31.3K to 29.1K tokens. The binary-verified, vendor-documented auto-memory switch disables loading and writing auto memory. The comparison did not measure its effect separately. From 2.1.353 the `--strict-mcp-config` help says it keeps built-in MCP servers; with PeerHub's flags the init event still lists none ([2026-12-19 check](../model-profiles/live-check-2026-12-19.md)).

Create invocations are equivalent to:

```text
claude.cmd --settings SETTINGS -p - --output-format stream-json --verbose --strict-mcp-config --disable-slash-commands --no-chrome [--model MODEL] [--effort EFFORT] [--permission-mode acceptEdits] [--allowedTools WebSearch WebFetch] --append-system-prompt NOTE
```

`SETTINGS` is a per-ask `settings.json` in a fresh temporary directory. It holds the Bash grant
(`permissions.allow`) and its denies (`permissions.deny`), plus the `InstructionsLoaded` hook when PeerHub can
record it. PeerHub removes the directory when the ask ends. The rules contain characters that a `.cmd` launcher
rejects, and in argv they would fill the cmd.exe line limit (#786). If the file cannot be written or passed, the
ask fails before launch.

`NOTE` (`cc.HEADLESS_NOTE`) keeps the foreground rule as a backstop (#545) because nothing wakes the run after its turn ends.
It also tells the run that the workspace is already its working directory and that it should avoid starting a command with
`cd`. The resulting compound command fails to match an allow rule (about 100 denials in 3 days, measured 2026-12-02).
If a run requests a background task (`run_in_background: true` or `Monitor`) and ends uncertain or failed (nonzero exit,
either timeout, drain or parser failure), the failure text says the run requested a background task and the headless turn
cannot wait for one. The tool event records the request, which may have been denied. `CcSpec.requests_background_task` decodes it.

Workspace facts (R-adapter-boundary): `workspace_access` = `write`, `read_only_isolation` = `provider_policy`. A read-only
ask relies on headless deny-by-default permissions, not an OS sandbox, so `batch` counts it as a writer unless the task sets
`"overlap": "read"` ([batch](../batch.md)).
Both modes may run repository pytest and Pyright checks, workspace scripts (`python <relative>.py`) and workspace
modules (`python -m <workspace package>`); see the [capability policy](../permissions.md#capability-policy-one-for-every-peer).
These run trusted repository code, which can write scratch files. Use repository-relative paths.
Granted commands take plain unquoted arguments. PeerHub denies any argument with a brace, `~`, `$`, `%`, a backslash,
a quote or a backtick, because Bash expansion and quoting can rebuild a denied flag or path. It also
denies bundled boolean short options for pytest, Pyright and gh (`-q -x`, not `-qx`).
A search pattern with spaces needs a regex such as `a.b`.
Read-only asks receive no PeerHub scratch grant. See [web access](../permissions.md#web-access).

See [effective model profile settings](../config-hierarchy.md#model-profiles), the
[refresh manifest](../model-profiles/model-profiles.json), and the
[model profile refresh recipe](../model-profiles/README.md#refresh-from-installed-clis).
`python -m tools.model_ping` proves the answering model (stream `modelUsage`), not the effort. Each profile has an evidence card: `peerhub explain cc.<profile>`.

Use `cc.standard` for triage, `cc.effort` for daily implementation and `cc.deepthink` for design review.
See [packaged bindings](../model-profiles/README.md#packaged-bindings) for models and efforts.
Override the effort with `--effort low|medium|high|xhigh|max`. Opus 5.6 has no packaged profile; pass
`--model claude-opus-5-6`.
Sub-agents inside one ask use the `Agent` tool
([lesson](../lessons.md#peer-sub-agents-inside-one-ask-peer-subagents); checked 2026-11-13, CLI version not recorded,
not re-checked). For long context, see [context windows](../batch.md#context-windows).

`cc.fable` is an opt-in top profile with pools F-7D, C-7D and C-5H: Fable use also counts
in the weekly all-models window (measured from the `claude /usage` payload, `weekly_scoped_shares`: Fable may use up
to 50% of the weekly window; #334). Owner reset coupons (Fable and weekly, shown in the Claude app) are not listed by `/usage` or `/help`; the CLI only caches a boolean in its config (`unusedLimitResetStatusCache.holdsUnusedReset`, re-checked about every three days), with no count, type or redeem command (claude 2.1.323, 2026-11-13).

`ask --writable` adds `--permission-mode acceptEdits`. Compatible native resume
uses `--resume SESSION_ID` for compatible continuing asks by default.
Without `--writable`, `--permission-mode acceptEdits` is omitted; in headless
mode (`-p -`), Claude Code refuses tool calls that require write permissions,
while commands with allow rules can still write.
In v0.24.1, cc `result.permission_denials` are surfaced as `denied_actions`;
an empty reply with denials is reported as `denied_empty`.
A file tool's entry names its path, and `denied_outside_roots` lists the entries
whose path lies outside the granted roots (see
[the compact receipt](../commands.md)).

## Read-only input folder

`peerhub ask cc --writable --read-dir DIR` (repeatable) lets a writable lane read a folder outside the workspace
without opening it to edits. On Windows with Claude Code 2.1.357 or later:

```text
peerhub ask cc --writable --read-dir "D:/in put" --query-file BRIEF.md
```

For each DIR, PeerHub adds two Claude Code permission rules to the turn's settings, `Read(//d/in put/**)` to `allow`
and `Edit(//d/in put/**)` to `deny`, and tells the turn about DIR before its prompt. DIR is never passed as
`--add-dir`. Read, Grep and Glob are allowed there; Edit, Write and NotebookEdit are refused. Through a junction in
the workspace that points into DIR, Edit and Write were refused too (measured with the write block off, running Claude
Code directly with the settings PeerHub rendered).

The promise holds for DIR's full path and ordinary letter-case variants of it, so use the full path. The file-tool
guarantee excludes 8.3 aliases. Other user or managed rules can block the reads, and managed rules can switch both
rules off; DIR is then as without the flag. Scripts and tests are not limited: they can still read and change DIR, and
PeerHub does not report it. This prevents accidental edits and is not a sandbox.

An accepted folder is a full local path without links or junctions, at most 247 UTF-16 code units, with ASCII letters
and digits, precomposed Hangul syllables, spaces and `. _ - ( ) & , '` only, and not below a case-sensitive folder. It
may neither contain nor lie in the workspace, an `--add-dir` folder, the temp folder, the store folder, the PeerHub
config folder or the Claude Code settings folder. See `peerhub explain read_dir_refused`.

The options and folders are checked before the prompt is stored (exit 2), also by `--dry-run`. The folders are checked
again at delivery, the last time just before the peer starts, and the Claude Code version only there: a version below
2.1.357, including prereleases of 2.1.357 (`2.1.357-rc.1`), or an unknown version ends the ask `failed_not_started`
(exit 1).

The `ask` warning about paths the prompt names outside the granted folders counts DIR as granted when the ask can have
it. On a writable ask on Windows it offers `--read-dir DIR` for folders that are only read, then `--add-dir DIR` for
folders that may also change, and neither when `launch_options.cc.add_dir` is off.

A request remembers the set of folders. A retry repeats it, and a stored reply replays even when a folder is gone. The
same set resumes the session; a changed set starts a fresh session with catch-up, which can repeat what earlier replies
quoted from a folder. `launch_options.cc.add_dir = "off"` also refuses `--read-dir`.

Not measured: short (8.3) names (a short-path Read and Write were refused, but so was a sibling's short name, and Edit
and NotebookEdit were not tried; the volume used on 2026-12-25 makes no short names), file symlinks (creating one needs
a privilege that host does not grant), and rules at the real user or managed level (documented: a deny wins).

A sibling folder that differs from DIR only by decomposed Korean is outside both rules. Measured 2026-12-25, one run per
case, on Windows with Claude Code 2.1.357 and `claude-haiku-5-5`, through `claude -p` with the settings PeerHub rendered
(its hooks replaced by one that rewrote the path to the decomposed name), not through `peerhub ask`: Read, Grep and Write
there were refused; with an added `Edit(//**)` allow, Read and Grep succeeded and Write created a file there, while Edit
and Write in DIR stayed refused. Edit, NotebookEdit and Glob in the sibling
were not measured. In a `peerhub ask` run the model typed each decomposed path composed and so reached DIR instead.

Also outside the promise: hard links, mods that can approve a denied call (Claude Code documentation), and a user's
`Edit(//**)` allow, which also opens reading everywhere, siblings of DIR included.

## Verify and troubleshoot

See the [shared verification and troubleshooting reference](peer-cli-reference.md#verify-and-troubleshoot)
for refresh commands, usage report rendering and vendor limitations.

Claude account checks use one deadline for launcher discovery and both possible `auth status` attempts.
PeerHub retries only if Claude explicitly rejects `--setting-sources=` and time remains.
Process-tree termination has a separate bounded grace period. If native tree exit is unconfirmed,
PeerHub retains the probe scratch directory and refuses further launches from that launcher.

If Claude Code refuses a moved or newly installed executable, check
`denied_actions` and the provider error for the affected command. In the lead's
shell, `claude accept-program` lists program changes. Verify the executable's
path and provenance before accepting it with `claude accept-program PATH`, then
retry the ask. An allow rule and program acceptance are separate checks.

Claude Code can silently ignore an invalid settings file. Run
`peerhub diag permissions --json` from the affected checkout to check for
unreadable or malformed files. If a rule is still missing, inspect
`.claude/settings.json`, `.claude/settings.local.json`, and the user
`settings.json` under `CLAUDE_CONFIG_DIR` (default `~/.claude`). Check that the
root and `permissions` are JSON objects and that `permissions.allow` and
`permissions.deny`, when present, are arrays of strings. `claude doctor` can also
inspect settings from the affected checkout.

Since Claude Code 2.1.347, a run with `CLAUDE_CONFIG_DIR` set reads user instructions (`CLAUDE.md`) only from that
folder, not from `~/.claude`. PeerHub sets it for [bound accounts](../accounts.md), so their asks no longer
load `~/.claude/CLAUDE.md`; copy any instructions they need into the bound root or the workspace. PeerHub's
instruction evidence still watches `~/.claude/CLAUDE.md`, which can only refresh its cache more often (#1145).

## Headless cc peers: read/test allow rules

PeerHub supplies the same [Bash rules](../permissions.md#cc-claude-code) on
each fresh and resumed ask. The grant covers search, Git display, read-only
GitHub CLI, pytest, Pyright, workspace scripts (`python <relative>.py`) and workspace
modules (`python -m <workspace package>`). Writable asks also enable workspace edits.
The shipped grant uses the temporary `--settings` file described above.
Commands that need approval are denied in headless mode. Use one plain
command per call and report unavailable checks as NOT RUN. Claude Code
evaluates the parts of a compound Bash command separately.

Inspect `denied_actions` for the rejected command (redacted to 120 characters) and check the exact form the peer
attempted. Editing Claude Code settings does not widen the grant: the PeerHub gate is the only Bash allow path, and
read-only asks do not load user settings. Rephrase the ask to a granted form, or use a writable ask.

`cc_local_settings=absent` means only that the worker's optional
`.claude/settings.local.json` was missing at launch preflight; it does not mean the
per-ask grant was missing, because PeerHub always sends that grant. `unchecked` covers
existing files and cases where PeerHub could not determine whether the file was missing.
A `denied_empty` result no longer carries a copy recipe (the former `copy_cc_rules`
action and `rules_source`/`rules_target` fields were removed, #676): widen the grant or
rephrase the ask instead. Leave lane-local settings under operator control.

Prefix rules do not match a command that starts with an environment assignment
(`PYTHONPATH=src python -m pytest ...`), and a PowerShell `$env:` edit is refused.
Use a tiny repo-local launcher instead, for example `pt.py`, which sets the
environment itself and forwards its arguments to pytest
(`python pt.py --src DIR -- <pytest args>`). The workspace script grant already
covers it in both modes; no allow rule is needed, and a settings rule would not widen
the grant. Script arguments must be plain relative words: no `:` (so no `file.py::test` node IDs and no
`-p no:NAME`), quotes, backslashes or `..`. Select tests by path, `-k WORD` or `-m WORD`, or have the launcher
add them itself. The script runs trusted workspace code, so keep it to read/test work.

See [the Windows upgrade notes](../windows.md#upgrades-and-executable-locks) for WinError 32.

### Junctions in Windows worktrees

Claude Code's Grep and Glob skip directory junctions when they recurse from a
parent folder on Windows; passing the junction itself (or its target) as the
search path works, and Read opens a file behind a junction by path (#854,
reproduced 2026-12-12). The lane brief's TOOLS line says so. Do not infer that
a skipped link is empty or that a search covered its target. Search the
junction or its target path directly; otherwise Read a known file by path.
For a review that needs linked content, ask the lead to provide the specific
authorized files or an in-root snapshot packet with source paths and hashes.
Read those files explicitly and state which paths were supplied. Keep the
out-of-root boundary: do not recursively follow or copy a junction target just
to make discovery work. Native junction behavior remains a host check; record
the Claude Code version and exact link/file result when it is observed.
