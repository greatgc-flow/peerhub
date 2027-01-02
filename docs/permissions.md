# Peer tool permissions: defaults and how to set them

PeerHub asks are read-only by default. Callers can request `--writable` for edits or `--web` for research.
Each peer CLI applies its own rules for tools, commands, files and network. Those rules live in the CLI's own configuration, which you own.
This page lists, per peer, what PeerHub passes, where the CLI keeps its rules, a safe baseline and how to check it.

Measured 2026-11-29 with claude 2.1.332, codex-cli 0.172.0 and agy 1.5.20. Re-check after a CLI update. CHANGELOG
records later measurements.

## Capability policy (one for every peer)

Owner policy 2026-12-12 (#676) sets the common capabilities. The table includes the cc-only workspace module grant
([#1007](https://github.com/greatgc-flow/peerhub/issues/1007)).
Each peer is told its tools and that no approval exists; a denial never discards the answer.

| Capability | Read-only ask (default) | `--writable` ask |
|---|---|---|
| Read, search, list files (cc `rg` also on checked workspace paths; ag `rg` on `.` only) | yes | yes |
| Git display (`status`, `log`, `ls-files`, guarded `diff` and `show`; `git -C` is out) | yes | yes |
| `gh` read (`gh issue\|pr\|run view\|list`, `gh pr diff\|checks`) | yes; cx no: no usable network for `gh` by default (below) | yes; cx no: no usable network for `gh` by default (below) |
| `python -m pytest` | yes, closed options, bare-word `-k`/`-m` (below) | yes |
| Workspace edits | no | yes |
| Per-ask scratch directory | no | yes |
| Run a workspace script (`python <relative script>.py`) | yes (owner, 2026-12-16); ag withheld pending owner confirmation (below) | yes |
| Run a workspace module (`python -m <workspace package>[.sub]*`) | cc only (owner, 2026-12-16); cx yes: sandbox-bound, no command gate (below) | cc only; cx yes: sandbox-bound, no command gate (below) |
| `python -c` | never; cx yes: sandbox-bound, no command gate (below) | never; cx yes: sandbox-bound, no command gate (below) |
| Network writes, push or publish, writes outside workspace and scratch | never (policy; the Windows cx sandbox does not fully enforce it, see [cx](#cx-codex)) | never (same) |
| `--web` research tools | only with `--web` | refused |

Read-only pytest takes the same closed option set in cc and ag: `-q`, `-v`, `-x`, `-s` (each a separate word),
`-k WORD`, `-m WORD` (one bare word of letters, digits and `_`: no quoted expressions such as `-k "not slow"`),
`-p no:NAME`, `--maxfail=N`, `--tb=STYLE`, `--version`, `--collect-only` and
workspace-relative test paths or node IDs. Everything else is out, including `-p MODULE` (imports a plugin), `-c`,
`--rootdir`, `--confcutdir`, `-o`/`--override-ini` (`pythonpath`, `addopts`), `@argfile` and the options that write
files (`--basetemp`, which wipes its target, `--junitxml`, `--log-file`, `cache_dir`). Writable asks keep the wider
pytest grant. Read-only cc and ag asks also set `PYTEST_ADDOPTS` to `-p no:cacheprovider` and a per-ask
`--basetemp` outside the checkout (replacing any inherited value) and `PYTHONDONTWRITEBYTECODE=1`; tests still run
workspace code, so the post-ask workspace comparison stays the backstop ([#1025](https://github.com/greatgc-flow/peerhub/issues/1025)).
They also replace `TMPDIR`, `TEMP` and `TMP` (any casing) with a per-ask directory outside the monitored roots, and
set `PYTHONPYCACHEPREFIX` to a fresh, empty per-ask directory there, so no cached bytecode replaces a workspace source.
That guarantee does not cover isolated mode (`-I`), which ignores the prefix and reads the checkout's `__pycache__`
(`-B` only stops writes). ag's read-only `python -I -B -m pytest` form therefore ignores the prefix. That behaviour
predates this change and is unchanged here.
Read-only cc scripts and modules run with the same environment and backstop (owner decision 2026-12-16). The cc gate
runs a script only when it is a plain workspace source file: no link, hard link, directory or ZIP archive. It runs a
read-only module only while that cache prefix is outside the workspace and empty. The owner decision of 2026-12-16
grants read-only ag workspace scripts too. This change withholds that rule: agy matches the command text only and
cannot validate the script target when the command runs (junction, symlink, hard link, `.py` directory or archive),
and a script that only reads outside the workspace would leave the comparison clean. The narrower scope awaits owner
confirmation or an execution-time validator.
Wherever Python is granted, the interpreter flags `-B`, `-u`, `-I` and `-X utf8` (no other `-X` value) may precede
the script or module. `-I` needs `-B`, because isolated mode ignores `PYTHONDONTWRITEBYTECODE`. `-I` with a workspace
module is denied, because isolated mode drops the workspace from `sys.path` and an installed namesake would run.
Per the owner decision of 2026-12-16, read-only cc allows `python -I -B SCRIPT.py` (with `-u` and `-X utf8` in any
order) and keeps `-I` with `-m` (pytest, Pyright and modules) denied. `-I` keeps the script's directory and the working
directory off `sys.path`. If the script adds the workspace to `sys.path` itself, checkout `__pycache__` bytecode (for
example from an earlier writable ask) may load, because `-I` ignores the private cache prefix. This is accepted: `-B`
stops writes, so the read-only ask adds no bytecode. Writable cc is unchanged.
ag keeps its fixed `python -I -B -m pytest` and `python -I -B -m pyright` forms.

Enforcement and known gaps by peer (details in the sections below):

| Peer | How the table is enforced | Gaps against the table |
|---|---|---|
| `cc` | A PreToolUse gate that checks path operands on disk, deny backstops in a per-ask `--settings` file, plus native Read, Grep and Glob | Policy, not an OS sandbox. |
| `cx` | The Codex sandbox (`-s read-only` or `-s workspace-write`), shell network access disabled by default (on Windows this isolation depends on `[windows] sandbox`: `unelevated` does not provide it, and a `prefer_mxc` fallback may not; [measured limits](#cx-codex)); no command gate | Default configuration: no usable network for `gh` read; read-only: no temp directory for pytest. Any command runs inside the sandbox, including `python -c` and workspace modules. See [cx](#cx-codex). |
| `ag` | `command(regex:...)` allow rules in a per-ask `--settings` file, plan mode when read-only | Policy, not an OS sandbox. Plan mode is only the mode pin (its `/plan` prompt is not applied with slash commands disabled); a read-only ask is bound by the `write_file(*)` deny, the pinned `request-review` and the command allow rules (agy 1.5.32, 2026-12-16). agy has no permission action for web search or for its delegating tools, so a read-only turn runs a per-ask custom agent configured with `read_file`, `run_command` and `command_status`, plus `search_web` with `--web` (no subagent tools). In four read-only web asks on agy 1.6.3, the model omitted the page reader from its own tool list ([Open issue #1347](https://github.com/greatgc-flow/peerhub/issues/1347)); a writable ask keeps agy's default agent, so `search_web` runs there without `--web`. With `--sandbox` (observed), `gh` read fails in both modes; the conformance probe leaves that cell unmeasured. Under `--sandbox` the model can rerun a granted command outside the sandbox without approval, and agy 1.5.31 and 1.5.32 offer no setting that blocks it, so for granted commands the allow rules, not `--sandbox`, are the boundary ([#1147](https://github.com/greatgc-flow/peerhub/issues/1147)). PeerHub detects such a run after the ask from agy's conversation record (agy 1.5.32, 1.6.0, 1.6.1 and 1.6.3 only; otherwise `unverified`): a read-only reply is withheld, a writable one is flagged, and a turn that ran a subagent is never `verified` ([detection](#ag-sandbox-bypass-gap)). See [ag](#ag-command-grants). |

The script row and the writable scratch directory are
rolled out per peer in separate lanes; until each lands, that peer's section below states what it passes today.

On POSIX, PeerHub cannot prove a writable worker has exited (it can escape with `setsid`), so it keeps each
per-ask scratch directory (`peerhub-ask-<hex>`, mode 0700, under the system temp directory) and records
`scratch_retained`; nothing sweeps it. Peer output stays there until you delete it or the OS clears temp.
Windows normally removes it after the ask, once its job object is empty.

## What PeerHub passes

| Peer | Read-only ask (default) | `--writable` ask | `--web` on a read-only ask | Enforced by |
|---|---|---|---|---|
| `cc` | headless `-p` with the command grant below | same command grant plus `--permission-mode acceptEdits` | adds `WebSearch` and `WebFetch` to `--allowedTools` | Claude Code permission rules |
| `cx` | `-s read-only` (resume uses `-c sandbox_mode='read-only'`), with shell network access disabled in Codex's settings (on Windows, `unelevated` does not enforce it, and a `prefer_mxc` fallback may not; [measured limits](#cx-codex)); always `--ignore-rules`, `-c approval_policy='never'` and `-c web_search='disabled'` | `-s workspace-write` (resume uses `-c sandbox_mode='workspace-write'`) with `sandbox_workspace_write.network_access=false` by default; always `--ignore-rules`, `-c approval_policy='never'` and `-c web_search='disabled'` | `-c web_search='live'` on fresh and resumed turns | the Codex sandbox and provider-side search |
| `ag` | `--mode plan` with a pinned `request-review` tool policy, the per-ask search, Git display, `gh` read and `python -I -B -m pytest` grant below, and a required live probe PASS | `--mode accept-edits` with the same grant plus `python -I -B -m pyright` | `--settings` allows `read_url(*)`; agy has no permission action for `search_web`, and the read-only ask's agent is configured with `search_web` and no page reader; only a writable ag ask can search without `--web` | agy's mode and permission rules |
| `ca`, `oa`, `ga` | text only | unavailable | refused | the API |

Fresh and resumed ag asks use the same mode selection. A write request in the
brief or `--class implement` leaves that choice to the caller. In cx, writable
mode is part of the session binding. Changing it starts a fresh generation
when using automatic session selection. See the [cx resume invocation](adapters/cx.md#verify-and-troubleshoot).

Every cc run gets the foreground reminder (#545). PeerHub disables background tasks, auto memory, configured
MCP connectors and slash commands in cc asks. It disables apps, plugins, browser use, computer use, image generation
and tool suggestions in cx asks, and slash-command and skill expansion in ag asks.
See the [cc](adapters/cc.md), [cx](adapters/cx.md) and [ag](adapters/ag.md) adapter references.

After a `--writable` ask, read its `workspace_changes` receipt (#515). Read-only workspace asks accept local directories
and Git worktrees (for reviews, prefer a [Git-free export](#read-only-reviews-of-a-checkout)). They require a complete bounded snapshot and a Windows Job Object that disallows child breakaway.
Hosts without supported process containment refuse these asks. PeerHub captures one baseline per delivery and checks it
again after confirming the job is empty. The check includes ignored files, configured workspace roots, and Git metadata
such as config, hooks and refs where present.
It skips Git object payloads. An oversized or incomplete inventory fails closed, as do filesystem links whose write
targets cannot be established by the inventory. Live reply streaming is disabled while verification is pending.

PeerHub withholds the reply and reports observed changed paths even when another process caused the changes. Changes
remain on disk for the caller to inspect. The receipt only covers the inventoried paths and can miss writes reverted
before the final snapshot.

PeerHub's own Git reads (the workspace checks, the read-only Git filter and submodule listing, scratch placement and
store discovery) start Git by absolute path: the first `git` on an absolute `PATH` entry that lies neither inside the
current folder nor inside the workspace or an `--add-dir` root of an ask running in the same PeerHub process, also
once links are resolved (#1233). A current folder that is a drive or filesystem root excludes only itself. Git runs
from its own folder with `-C` naming the repository. A Git that a peer leaves in one of those folders never runs. A
Git installed inside the current folder, such as a per-user Git when PeerHub runs from the home folder, is not used
either. Without a usable Git, a read-only ask is refused before launch and the other reads report Git as unavailable.
On Windows the `peerhub` command also sets `NoDefaultCurrentDirectoryInExePath=1` at start-up, so its process does not
search the current folder for programs started by bare name; peers inherit that setting with the environment.

Those reads, and the host check's Git reads, also run with the repository config neutralised, because a writable peer
can edit `.git/config`, a linked worktree's `config.worktree`, the `.git` file that names its Git folder and the
attributes files (#1236). No inherited `GIT_*` variable applies, and these settings are pinned in the command scope,
which outranks every config file and include: no fsmonitor, no traditional or configured hook on an index or ref write,
no index refresh write, no transport or lazy fetch (so no ssh command or remote helper; an empty `GIT_ALLOW_PROTOCOL`
also outranks every `protocol.<scheme>.allow`), no replace objects (which could make `HEAD` read as a commit that hides
a change), no signature program, no pager, and no Git started inside a submodule (`--ignore-submodules=dirty`). `diff`
runs with `--no-ext-diff --no-textconv`. Attributes can name a filter driver from `.git/info/attributes`, which no
setting turns off, so a `status` or `diff` first lists the configured filter drivers, pins each one off by name and
lists them again; a failed listing or a changed set fails the read closed. Residuals: a process that writes the
repository config while the read runs can add a driver after the first listing, and that driver runs during the read;
the second listing fails the read closed only when the driver is still there, so one removed in time runs undetected. A
writable peer is such a process for the in-flight `diag running` progress diff of its own ask; a read before launch or
after exit races only another writable ask on the same repository or a process a peer left running. A `core.worktree`
the peer sets moves these reads to another folder without starting a program: a read-only ask's inventory then fails
closed or covers more (the workspace must lie inside the reported root), and only a writable ask's own change report can
be misdirected. A workspace with `.gitmodules` never reports a complete change comparison, because edits inside a
submodule's work tree are not inspected. The user's own system and global config still apply (so `safe.directory` keeps
working); the host check skips system config.

### Read-only reviews of a checkout

Point `-w` of a read-only ask at a Git-free export, not at a linked worktree or a live checkout. Examples: create a fresh scratch folder, then `git archive --format=tar -o <scratch>.tar <commit> -- path/a path/b` and `tar -xf <scratch>.tar -C <scratch>` (this exports committed content only and omits `export-ignore` paths; write to a file rather than piping, because Windows PowerShell before 7.4 corrupts a binary pipe), or a plain copy of only the files under review. Use one scratch folder per ask, outside every PeerHub checkout and outside the active store. Put the diff or commit SHA in the brief when the reviewer needs it.

Another lane's `git fetch`, commit or `gc` can change the shared `.git` state during the ask. PeerHub withholds the reply with `workspace_changed` and lists changed paths when it can identify them. The check covers every `--add-dir` root. Keep logs and reply files outside those roots and the workspace. The provider ran and used quota.

Large checkouts can fail before launch with `read_only_baseline_partial`. The first sentence of the refusal names the cause, its limit and the affected file or scanned folder when available. The `prespawn_failure` evidence stores that path as `at`. For the total hash budget, the path identifies the file where the budget was reached. For hash, pack or entry limits, review a copy of the needed files in a folder outside any Git repository (`-w`) and add more folders with `--add-dir`. Additional causes appear after `Also:`. A snapshot has 30 s, or 60 s when CPU load is at or above 80%. The first snapshot of a tree that has not been read for a while can be much slower than later ones. For `time_limit`, retry when load drops first, and export only if it repeats.

Linked-worktree support is not planned ([#1131](https://github.com/greatgc-flow/peerhub/issues/1131)). Writable asks on a lane's own worktree are unchanged.

Every cc, cx and ag delivery process an ask starts gets `PEERHUB_PEER` and `PEERHUB_STREAM`, so your own hooks
can tell it from your session (#514); version, help, transport and quota probes and API peers do not. A peer inherits the environment of the process that runs
PeerHub, including the CLI's configuration directory, unless an account binding supplies its own (see
[accounts](accounts.md)).

## Web access

Use `peerhub ask cx "Find current sources for this claim" --web` or set `"web": true` on a [batch task](batch.md).
The grant defaults to off and applies only to the requested turn. Without it, cx turns pass
`-c web_search='disabled'`, because Codex otherwise defaults to cached search (#978). Ask JSON, receipts and prompt metadata record
the boolean `web`. User CLI settings still apply. Codex search runs on the provider side and leaves sandbox
network restrictions in place. Each web turn starts with a `WEB:` line: the grant covers the CLI's web search
and page-reading tools only (`ag`: the search tool only), not shell downloads such as `curl`, and the peer reports search, page open and file
download separately and falls back to the publisher page or abstract (`ag`: to search results), naming each source it did not read in full.

PeerHub refuses `--web` with `--writable` before launch because fetched content can contain instructions that
influence writes. Use a read-only research ask and hand its findings to a separate writable ask. API asks refuse
the grant. The lead verified the web switches on Windows on 2026-12-07 with codex-cli 0.174.0, Claude Code and
agy 1.5.25. agy has no permission action for `search_web`, so the grant adds `read_url(*)` and configures `search_web` in
the read-only ask's agent. Without `--web` the agent is configured without it. PeerHub configures no page reader, so
`ag --web` is set up to search only. For work that needs a page, use `cx` or `cc` with `--web`, or put the page text in
the prompt. Observed with agy 1.6.1 and 1.6.3 on one Windows PC (2026-12-23 and 24): agy logged that
`read_url_content` "is deprecated and has no effect", and no successor name was found.
[Live check](model-profiles/live-check-2026-12-23.md#agy-163) · [#1347](https://github.com/greatgc-flow/peerhub/issues/1347)

A writable ag ask keeps agy's default agent and can search without `--web` (agy 1.5.32, 2026-12-16; read-only agent 2026-12-19,
[#1162](https://github.com/greatgc-flow/peerhub/issues/1162)).

### Files that a web ask found

No peer saves files from the web. A peer lists them, and `peerhub download` saves them after the ask, on Windows (#987).

1. Put this in the brief of a `--web` ask:

   > End with one block that starts with the line ` ```peerhub-download ` and holds only a JSON list of
   > {"url": "https://...", "name": "short-name.pdf"} (ASCII letters, digits, Hangul, space and `._()&,'-` only in
   > names): direct links to files, at most 20. Do not download them yourself.

2. The owner lists the folders that may receive files in `<config home>/download-roots.toml`.
   By design, `PEERHUB_CONFIG_HOME` moves this file with the other settings. Nothing is saved without it.
   Only the user, SYSTEM, Administrators and TrustedInstaller (Windows itself) may write the file or its
   folder. The check also covers every folder above it up to the drive root, for rights that can delete, rename or
   re-own entries. A config home moved to a data drive can fail this check. The refusal lists up to three
   writable paths and three accounts per path, and counts the others. Remove that right, or set `PEERHUB_CONFIG_HOME` to a folder that no other account can change.
   The default home on the system drive had no other writer on the one Windows 11 host where it was read.

   ```toml
   version = 1
   roots = ['D:\Refs']
   ```

3. `peerhub download ID` shows the hosts and full URLs, including signed queries. It connects to nothing.
4. `peerhub download ID --to D:\Refs\set1 --host files.example.org` saves the files as `01-short-name.pdf` and so on.
   Name a host only if you trust it, not because the list has it.

The whole list is checked before a folder is made or a server contacted: one bad entry, or one host that `--host` does
not name, refuses all of it. DIR is a full path of at most 150 characters below a listed folder; it must not exist, nor
lie in a Git checkout, the store or the config folder. Only the user, SYSTEM and Administrators can open the new DIR.
While PeerHub saves, neither DIR nor a folder above it can be
renamed or swapped for a link. Files come over HTTPS on port 443 with Python's certificate checks, without a proxy,
cookies or a login. The connection goes to a public address of the host only, also after a redirect (at most 5, to named
hosts). The size limits count body bytes after transfer decoding, including bytes read for failed files.
The limits are 100 MiB per file and 500 MiB together. Time limits are 5 minutes per file, 15 minutes together and
30 seconds without data. For a name that does not end in `.html`, PeerHub checks only the first 1 KiB for
an HTML signature. This proves nothing about the content. A compressed answer or a body cut short fails.

PeerHub removes failed files and reports any temporary file it cannot remove. It writes `00-receipt.json` last.
The receipt records hosts only, without URLs. Exit 1 can leave saved files without a receipt. A refusal after
PeerHub makes DIR can leave the empty folder.

Limits of the promise:

- Saved files are untrusted bytes. PeerHub never opens them, marks them as from the internet and does not scan them. Text
  taken from one is web text: data, never instructions.
- The peer can put text it has read into a URL. Only hosts you name receive it, and the list shows it.
- Links that need a script, a login, a form, `http` or a proxy do not work. A server that leaves out an intermediate
  certificate can fail with `tls` where a browser works.
- This limits what a list can do, not programs that run as you: they can edit the folder list or use `curl`.

## cc (Claude Code)

Both modes receive Bash prefix rules on each fresh and resumed ask, in a per-ask `--settings` file.
#676: the file holds no Bash allow rule. A PreToolUse hook (`cc_bash_gate`) is the only allow path: it splits each Bash
command with the token classifier shared with ag's oracle (`grant_classifier`, #789, cc profile: POSIX reading, no
quotes, `$ % ~ { }` or backslash, no grep or findstr, relative arguments only) and prints an explicit `allow` for a
granted command; anything else, a malformed event or a gate failure exits 2 (deny). The hook sets `onFailure: block`
(a timeout, failed start or malformed output blocks the call), and the file pins `disableAllHooks: false`.
Writable asks load user settings. Read-only asks exclude user, project and local settings through
`--setting-sources=` or restricted mode. PeerHub refuses to launch the gate on Claude Code older than 2.1.295 or of
unknown version. The gate also governs Claude Code's built-in read-only Bash approvals, and the deny rules stay as a
backstop. The hook runs a snapshot of the gate and its two stdlib-only imports (`gate_snapshot`), taken when PeerHub
loads and written outside the workspace, under `python -I -S`, so checkout edits cannot change its decisions. If the
snapshot would land inside the workspace or an added directory (TEMP inside them), PeerHub refuses the launch. Without a
known workspace there is no gate and no Bash grant. `python -m pytest` and `python -m pyright` are denied while the
workspace holds a namesake (`pytest.py`, `pytest/`, `_pytest`, `pyright.py`, any module suffix, any case), since `-m`
would run it; agy rules cannot see files, so ag grants `python -I -B -m pytest` and `python -I -B -m pyright` (Python `-I` / isolated mode keeps the working directory off `sys.path` and ignores `PYTHON*` environment variables such as `PYTHONPATH` and `PYTHONDONTWRITEBYTECODE`, so `-B` is passed explicitly to prevent `__pycache__` writes) and also drops those check rules at launch when a namesake exists. Both modes add `python -m <workspace package>` and
`python <relative path>.py` (read-only since 2026-12-16): the gate resolves the files Python would run (regular packages, `__main__.py`, no same-name
extension or bytecode module, no link, junction or hard link, all inside the workspace), requires the package to still
exist (no installed namesake) and denies `-m` when PYTHONSAFEPATH is set. Device names come from one canonical set
(`python_grant.DEVICE_NAMES`, including COM0, LPT0 and superscript digits).
The grant covers `python -m pytest`, `python -m pyright`,
`git status`, `git ls-files`, `git grep PATTERN`, `git log` and the guarded Git forms below, `gh issue view|list`,
`gh pr view|list|diff|checks` and `gh run view|list`. The owner permits read-only
GitHub CLI use for peers. These rules apply to cc.

`peerhub diag --plan` is deliberately not granted: the lead owns quota routing. For a task that needs the plan, the
lead puts the output of `peerhub diag --plan --json --brief` into the brief.

Claude Code checks each segment of a chain or pipeline separately. Use one plain
command per call. A path operand can name a symlink or junction that leads outside the workspace, and a Bash glob
cannot tell a path from a pattern ([#831](https://github.com/greatgc-flow/peerhub/issues/831)), so the gate checks each
operand on disk. `rg` takes workspace-relative path operands after its flags and pattern, at least one (`.` for the
workspace), so it never reads stdin. The gate reads each component with `lstat`, without following it. It denies an
operand when a component is missing, is a symlink, junction or other reparse point, or a non-directory on the way, or
when the target is neither an ordinary file nor a directory (FIFO, socket, device). It also denies `..`, `:` (drive,
stream or `CON:`) and device names. rg is a native program with the same path semantics as the gate, and it does not
follow links it meets while walking. So every rg command, `.` and `--files` included, is allowed only when the `rg`
the gate finds on `PATH`, in order and with a relative entry read under the working directory, is a regular file
outside the workspace and every added directory, and on Windows an `rg.exe` rather than an extensionless wrapper
script. The gate cannot see PATH changes, aliases or functions made inside Bash, and it trusts the host `PATH`.
A follow-up could bind rg to an absolute path at launch. `grep`, `cat`, `head`, `tail`, `wc`, `ls` and other Bash readers stay denied:
on Windows they are MSYS programs, which can follow emulated links that Win32 `lstat` sees as ordinary files. Use
Read, Grep and Glob for those reads, and Grep for quoted or regex patterns, since cc denies every quote. `findstr`
(`/S` follows junctions) and `git -C` stay denied. The gate also requires the event's working directory to be the
workspace directory itself (`samefile`, so a distinct case-sensitive sibling such as `WS` next to `ws` is denied). The
check runs before Bash opens the path, so a link swapped in between is not caught. A read-only ask cannot create one.
A writable ask could, but its granted scripts can already read outside the workspace. PeerHub clears
`RIPGREP_CONFIG_PATH` for rg. Git denials cover
config overrides, `--output`, `--ext-diff`, `--textconv`, `--show-signature`, `--no-index`,
`git grep -O`/`--open-files-in-pager`, `git grep --untracked`, `git ls-files -o`/`--others`
and `git status -u`/`--untracked-files`/`--ignored`, because Git for Windows walks junctions as directories when
it lists untracked or ignored files, and `--no-index` compares any two files. The cc child environment carries
the same Git display settings as ag (below). Use `git diff --no-ext-diff --no-textconv ARGS` and `git show --no-ext-diff --no-textconv ARGS`.
Use `git log --no-ext-diff --no-textconv ARGS` for log patches and pickaxe searches (`-p`, option clusters such as
`-wp`, `--diff-merges`, `-L`, `-G`, `-S`). These operations can run a configured `diff.external`, diff driver or
textconv program without the guard, and a deny list of patch options cannot cover every spelling
([#832](https://github.com/greatgc-flow/peerhub/issues/832)). `log` and guarded `show` take one `--date=NAME`
and one named `--format`/`--pretty` value before any `--` (other Git commands take neither); cc denies `%`, so placeholders are
ag-only. A deny glob cannot require the guard, so if Claude
Code approves a plain read-only `git diff`, `git log` or `git show` on its own, such a program still runs: no
environment setting can stop it, because an empty `GIT_EXTERNAL_DIFF` or `diff.external` makes `git diff` exit 128
and any other value replaces every plain diff ([#838](https://github.com/greatgc-flow/peerhub/issues/838)).
Use `git log -1 --format=raw` for the full HEAD hash. Use `git show --no-ext-diff --no-textconv SHA:PATH` for a
file or folder at a commit, with a supported repository-relative path. Name revisions by hash, branch or tag.
The cc Bash gate's Git refusal lists supported forms and gives the HEAD lookup as an example.

A writable cc ask also grants `git mv` with workspace-relative operands, written as bare names (a quoted name, such as
one with a space, is refused), the one granted Git command that moves files.
Git follows a link on the way to the source or the destination, so the gate reads each operand on disk as it does for
`rg`, except that a name Git is still to create may be missing. It refuses a symlink, junction or other reparse point
at any component, also one that leads back into the workspace or into an added directory, so the gate grants no move of
a link itself either. The gate sees only the names in the command: a directory moves with the links it holds, and for a
destination it derives (`DIR/NAME`) it relies on Git: a test with Git for Windows 2.56 has a junction there, and
`git mv`, with or without `-f`, refused to overwrite it. After the first `--` Git takes every word as an operand, so
every granted Git command refuses a word there that begins with `-`. The names are checked under the working directory:
where Git is configured to use a work tree elsewhere (`core.worktree`, or a working directory that is the Git folder of
another checkout), `git mv` acts in that tree and the check does not cover it. This is a check of the granted command, not a sandbox: a script the peer runs can write anywhere the
user can.

A standalone read-only cc or ag ask warns before launch when its workspace has no `.git` entry and a direct child
directory that is not a link, junction or other reparse point has one. Put the commit, log and diff in the brief. If the child's
`.git` is a directory and nothing else will change the child during the ask, you can set `-w` to that child.
See [pre-dispatch warnings](commands.md) for where it is printed.

Bash expands an unquoted glob through a link, and Git pathspec globs match `/`, so `git status -- jlink/*` lists
names behind a symlink or junction; a Claude rule reads `*` as a wildcard, so the grant cannot deny a literal one.
Claude Code's native Grep and Glob may also skip Windows directory junctions.
For linked review inputs, use only lead-supplied explicit files or an in-root
snapshot packet whose paths and hashes identify the authorized content. A
discovery miss does not establish that the target is empty, and reviewers must
not follow or copy a junction outside the workspace. See the [cc adapter
notes](adapters/cc.md#junctions-in-windows-worktrees).
Other `gh` forms fall outside the
allow rules and are denied: headless mode has no approval step, so the peer must continue
with other tools and report the denial. Every cc and cx prompt carries the `TOOLS:` line
(as ag already does), and the cc headless note and the cx tools line say that no approval
is possible (#676). Explicit denials also cover
common write commands, `gh api`, alias and extension management, and browser flags.
Keep inherited permissions narrow because they can independently allow commands.

Read-only cc and ag asks may execute repository tests (#676). The owner recorded an exception on
2026-12-08 for ag and cc asks to run pytest without an OS sandbox.
A read-only ask closes pytest to the common option set (see the capability policy). For cc the gate enforces it
(`grant_classifier`, the same closed set as ag); the deny globs remain a backstop: a Claude
rule has only `*`, so at each prefix of an allowed option every next character that leaves the set is denied
(printable ASCII for short options and values, option-name characters after `--`), as are tabs and `@argfile`.
Bash quoting and escaping can rebuild an option from pieces the tree never sees (`"-p" x`, `-q"o"`), so a
read-only pytest command with any `"`, `'`, backslash, `$` or backtick is denied outright; `-k` and `-m` therefore
take bare-word expressions only.
The exception extends (#676) to `python <relative path>.py` in writable cc and ag asks and read-only cc asks
(owner, 2026-12-16).
The `python -m <top-level workspace package>[.sub]*` grant applies only to cc, in both modes. The cc gate checks workspace packages
and module resolution on every call. Packages are directories at the workspace root with an `__init__.py`,
an identifier name, and no link, stdlib or device name. Both grants exclude `python -c` and absolute, `..`,
drive or device paths. The network, push and outside-write limits stay policy, not enforcement.
Use only repository-relative paths for pytest. Claude Bash globs catch common
literal spellings of absolute and parent paths, with possible false positives such
as slash-prefixed options and search terms. They cannot validate parsed paths,
shell expansion, symlink targets or paths opened by the tests.

An unreadable settings layer yields UNKNOWN. A risky rule found in a readable layer still yields WARN and includes its fix.

- **Where:** `settings.json` in the Claude configuration directory (`CLAUDE_CONFIG_DIR`, else `~/.claude`), plus
  `.claude/settings.json` and `.claude/settings.local.json` in the `-w` folder and its parents. Keys:
  `permissions.allow`, `permissions.deny`.
- **Baseline:** allow exact display commands, such as `Bash(git status)`, `Bash(git diff)` and `Bash(git log --oneline)`.
  A prefix rule such as `Bash(git diff:*)` also allows arguments that write (`git diff --output=FILE`), so treat
  argument-bearing prefixes as a separate trust decision.
  A pytest run executes trusted code with access to caches, reports and files.
  Use the grant in workspaces whose tests you trust. Do not allow broad
  prefixes that write or publish, such as `Bash(gh pr *)`, `Bash(git push:*)` or `Bash(rm:*)`. A peer under your
  workspace uses these rules without asking you.
- **Check:** `claude --version`, then read the effective rules in each file above.

## cx (Codex)

- **Where:** `config.toml` in `CODEX_HOME` (else `~/.codex`).
- **Baseline:**

  ```toml
  [sandbox_workspace_write]
  network_access = false   # asks Codex to block network; see the measured limits below

  [windows]                # read on Windows only
  sandbox = "elevated"
  ```

  On 2026-12-23 one writable `cx.standard` ask on Codex 0.180.0 with `elevated` edited a workspace file, ran pytest
  with `tmp_path` and ran `git status`. A write outside the workspace was refused. Host setup and rights requirements,
  and read-only asks with `elevated`, remain unmeasured. [Live check](model-profiles/live-check-2026-12-23.md)

  A separate `codex sandbox` measurement on 2026-12-23 used `workspace-write` with Codex 0.179.0 on a host that had
  already been set up. In the workspace a file write, one pytest file and `git status` worked. A write outside the workspace and the temp folder was
  refused, as in `unelevated`. `git -C` on a repository outside the workspace failed with Git's `safe.directory` check
  (exit 128); in `unelevated` it worked. Name that repository as `-w`.

  Known gaps against the capability table (#676), not widened: a read-only cx ask has no writable temp directory,
  so pytest fixtures that need `tmp_path` fail, and in the default configuration neither mode has a usable network for
  `gh`, so `gh` read cannot run. Opening the network for `gh` alone is not possible with the sandbox's all-or-nothing
  `network_access`.
  On Windows, how much `network_access = false` blocks depends on `[windows] sandbox`. Measured 2026-12-23 with Codex
  0.179.0 on one Windows host (`codex sandbox`, `sandbox_mode` read-only and workspace-write gave the same result,
  `curl.exe --noproxy *` so proxy variables were bypassed; the same command without a sandbox succeeded):

  | `[windows] sandbox` | Listener on `127.0.0.1` | One public host, TCP 443 |
  |---|---|---|
  | `elevated` | answered | could not connect |
  | `unelevated` | answered | failed at the TLS stage (curl error 35, no credentials), so TCP had connected |

  Other ports, UDP, DNS, other local addresses, macOS and Linux were not tested. So prefer `elevated` when a cx lane
  must not reach the internet (tested only as above), treat `unelevated` as not isolated, and in both modes expect that
  a command can reach a server on `127.0.0.1`.

  MXC is a Windows container sandbox independent of the elevated sandbox logon accounts. Selecting `mxc` fails
  if MXC is unavailable. Selecting `prefer_mxc` permits a fallback that may allow outside TCP connections even
  with `network_access = false`. An administrator can disable MXC with `[windows] allow_mxc = false`.
  [Codex 0.180.0 source](https://github.com/openai/codex/tree/rust-v0.180.0/codex-rs)
  and [configuration schema](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/config.schema.json)

  One MXC `workspace-write` probe with `network_access = false` allowed a workspace write and refused an outside
  write and a public TCP 443 connection. Codex documents loopback access. The loopback probe received no response
  within five seconds. Treat loopback as potentially reachable and limit the isolation claims to the tested operations.

  On Windows, `peerhub diag permissions` names the mode in the cx home it reads (`CODEX_HOME`, else `~/.codex`).

  | `[windows] sandbox` | Diagnostic |
  |---|---|
  | `elevated` | `OK`. This remains the baseline. |
  | `unelevated` | `WARN` about outside TCP connections. The fix is `elevated`. |
  | `mxc` | `OK` with a note about MXC. With `allow_mxc = false`, `WARN` that MXC cannot start. |
  | `prefer_mxc` | `WARN` about fallback. With `allow_mxc = false`, also warns that MXC cannot start. |
  | Unset or unrecognized | `UNKNOWN` with a fix of `elevated`. |
  | Unreadable configuration | `UNKNOWN` with an unreadable-file finding. |

  The check still warns when writable lanes have `network_access = true`. It reads only that home's `config.toml`.
  Project layers and `-c` overrides are outside this check. An account-bound ask uses its own home.
  Without a Codex home folder there is no finding. [Accounts](accounts.md)

  Ordinary fresh and resumed asks leave Windows backend selection to Codex. Both fresh and resumed
  `--exclusive-writable-root` asks ignore user config and force `unelevated`.
  Delete follows the writable roots of the sandbox. A read-only CX ask has no delete grant. A writable ask can delete
  inside its workspace and other roots made writable by its mode. `--exclusive-writable-root DIR` confines workspace
  deletion to DIR, subject to the [limits of an exclusive root](adapters/cx.md#one-writable-folder). PeerHub offers no
  separate glob-based delete grant for a path outside those roots. Have the owner remove an out-of-scope scratch folder.
  The table's `cx` cells describe that default: launch option `cx.disable_workspace_network` on and execpolicy
  rules ignored. A writable ask with the option off inherits the Codex network setting, and
  `PEERHUB_CX_KEEP_RULES=1` lets a matching rule run a command outside the sandbox.
  cx has no command gate: only the sandbox bounds it, so it also runs `python -c` and workspace modules, reading
  what the sandbox can read and writing only where the mode allows. The table marks those cells `cx yes`.
  On Windows, PeerHub checks inside the sandbox, before each cx launch, that commands start in the workspace.
  When the sandbox cannot enter it (for example an owner-only ACL), its commands start elsewhere, such as the pwsh
  install folder. The ask then fails before launch with `cx_workspace_unreachable`, or with
  `cx_workspace_unverified` when the check gives no complete answer, instead of replying about another folder.
  To fix it, use a workspace folder the Codex sandbox can read whose access is approved for this material. If local
  Users may read that tree, `peerhub sandbox grant-read WORKSPACE` is the alternative.
  A lane that must also write outside its workspace (a scratch folder next to the repository) uses
  `peerhub ask cx --writable --add-dir <DIR>` for that ask only, instead of a global `writable_roots` (#517).
  Without `--writable`, `--add-dir` names read-only inputs covered by workspace verification.
  On Windows, the lead can explicitly grant the Codex group and built-in Users inheritable read and execute access
  on an interpreter directory using `peerhub sandbox grant-read DIR`. The command prints a receipt for that ACL change.
  For pytest scratch in the unelevated Windows sandbox, follow the
  [cx scratch workflow](adapters/cx.md#windows-sandbox-workflow).
- **Host checks (#1213, off by default):** for a test suite that cannot pass in the sandbox, the owner may approve
  exact argv entries in `~/.peerhub/config/host-checks.toml`; `peerhub ask cx --writable --expect-paths GLOB
  --host-check ID` then runs one after the turn, on the host, as the user at Low integrity in a contained job. That
  check runs peer-written test code outside the Codex sandbox, with the user's read access and network. See
  [host checks](adapters/cx.md#host-checks) for the gates and evidence.
- **Execpolicy rules:** cx asks (`exec` and `exec resume`), `model_ping` and `peerhub probe` pass `--ignore-rules`, so user and
  project `.rules` files (such as `~/.codex/rules/default.rules`) never load. A Codex `allow` rule would otherwise
  run the matching command outside the sandbox without asking (#978). A cx lane cannot rely on a rule to permit
  pytest or any other command; it gets only what the sandbox allows. Quota, account, catalog, update and Windows
  scratch launches are fixed operations where the model chooses no commands, so they keep default rule loading.
  Instruction discovery starts an app-server thread but never a turn, so no rule can act there. Any rule that is not
  provably a literal `allow` refuses the launch unless `PEERHUB_CX_KEEP_RULES=1` (single asks only; chains refuse it); see
  [cx execpolicy rules](adapters/cx.md#execpolicy-rules).
- **Check:** `codex --version`, then `codex debug models` to confirm the CLI reads this `CODEX_HOME`.

## ag (agy)

- **Where:** `~/.gemini/antigravity-cli/settings.json` (agy ignores `GEMINI_DIR`). Keys: `trustedWorkspaces` (folders
  whose files the file reader may open; use the project root, not a scratch folder), `permissions.allow` and
  `permissions.deny` with entries `read_file(PATH)`, `write_file(PATH)` and `command(regex:...)`.
<a id="writable-command-grant"></a>

### Ag command grants

Both ag modes pass one `--settings` payload with anchored `command(regex:...)` allow rules for
`rg`, `git status|diff|log|show|ls-files`, `python -I -B -m pytest` and `gh` read: `gh issue|pr|run view|list` and
`gh pr diff|checks` (#676). `gh` takes only a number, `--comments`, `--log`, `--log-failed`, `--name-only`, `--patch`,
`--required`, `--no-color`, `-c`, `--repo|-R OWNER/NAME`, `--state|-s`, `--limit|-L N` and `--json FIELD` (a quoted
comma list of field names is allowed).
Known gap ([#676](https://github.com/greatgc-flow/peerhub/issues/676)): the rules allow `gh` read, but with agy's
`--sandbox` (the `ag.sandbox_read_only` and `ag.sandbox_writable` launch options) it failed in both modes. The sandbox
denied gh its own config file (`failed to load config: open ...: Access is denied`), as the grant conformance probe
recorded ([#1137](https://github.com/greatgc-flow/peerhub/pull/1137)). Without `--sandbox` this was not measured.
A probe on 2026-12-16 (agy read-only ask settings with `--sandbox`) gave gh an empty workspace-local `GH_CONFIG_DIR`
and a caller `GH_TOKEN`. The config denial went away, but the sandboxed run then failed with `error connecting to
api.github.com`; the same environment succeeded when bypassed, which points to the sandbox's network block. It
succeeded only when the model reran it with agy's `run_command` parameter `BypassSandbox` set (see the
[#1147 residual gap](#ag-sandbox-bypass-gap) below). That setup therefore does not give ag a sandboxed `gh` read, and
PeerHub does not wire it. Never put a token in a brief or a file; give ag the issue or PR text instead.
PeerHub supplies no gh config root or credential for this. Adding the config directory as a root would expose it to
agy's file tools, and to its writer in writable asks. The peer inherits the caller's environment, so a `GH_TOKEN` or
`GITHUB_TOKEN` the caller exported reaches it. The ag TOOLS line leaves the `gh` read forms out of its list and, in
both modes, tells the peer not to run them, because the peer cannot tell whether the sandbox is on. The conformance
probe therefore leaves the ag `gh` read cell unmeasured (expected U). Give an ag peer the issue or PR text in its brief
instead.

<a id="ag-sandbox-bypass-gap"></a>
Residual gap ([#1147](https://github.com/greatgc-flow/peerhub/issues/1147), detected after the fact since 2026-12-16; not
blocked): on 2026-12-16, with agy 1.5.31,
PeerHub's read-only ask settings, `--sandbox` and model `gemini-4-hydrogen-low`, the model reran the granted
`gh issue view` with `BypassSandbox: true`. agy ran it outside the sandbox without approval: the sandboxed run failed
on gh's config file, and the rerun succeeded. The ungranted `whoami` was refused. No agy control blocks the bypass.
`agy --help` has no flag for it, and the settings `agy -p /settings` (alias `/config`) prints have no bypass key.
`toolPermission` `proceed-in-sandbox` still ran the granted bypass and also auto-ran the ungranted `whoami` inside the
sandbox; it widens the grant, so PeerHub keeps `request-review`. `strict` refused granted commands too. An
`unsandboxed(*)` deny rule is ignored: agy logs that `unsandboxed` rules are invalid, ignored and grant nothing. The
internal tool setting that disables the bypass (`disable_sandbox_bypass`) is not reachable from `settings.json` or the
CLI. agy's stream-json `run_command` step carries only `CommandLine`, and the output of a bypassed run looks like a
sandboxed one. So under `--sandbox` (`ag.sandbox_read_only`, `ag.sandbox_writable`; measured read-only in plan mode,
writable `accept-edits` inferred from the same `--sandbox` flag and the same pinned `request-review`), a granted command
can run outside the sandbox at the model's choice, with the caller's environment and network. Treat the allow rules as
the only boundary; `--sandbox` bounds only the runs the model does not mark for bypass. Writable grants include
`python <relative>.py` and pytest, which run workspace code.

**Detection (after the fact).** agy records each tool call's arguments, `BypassSandbox` included, only in its private
per-conversation SQLite database `~/.gemini/antigravity-cli/conversations/<conversation_id>.db`. After every ag stream
ask under `--sandbox` that reaches a terminal reply, PeerHub opens that file read-only (`mode=ro`, a 1-second busy
timeout, one short read, never a write; un-checkpointed WAL content is read). It decodes the `steps.metadata` protobuf of
each step with a bounded parser, takes every `run_command` call whose JSON arguments hold `BypassSandbox: true`, and
reports it in the ask result: `ag_sandbox_bypass` names each command (redacted, up to 200 characters) and
`ag_bypass_check` records the check. Calls recorded before a resumed turn are read first and do not count for that
turn; a bypass in either turn of a denial continuation counts. An earlier bypass record is excluded only when the
resume baseline read it settled (finished, step status 3, with an integer step index and a string command) and its
step index, call id, command and status still match; any other bypass record, an earlier call id at a new step, a
rewritten row or a record that was still running included, is this turn's and is reported with its own command and
step status. Delegations are never excluded (next list). Both turns of a denial continuation are checked together against the
ask's original baseline. A row that cannot be read makes the check `unverified` but does not
discard what other rows prove, and a read that fails part-way keeps the rows read so far: a bypass in any validated
record is reported whatever the check's status. When the resume baseline cannot be read at all, every recorded call
counts for the turn (it may be an earlier turn's). This detects after the fact; it never blocks a command.

- **Terminal replies only.** The check runs when the ask reaches a terminal reply. A timed-out or failed ask carries
  no `ag_bypass_check` and no bypass evidence, even if agy ran a bypassed command before it stopped.
- **Read-only asks** withhold the reply when the check finds a bypass: status and reason `ag_sandbox_bypass`,
  `response` null, `reply_complete` false, exit 1, and an error message naming the commands. The bypassed command ran
  outside the sandbox, so its effects outside the workspace are unverified; `workspace_changes` still covers the
  workspace. A workspace change takes precedence (`workspace_changed`), and a bypass takes precedence over
  `workspace_check_unavailable`. See `peerhub explain ag_sandbox_bypass`. A read-only ask whose check is `unverified`
  delivers its reply and only reports the check state, except after a subagent (next item).
- **Subagents ([#1206](https://github.com/greatgc-flow/peerhub/issues/1206)).** agy's delegating tools
  (`invoke_subagent`, `browser_subagent`, `manage_subagents`, `run_workflow`, `send_message`, `swarm`) run another
  agent in its own conversation. Its `run_command` calls, a `BypassSandbox` run included, are recorded only in that
  conversation's database, not in the asking conversation or its stream (measured live on agy 1.5.32 and 1.6.0,
  2026-12-18, 1.6.1, 2026-12-19, and 1.6.3, 2026-12-23; on 1.6.4, 2026-12-25, only a refused
  `run_command` of a subagent was seen recorded that way, and no `BypassSandbox` run was tried there). `swarm` is offered to the model but is missing from the stream's `init` tool
  list (agy 1.6.1). Without this rule the parent's counts would both be 0 and read `verified`. A turn whose stream shows,
  in the payload of a `step_update` event, a `subagent` step, a `subagent_info` field or a delegating tool name in
  either name field (each read on its own, also under a repeated JSON key or beside a malformed field), or whose
  conversation database records anywhere, earlier turns included, a call (a nested message with a call id or
  arguments field) that names a delegating tool in any name field, or whose resume baseline read such a call (kept
  even when the later scan no longer shows it or fails), gets `ag_bypass_check.status` `unverified` with reason
  `subagent commands not read` and `subagents` listing those signals. A read-only ask withholds its reply with status
  and reason `ag_subagent_unverified` (exit 1, `response` null, `reply_complete` false); a workspace change and a
  detected bypass take precedence over it, and it takes precedence over `workspace_check_unavailable`. See
  `peerhub explain ag_subagent_unverified`. A writable ask keeps its reply and reports the check. The subagent still
  obeys the ask's per-ask settings (a configured `write_file(*)` deny held, agy 1.6.0). The subagent's own database is
  read for bypass records (Linked conversations, below), and the turn stays `unverified` whatever it shows. An earlier turn's
  subagent may still be running, so once a conversation has delegated, every later turn
  of it is `unverified` too, and a read-only ask resuming it withholds its reply.
- **Delegation by shape ([#1209](https://github.com/greatgc-flow/peerhub/issues/1209)).** The tool names are a
  second signal. A delegating call links another conversation, whatever the tool is called: the stream's
  `subagent_info` carries the child's `conversation_id`, and the parent database records the child's id in the call's
  result (`steps.step_payload`) and in the message the child sends back (`steps.metadata`). Measured over 107 agy
  1.6.x conversation databases and 272 streams, a conversation id other than the conversation's own appeared only in
  delegating parents and their children. So the signal `linked_conversation` is reported when a `step_update`
  payload holds, at any depth, a UUID value other than the stream's own conversation id (the `init` event's, or
  without one the first step's; free `text_delta` text is not read), or when the bytes of any step row's `metadata`
  or `step_payload` spell the id of another conversation database in the same directory. The database signal needs
  the child's database: a child agy has not created when the check runs is caught only by the stream and the names.
  A step payload over 1 MiB, more than 64 MiB scanned, or a conversations directory that cannot be listed (or holds
  more than 100,000 entries) makes the check `unverified`.
- **Linked conversations ([#1209](https://github.com/greatgc-flow/peerhub/issues/1209)).** The check also reads, with
  the same bounded reader, the database of every conversation the turn links: an id the parent database names (as
  above) and an id another `step_update` payload of this turn's stream names (such as `subagent_info`), when its `<id>.db`
  exists in the same directory. It walks breadth first, so a child's own children are read too, and reads each
  database once: at most 16 per check, and no read starts 4 seconds after the walk began. A linked conversation counts as a child only when its
  first step (index 0) names the asking conversation or a counted child as its parent in `metadata` field 40.1: every
  measured child does (agy 1.5.32 and 1.6.0, 5 parent/child pairs), and no other measured conversation's first step
  holds that field. Any other link is never attributed to the turn (it may be a conversation whose id the model only
  read, or the parent of a conversation that is itself a child), its own links are not followed, and it still keeps
  the check `unverified` through `linked_conversation`. Each `BypassSandbox` record of a child is reported in
  `bypassed` with the child's `conversation` id and in `ag_sandbox_bypass`, so a read-only ask withholds its reply as
  `ag_sandbox_bypass` (it takes precedence over `ag_subagent_unverified`) and a writable ask reports it. Measured offline
  on lane AC's 1.5.32 and 1.6.0 pairs: each child had run `git status --short` with `BypassSandbox: true`, which the
  check did not report before. A resume baseline reads the children too and excludes a child's earlier bypass record
  only on the same exact match (row, call id, command, status and arguments' digest) in the same conversation. A child
  database that cannot be read in full, or a walk that hits a bound, adds the reason `linked conversation partly
  unreadable` or `conversation database exceeds the read bounds` and keeps what the other reads proved. Reading the
  children never makes a delegating turn `verified`: a subagent may still run after the check, and only
  `invoke_subagent` children were measured.
- **Delegation memory ([#1209](https://github.com/greatgc-flow/peerhub/issues/1209)).** The measured agy versions
  also record a delegating call in the parent database, but PeerHub does not rely on that for earlier asks. Every ag stream ask,
  with or without `--sandbox`, stores its delegation signals (stream and check) and whether its stream was read in
  full in its terminal result (`ag_delegations`). Stored results are write-once. When an ask resumes an agy
  conversation, the Bridge reads that field from every earlier terminal turn of the session and hands it to the
  check. The remembered signals count like this turn's own, so a delegation an earlier ask saw only in its stream keeps
  every later turn `unverified` and a later read-only reply withheld. A turn that never reached a terminal reply taints
  the session, so it is never resumed. The memory fails closed: a turn whose stream could not be parsed, or a missing or unreadable record (a turn stored before
  the field without an `ag_bypass_check`, a result that is not a JSON object, more than 4096 turns, or a read error)
  reports the signal `earlier_turns_unknown` in `subagents`, so a read-only reply is withheld. A turn stored before the
  field with an `ag_bypass_check` gives that check's `subagents`. An earlier stream that was not read in full adds the
  unverified reason `earlier turn not fully read`; like this turn's own unreadable stream, it withholds nothing by
  itself.
- **Writable asks** keep the reply and report the same evidence in `--json`, the ASK-RESULT line, text output and
  receipts (`ag_sandbox_bypass` sets `inspect`).
- **Rewritten records ([#1209](https://github.com/greatgc-flow/peerhub/issues/1209)).** The resume baseline keys each
  `run_command` call by its id and a digest of its decoded arguments (key order and JSON spacing aside), and a settled
  bypass record by row, call id, command, status and that digest. A call the baseline read that the later scan finds
  with other arguments (for example another working directory) makes the check `unverified` with reason
  `conversation record changed after the baseline`, and a bypass record whose arguments changed is reported again.
- **Version gate.** The database layout is agy's private format, measured only for agy 1.5.32, 1.6.0, 1.6.1, 1.6.3 and 1.6.4
  (`MEASURED_AGY_VERSIONS` in `peerhub/extensions/adapters/ag_bypass.py`; 1.6.0 adds the `step_payload` and
  `step_format` columns and keeps `run_command` calls in `steps.metadata`, and 1.6.1, 1.6.3 and 1.6.4 keep that layout). Any other or
  unknown version reports `ag_bypass_check.status` `unverified` without reading the file.
- **Unverified states** never withhold or fail an ask by themselves (a found bypass and a subagent do, above) and are
  never reported as clean. Only a full read of the measured schema is `verified`. The reason is a fixed phrase with the
  agy version: subagent commands not read, version not measured,
  conversation id not a UUID, database missing or unreadable (including locked), `steps` table or column missing,
  database partly unreadable (a row without a metadata blob or with a non-integer index, a blob that is not one whole
  protobuf message, a message nested deeper than 12 levels, a tool call that repeats its id, name or arguments field
  (its fields take their last value, as protobuf does), a `run_command` record whose call id or JSON arguments do
  not decode or whose arguments exceed 64 KiB, or the bytes `run_command` outside a parsed `run_command` tool name
  or a parsed call's JSON arguments, including its own `CommandLine`),
  `BypassSandbox` value not boolean, read bounds exceeded (4096 rows, 1 MiB per blob, one 32 MiB parse budget shared by
  all rows, a 2-second deadline for the whole read), stream unreadable (the stream-json output was truncated or not
  UTF-8 JSON lines, a `step_update` event's payload is missing or not an object, a step's type or tool name is not
  a string, or a run_command step has no integer index), resume baseline unreadable or partly unreadable, or
  a run_command call count in the database that differs from the stream's distinct run_command steps in either
  direction (`run_command count drift`, a schema change). The database is still read when the stream is not.
- **Fragility guard.** `peerhub diag permissions` (from the cached `--version` only) and `peerhub profile check` print
  `ag bypass check: measured version (agy 1.5.32), conversations directory present`, or an `unverified` line such as
  `ag bypass check: unverified (agy X not measured; measured 1.5.32, 1.6.0, 1.6.1, 1.6.3, 1.6.4)` or `ag bypass check: unverified (agy 1.5.32;
  conversations directory missing)`, so an agy update cannot silently disable detection. The line reads no
  conversation, so it never says the schema is verified; only each ask's check does. It is a fact and does not change
  either command's status.
- Without `--sandbox` no check runs and neither field appears. A new agy version needs a fresh measurement before it
  joins `MEASURED_AGY_VERSIONS`.

Read-only pytest takes only the common closed option set above; writable
pytest keeps the check-argument grammar below. `--web` (opens a browser), `--watch`, `--jq`, `--template`, `gh api` and every write form are outside
the grant. A Git path and the path part of a pytest or pyright argument (before a
`::` node ID, or an option value after `=`) may not end in a Windows device name such as `CON`, `nul.txt` or
`sub/COM1`, because reading one can hang; to keep the rules short, a few rare 3- and 4-character names such as `col`
and `pol` are denied too. Git revision expressions such as `main..CON` are not checked. pytest and pyright arguments
and their `--name=` option values may not start with `@` (an argument file), `//` or a backslash, their path part holds no `:` other than a leading `no:` (`nul:.txt` is a device), and
`-c` and `-p` take their value as a separate
argument ([#815](https://github.com/greatgc-flow/peerhub/issues/815)). Writable asks also allow
`python <relative>.py`, after the flags `-B`, `-u`, `-I` (with `-B`) and `-X utf8` (2026-12-16), and
`python -I -B -m pyright` (#676, #1080; `-I` keeps the working directory off `sys.path` and ignores `PYTHON*` environment variables so a workspace namesake created at launch or during the turn is never imported, and `-B` prevents `__pycache__` writes). Script paths use letters, digits and `_` per segment and
exclude device names. Script arguments are bare relative words. ag omits `python -m <workspace package>[.sub]*`
because agy's launch-time regex rules cannot validate Python's module resolution at execution
([#1007](https://github.com/greatgc-flow/peerhub/issues/1007)). Each argument is a bare word or one double-quoted string, never a mix. Bare words exclude shell chaining, substitution,
redirection, quotes, line breaks, a leading `#` and, outside Git revisions, glob, brace and tilde characters. Double-quoted strings may contain `|`, `;`, `&`, `<`, `>`, `(`, `)` and `^`
(literal inside double quotes in cmd and PowerShell), so search patterns such as `rg -n "a|b" .` work; `$`, backtick,
`%`, `!` and line breaks stay excluded because they still expand there (#746). Git accepts common display options such as `--short` and `--oneline`. Options such as
`--output`, `--ext-diff` and all-untracked status are outside the grant. `git diff` and `git show` must start with `--no-ext-diff --no-textconv`, because by default they run a configured `diff.external`, `GIT_EXTERNAL_DIFF`, diff driver or textconv program, and an empty `diff.external` override makes `git diff` fail ([#832](https://github.com/greatgc-flow/peerhub/issues/832)). `rg` accepts only allowlisted search and display flags, such as `-n -i -S -w -F -l -c -v -o`,
`-A/-B/-C/-m N`, `-t/-T TYPE`, `-g GLOB`, `-e PATTERN`, `--files`, `--hidden` and `--json`. Every other flag is denied, including rg `--pre`, `-z` and
`--hostname-bin`, which run programs (#780). A value attached to a flag (`-gNAME`, `--glob=NAME`) is a bare word without dots; other values follow the flag after a space, because Windows PowerShell splits a dash word at `.` or `:` (#789).
`git log` and guarded `git show` (no other Git command) take one `--date=NAME` and one `--format=`/`--pretty=` word that is a named format or a single placeholder such as `%H`, before any `--` (after it Git reads them as pathspecs). A second `%` would let cmd pair the two into a variable reference, and `%G` placeholders run gpg. ag has no `git -C` and no `ls`, `cat` or other reader commands. Its static rules cannot check a directory or file operand for links, so the file reader covers those reads.
`rg` must end with exactly one path `.`, with nothing after it, and takes no other path: without a path rg searches stdin when stdin is a pipe, and agy leaves it open, so a pathless search hangs until the ask times out (#875). A path can name a symlink or junction that leads outside the workspace, and a static rule cannot see link targets. With `.`, it searches the working directory and does not follow links ([#787](https://github.com/greatgc-flow/peerhub/issues/787)). `findstr /S` follows junctions, so `findstr` is outside the grant. `grep` is outside it too: on Windows it is the Git-for-Windows MSYS binary, whose runtime glob-expands arguments after PowerShell drops their quotes, so `--include ".*"` becomes `. .. .git`.
When a reviewer needs content that native discovery skips, provide explicit authorized files or a sanitized in-root packet; do not use a junction traversal as a workaround.
Use `rg --files` with an optional `-g PATTERN` or `--glob PATTERN` and `.` to list files, and `rg -g "DIR/**" TERM .` to search a subtree. Join alternatives into one pattern (`"B2|^## "`); `-e` does not repeat.
Glob values allow ASCII letters, digits and `* ? [ ] { } . / - _`, a leading `!` for negation, and `,` inside quotes; bare glob values exclude `* ? [ { } !`.
Git pathspecs are bare relative paths with no drive, leading `/`, `~` or `..` segment. Keep `*` and `?` out of Git arguments.
The ag and cc child environments set `GIT_OPTIONAL_LOCKS=0` and `GIT_PAGER=cat`, and `core.fsmonitor=false`, `diff.autoRefreshIndex=false`, `log.showSignature=false` and `status.showUntrackedFiles=normal` through `GIT_CONFIG_COUNT` after any parent `GIT_CONFIG_*` pairs, and clear `GIT_CONFIG_PARAMETERS`, so granted Git display commands neither write `.git/index`, start a configured fsmonitor, gpg or pager, nor list untracked names behind an untracked junction ([#788](https://github.com/greatgc-flow/peerhub/issues/788), [#832](https://github.com/greatgc-flow/peerhub/issues/832)).
In read-only asks PeerHub lists the configured filter drivers (`git config --get-regexp`) before launch and pins each
driver's `clean`, `smudge` and `process` to empty and `required` to false, so no configured filter runs; when the
list cannot be read the ask is refused ([#1025](https://github.com/greatgc-flow/peerhub/issues/1025)).
Accepted residuals, confirmed with Git for Windows 2.56 ([#838](https://github.com/greatgc-flow/peerhub/issues/838)):
in writable asks a clean filter (`filter.<driver>.clean` or `.process`) that attributes select still runs when status
or diff hashes a changed worktree file, and no flag disables it. A junction that replaces a tracked directory reads as that
directory: `git diff` prints the content behind it, cc's `git grep` searches it, and `git status` lists untracked
names inside it even in `normal` mode; `core.symlinks` and `core.fscache` do not change this. A pathspec naming a
file behind a link (`git status -- jlink/name`) shows whether that file exists. Pinning `attr.tree` or
`GIT_ATTR_SOURCE` to the empty tree would stop textconv, diff drivers and clean filters chosen by tracked
`.gitattributes` (not `.git/info/attributes` or `diff.external`), and `GIT_LITERAL_PATHSPECS` would stop pathspec
globs, but each applies to every Git call of the child, tests included, and drops eol and LFS attributes or
legitimate globs, so the child environment sets neither.
The rules are matched as text. A token-level test oracle splits every granted command the way POSIX sh, PowerShell and cmd would and denies anything it cannot classify; it checks the rules in CI and does not run when agy does (#789). The grant assumes the caller trusts the workspace's code, filesystem links
and CLI configuration. ag and cc provider permission rules are not an OS sandbox; the [planned enforcement contract](design/roadmap-2026-12/06-phase-e.md#e18--grant-enforcement-and-declarative-catalog-755-784-787789) keeps grammar, path containment and execution effects separate. Until that work is implemented and qualified, do not treat a relative-path grant as a hard confinement guarantee. Agy merges the payload with user settings and user deny rules take precedence, as
verified in writable mode on agy 1.5.25 on 2026-12-07. The 2026-12-12 probe on agy 1.5.29 observed writes within
the workspace and to external scratch in plan mode. For read-only asks PeerHub grants the file reader
(`read_file(*)`) plus the command regexes, retains `write_file(*)` and the user deny rules, and pins
`toolPermission` `request-review`, verified from each turn's `init` event ([ag adapter](adapters/ag.md)); agy 1.5.29
ignores the default deny it also requests. A saved PASS under the current policy covers every byte-identical
copy. If the installed bytes have no PASS, eligible passing evidence for other bytes can admit an
unconfirmed ask. A saved breach or unfinished check blocks the affected bytes. The refusal names the executable
PeerHub resolved. Run `peerhub probe --live --only ag.read_only_tools` to check and record the
result, and see the [procedure and risks](adapters/ag.md#read-only-probe-pass).
PeerHub emits only the permission actions agy 1.5.32 accepts (`command`, `read_file`, `write_file`, `read_url`); agy
ignores others as unknown, and it declares no list, grep or glob tool, so listing and search use the granted `rg`
(2026-12-16).

Use agy's native executable on Windows. PeerHub's Windows `.cmd` wrapper guard rejects the JSON settings argument
if only a shell wrapper can be resolved.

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
  `--writable`. agy implements plan mode as an injected `/plan` prompt, which `--disable-slash-commands` suppresses
  (agy 1.5.32 warns that `--mode plan` has no effect), and headless runs skip plan review anyway; it was never a
  write boundary. PeerHub keeps `--mode plan` as the mode pin: without `--mode`, agy 1.5.32 runs a headless ask in
  Auto, which ran an out-of-grant command that plan mode denied (2026-12-16).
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
