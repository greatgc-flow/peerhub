# Codex (`cx`) adapter

## Current contract

- Executable: `codex.cmd` ([observed version](../../peerhub/config_data/model-defaults.toml))
- Transport: process pipe; the UTF-8 prompt is written to standard input (`-`)
- Output: JSON Lines events; completed `agent_message` items form canonical
  text. PeerHub records
  `sub_agent_activity` in diagnostics and treats refusal evidence as incomplete.
  With `sub_agent_activity`, PeerHub reports `unsupported_event` and names the
  item type when the turn has no nonblank selected reply, withholds the reply
  if the activity record exceeds the size cap, and cannot confirm a
  sandbox-start failure for automatic retry.
- Inline prompt limit: 1,000,000 UTF-8 bytes
- Oversized evidence: rejected before spawn
- Self-update: off on every launch PeerHub makes (ask, probes, catalog and quota reads) by `-c check_for_update_on_startup=false` placed before the subcommand (the exact top-level key appears in the installed Codex 0.173.0 Windows binary's `ConfigToml` field list). The override lives in argv (`CxSpec.launch_args`, R-cli-no-self-update). `peerhub update` checks the installed version and the owner runs the update by hand.
- [Named launch options](cli-options.md#named-options) list the approved cx switches and their verification requirements.
- Structured verdicts (#979, `cx.structured_output`, default `probe`): `vote` and `review` asks pass `--output-schema FILE` to `codex exec` or `codex exec resume`, never `codex review`. FILE is `verdict.schema.json` in a per-ask temporary directory. A final message that is a schema-shaped JSON object becomes the verdict frame. Any other reply goes to the text parser.
- Fresh asks and model pings pass `--disable apps --disable plugins --disable browser_use --disable computer_use --disable image_generation --disable tool_suggest` to `codex exec`. Resumed asks pass the same flags to `codex exec resume`, whose 0.173.0 help also lists repeatable `--disable`. In the 2026-12-02 `codex exec --json` comparison on 0.173.0, the same prompt used 14,714 input tokens with these switches, down from 20,542 (28%), and returned the same reply.

Create invocations are equivalent to:

```text
codex.cmd -c check_for_update_on_startup=false -c analytics.enabled=false exec --skip-git-repo-check -s read-only --ignore-rules -c approval_policy='never' [-m MODEL] [-c model_reasoning_effort=EFFORT] -c web_search='disabled' --disable apps --disable plugins --disable browser_use --disable computer_use --disable image_generation --disable tool_suggest --json -
```

See [effective model profile settings](../config-hierarchy.md#model-profiles), the
[refresh manifest](../model-profiles/model-profiles.json), and the
[model profile refresh recipe](../model-profiles/README.md#refresh-from-installed-clis).
`python -m tools.model_ping` proves the answering model and effort (session log). Each profile has an evidence card: `peerhub explain cx.<profile>`. See [Compatibility](../commands.md#compatibility) for the deprecated Codex profile alias.

`cx.astra` is an opt-in top profile on the X-7D pool. The
[November benchmark](../benchmarks/profiles-2026-11-08.md) scored `gpt-6-astra`
45/45 at high and ultra, and `gpt-6.1-sol` 45/45 at xhigh. One [`gpt-6.2-astra` ultra PONG probe](../model-profiles/live-check-2026-12-01.md) timed out.
Since 2026-12-12 it uses `gpt-6.3-astra`, the Codex 0.177.3 default. At medium it scored 645/645 on the code tasks of the
[2026-12-22 profile matrix](../benchmarks/profile-matrix-2026-12-22.md).
Plans may omit a window (see lesson `plan-windows`).

See [packaged bindings](../model-profiles/README.md#packaged-bindings) for the `cx.effort` and
`cx.deepthink` defaults. Use `--effort xhigh` after a verified miss at high.
The [stage 2 pilot for `gpt-6.2-sol`](../benchmarks/effort-review-2026-12-02/README.md#stage-2-pilot) measured the same recall at medium, high and xhigh.

Sub-agents inside one ask use `spawn_agent` when the prompt names it and `features.multi_agent` is enabled
([lesson](../lessons.md#peer-sub-agents-inside-one-ask-peer-subagents); checked 2026-11-13 with Codex 0.167.2, not
re-checked). For long context, see [context windows](../batch.md#context-windows).

## Verify and troubleshoot

See the [shared verification and troubleshooting reference](peer-cli-reference.md#verify-and-troubleshoot)
for refresh commands and vendor limitations.

`ask --writable` selects `-s workspace-write`; fresh sessions otherwise use
`-s read-only`. Compatible continuing asks use `exec resume SESSION_ID` with
`-c sandbox_mode='workspace-write'` (or `'read-only'` when not writable) because
resume does not accept `-s`. Changing writable mode starts a fresh generation.
Codex is the only adapter providing an OS/filesystem sandbox-enforced read-only boundary.
See [tool permissions and web access](../permissions.md#web-access).

### Execpolicy rules

Asks (`exec` and `exec resume`), `tools/model_ping.py` and `peerhub probe` pass `--ignore-rules`, so
user and project execpolicy `.rules` files never load: a Codex `allow` rule would
run its command outside the sandbox without asking (#978). The fixed operations
(quota, account, model catalog, update checks and the Windows scratch probe) do
not get the flag: the model chooses no commands there, so no rule can act.
Instruction discovery (`diag instructions`) only starts an ephemeral app-server
thread and never starts a turn, so rules cannot act there either.

Because `--ignore-rules` also drops `forbidden` and `prompt` rules, PeerHub scans
before every one of those launches: `$CODEX_HOME/rules/*.rules` (else
`~/.codex/rules`; a relative `CODEX_HOME` resolves against the ask workspace, as
the child sees it) and `.codex/rules/*.rules` in the workspace and each parent
folder. A file passes only when every `decision` in it is the plain literal
`decision="allow"` (or `'allow'`); a rule with no `decision` is an allow. Any
other value, a computed, parenthesised or concatenated value, a positional
decision, `*`/`**` unpacking, an aliased `prefix_rule`, `load()`, or content that
does not parse refuses the launch and names the file. A rules folder that exists
but cannot be listed, and an unreadable, non-UTF-8 or over-1 MiB rules file, also
refuse; only a missing folder counts as no rules. Remove those rules, or set
`PEERHUB_CX_KEEP_RULES=1` to launch without `--ignore-rules`; then all your rules
apply, allow rules included, and the ask result carries
`execpolicy_rules: {"status": "kept", "reason": "PEERHUB_CX_KEEP_RULES=1"}`
(the receipt row shows `"execpolicy_rules": "kept"`). The ask opt-out requires a
single writable ask. Read-only asks refuse it before launch, and chains refuse
it at binding and at delivery.

**Approvals are off in every turn.** An approved request runs outside the
sandbox. Codex asks nobody by default in `exec`, but with
`approvals_reviewer = "auto_review"` in the user's config its own reviewer can
approve one. Measured 2026-12-22 with codex-cli 0.179.0 and a fake local model
server: a `-s read-only` turn then wrote a file outside the workspace. With
`approval_policy='never'` the same request was rejected. Model pings pass it too.
A chain also refuses to start a read-only turn without it.
The Codex 0.180.0 release notes say that eligible `workspace-write` sessions now default to automatic approval review.
The pin is meant to cover that too. One writable turn ran on 0.180.0 (2026-12-23) and a write outside the folder was
refused; the reviewer setting itself was not tested on that version.

Codex 0.175.0 help marks `-c` deprecated. PeerHub uses it for startup update
checks (`check_for_update_on_startup`) and analytics (`analytics.enabled`).
`--ask-for-approval` appears in root help, outside the `exec` and `exec resume`
option lists, so every turn passes `-c approval_policy='never'`. Those execution
commands use `-c` for reasoning effort (`model_reasoning_effort`), web search
(`web_search='live'` with a web grant, else `web_search='disabled'`, since Codex
defaults to `cached`), and the workspace network override
(`sandbox_workspace_write.network_access`). Resumes also use it for sandbox
mode and additional writable roots (`sandbox_workspace_write.writable_roots`), because `exec resume` has no
`--add-dir`. The `-c` list replaces the config's roots, so PeerHub puts the Codex
user config's roots before the ask's `--add-dir` roots when the project layer
checks find no project config (#1250, #1254). A present or indeterminate project
layer keeps only the ask's roots and records `project_roots_skipped`.

On Windows, when `CODEX_HOME` is unset, PeerHub uses `.codex` in the Windows
Profile known folder, as Codex does. If both that `.codex` and the child's
`%USERPROFILE%\.codex` exist with different `config.toml` contents or file
presence, PeerHub keeps only the ask's roots and records `config_roots_unread`.
The same fallback applies when the profile lookup is indeterminate, the user
config cannot be read, or the user `.codex` or `config.toml` is a dangling
symlink or junction (#1259).

Known limits (no wider than #1251): PeerHub reads `project_root_markers` from the
user config only, so markers set in a system-level Codex config are not seen; and
a writable root whose path contains both an apostrophe and a non-BMP character
cannot be written as a TOML literal string.

PeerHub writes these string values as TOML literal strings (single quotes). When `codex.cmd`
cannot be resolved to its Node entry point, `cmd.exe` runs it and PeerHub
refuses `"` in its arguments (#983).

A nonzero exit with the provider's cybersecurity content-filter refusal and
complete stdout showing only thread setup or no events settles as `not_executed`
with reason `content_filter`. The batch cause names the provider's filter. A turn
or item event, or incomplete stdout, keeps the result `uncertain`.

## Repeated Windows sandbox startup failures

After a Windows Codex worker exits 0 with an attributable `turn.completed`, PeerHub checks the
ordered command starts from that invocation. Two distinct trailing completions with
`item.type=command_execution`, `status=failed`, `exit_code=-1` and an exact bare launcher
line in `aggregated_output` trigger `cx_sandbox_start_failed`. The recognized causes are
Win32 1909 (account locked), Win32 1326 (logon rejected), and a setup helper that exited before
setup completed. A verified Win32 206 command-length failure is neutral. A later proven launch
clears the earlier failures. An unresolved command can hide a launch, so both qualifying starts
must follow it. Ambiguous command order or a capture gap suppresses the verdict.

December session records and the Codex `rust-v0.180.0` source confirm the three bare outage lines.
`RunnerLogonError` formats Win32 1909 and 1326 as `CreateProcessWithLogonW failed: {code}`.
`verify_setup_completed` and `setup_error.rs` produce the fixed helper error.
The process manager prefixes the outermost `err.to_string()` with `Failed to create unified exec process: `.
These three lines use fixed English and end without a working-directory suffix. Added text
or localization in another version would fall outside the exact match.

The live `--json` samples from 0.180.0 covered Win32 206 and the child controls. The
` | cwd=` suffix in the 206 sample comes from the separate `CreateProcessAsUserW` path
in `process.rs`. The JSONL captures exposed neither per-item process IDs nor durations.
The child controls included a normal nonzero exit and a launcher quotation with a line ending.
An ordinary command, wrapper or accidental child failure producing an indistinguishable event
would require a trusted discriminator. Deliberate self-imitation is an accepted fail-closed
limit because it affects only its own ask. A command crafted to emit the exact bare launcher
line and exit `-1` twice at the end of the turn triggers the verdict.

Verbose mode streams provisional Codex text to stdout during the ask. As with other late
failures, use the ask exit code and stderr to determine the outcome after live text has appeared.
The final reply file and the response in final-only and full JSON require delivered success.

Both outcomes exit 1 and carry the worker's zero exit separately. A clean read-only workspace
check settles the ask as `incomplete` with a sanitized `partial_response` of up to 4,096
characters in full JSON and on stderr in human output. Exact replay returns the saved result.
The stream is available for a later ask. Missing workspace proof or a breach takes precedence
and withholds the excerpt. A writable ask, including a false alarm, stays `uncertain` and
holds the stream. It preserves no partial reply. Inspect workspace effects before resubmitting.

| Cause | Advice |
| --- | --- |
| Win32 1909, sandbox account locked | Wait for the configured lockout interval, or 10 minutes if unknown. Do not retry meanwhile. Check for another elevated Codex home. If the stream is held, use a new --stream ID. |
| Win32 1326, sandbox logon rejected | Check for another elevated Codex home on this PC. Use one elevated home. Inspect workspace changes. If the stream is held, use a new --stream ID. |
| sandbox setup helper exited before setup completed | Check whether another elevated Codex home interrupted setup on this PC. Use one elevated home. Inspect workspace changes. If the stream is held, use a new --stream ID. |

## Windows sandbox workflow

Before a Windows ask, PeerHub checks the Codex sandbox's working directory using
`cmd.exe` at its absolute path in the directory returned by `GetSystemDirectoryW`.
PeerHub refuses the ask with `cx_workspace_unverified` if the query fails or the
system command interpreter is unavailable.

In restricted unelevated Windows environments, `ask cx --writable` can block
writes to `.git` (including branch creation and commits), venv creation, and
pip installs. Observed restrictions also include a refused sandbox proxy, unavailable GitHub credentials and about 30 seconds per shell command. Use a writable session for edits and a supervised background job for long tasks.

Observed on Windows 11 with codex-cli 0.180.0, read-only and writable alike:
with Codex `sandbox = "unelevated"`, cmd, Windows PowerShell and pwsh start, but
Git Bash fails with Win32 error 5; with `"elevated"`, all four start. The
`--exclusive-writable-root` mode always uses `unelevated`. If Git Bash fails
inside an ask, use PowerShell there. For steps that need Bash, run them in the
caller's shell, or the user may choose a Codex home with `sandbox = "elevated"`
(#1367).

For a project `.venv`, `peerhub diag --workspace PATH` checks the `home =` base
interpreter directory, and `peerhub ask cx --class implement|review` warns when
it is missing or unreadable. On Windows, grant read and execute access on that
interpreter directory to both the Codex sandbox identity and `Users`; granting
only the sandbox identity may not satisfy the restricted token. Alternatively,
recreate the venv from an interpreter readable by the sandbox. The warning
does not block the ask.

On Windows, run `peerhub sandbox grant-read DIR --json` from the lead shell to
apply the grant to the specific absolute interpreter directory. It adds
inheritable read and execute access for the local `CodexSandboxUsers` group and
built-in `Users`. The group must already exist. Use the command only for a
directory whose contents can be read by local users. Existing deny entries and
descendants with protected ACLs can still prevent access. Keep the JSON output
as the grant receipt. It records the path and ACEs after `icacls` succeeds.

For a read-only cx ask, repeat `--add-dir DIR` to name additional input
directories in the brief. PeerHub includes them in the before-and-after
filesystem check, records them with the ask and keeps the Codex sandbox in
read-only mode. Reads use the access already available to the sandbox, including
the Windows ACLs on those paths.

A read-only baseline refusal names the cause and the affected file or scanned
folder when available. For hash, pack or entry limits, copy the files needed
for review to a folder outside any Git repository and pass it with `-w`.
If PeerHub withholds a reply after detecting a workspace change, it lists
changed paths when available. Keep logs and reply files outside `-w` and every
`--add-dir`. See [read-only reviews of a checkout](../permissions.md#read-only-reviews-of-a-checkout).

In a linked Git worktree, run `git rev-parse --path-format=absolute --git-path index.lock`
to locate the lock. It normally lives in the main repository at
`.git/worktrees/<name>/index.lock`. When that path is outside the writable
grant, cx cannot stage changes or commit. The lead can stage and commit from
the same worktree in the lead's shell.

In the unelevated Windows sandbox, PowerShell pipelines that collect native-command output (`python ... | ForEach-Object`, `whoami | Select-String`) and CIM queries fail with access denied on a `\\.\pipe\LOCAL\dotnet_*` named pipe (#913). Run the native command on its own in a separate shell call, for example `python -m pytest -q --tb=line <files>`. For capture and filtering, see the [restricted Windows shell guidance](../../CONTRIBUTING.md#restricted-windows-shell-guidance).

A writable Windows cx ask gets a per-ask scratch directory without any setup:
PeerHub creates a unique child of the system temp directory, checks read/write
access through the Codex Windows sandbox, and passes the child as
`PEERHUB_TEST_SCRATCH` and as a workspace-write root on both fresh and resumed
asks. After the probe passes, PeerHub sets `TMPDIR`, `TEMP`, and `TMP` to that
directory. The Codex process itself and the sandboxed commands it launches use
this temp directory. If the probe fails, the child inherits its original temp
settings. Leave `cx.add_dir` enabled. Read-only asks receive no scratch grant.

To place scratch elsewhere (optional), set `PEERHUB_TEST_SCRATCH_PARENT` in the
lead's environment to an approved existing absolute directory outside the source
checkout and its worktrees. Use a directory with inheritable permissions and no
symlinks or junctions in its path. The same checkout and access checks apply to
it and to the system temp directory. A lead who set `PEERHUB_TEST_SCRATCH` by
hand moves that setting to `PEERHUB_TEST_SCRATCH_PARENT`.

The pytest fixtures use the child's ACL for test directories. The invocation
records the allocation name under the parent. PeerHub removes the child
after the Windows Job Object confirms that the worker and its descendants have
exited. The lead can inventory retained `peerhub-ask-*` children under the
parent after an uncertain exit or cleanup failure.

The Windows `codex sandbox` command in 0.175.0 exposes `-c`, with no dedicated
workspace-write mode or writable-root flag; 0.177.3 marks `-c` deprecated but
still applies it. The probe passes `sandbox_mode`
and `sandbox_workspace_write.writable_roots` through `-c` as TOML literal
strings (single quotes), as above. A root that contains `'` falls back to a
TOML basic string, which fails closed through `codex.cmd`. The probe requires a
successful exit and a matching nonce from the child. If allocation or the
probe fails, including when the CLI rejects the overrides, PeerHub withholds
the grant and reports scratch unavailable; a `scratch_error` note records the
error class when the probe could not start. The receipt names the reason
(`scratch_unavailable` on the line, `test_scratch` in `--json`), and so does the
notice given to the peer. In a writable lane with an eligible external
`PEERHUB_TEST_SCRATCH` grant, the pytest fixtures select a per-run base directory
under that grant, overriding any `--basetemp` option, and clean it up afterward.
Without an eligible grant, run tests that use `tmp_path` with `--basetemp` set to
a disposable child of the lane's granted writable folder. Remove that child
after the run.

Python 3.13 and later may create owner-only tempfile ACLs. A sandboxed child
running as a different principal can still be denied access to `tmp_path`.
Report each node still blocked by scratch access or placement as NOT RUN and
hand it to the lead or CI on a qualified host. Run the other targeted nodes.
Keep test shims out of the repository and leave arbitrary temp ACLs alone.

`git clone` fails in this sandbox (exit 128, Git `sh.exe`: `CreateFileMapping ... access denied`, also from a Python `subprocess`; observed with peerhub 0.30.1 on Windows 11 and Git for Windows, #547). The same command works outside the sandbox, including `--no-hardlinks` and `--shared`. A check that needs a fresh Git-backed clone, an installer drill or a hook therefore stays UNKNOWN in cx until it runs where the clone works.

Run process and scheduled-task checks in the lead's shell when the sandbox cannot enumerate them. If a cx lane cannot open the store, launch reader asks from the lead. For long asks, request checkpoint receipts and check the working tree for partial edits after a runtime error.

Start a query file with the actual task. Tell an implementer to do the work directly, without forwarding the prompt, running PeerHub or checking quota. Tell cx these constraints in the task prompt: cx edits files and runs focused
tests using an existing development venv; the moderator creates branches,
commits, pushes, and runs the full suite. Keep the sandbox restrictions in place.

## One writable folder

`peerhub ask cx --writable --exclusive-writable-root DIR "prompt"` (Windows) gives the turn one folder. DIR is the
workspace (`-w` may be left out; any accepted spelling of it is used as DIR), the ask's temp folder `DIR/peerhub-ask-HEX` is removed after the turn, and the prompt
names DIR as the delivery folder ([design](../design/exclusive-writable-root-2026-12-22.md), #1301). The store is found
from the current folder, not from DIR, which may not hold it.

The turn runs with `--ignore-user-config --ignore-rules --disable hooks` and `-c` values for a workspace-write sandbox
with no other writable root, no temp roots, no approvals and the unelevated Windows sandbox. Before it starts, one
`codex sandbox` run must write in DIR and be denied under the temp folder, or the ask ends `failed_not_started`.

PeerHub refuses with `exclusive_root_refused` and a `reason` what cannot keep the promise, for example a DIR inside a
Git checkout or holding a hard link to a file outside it (`peerhub explain exclusive_root_refused` lists every reason).
`--dry-run` shows these refusals but cannot run the sandbox check. A launcher asks
`peerhub ask PEER --capabilities --json` whether a peer has the option. Sessions with and without it are never mixed.

Limits:

- A folder that grants Everyone write access stays writable. PeerHub does not search the disk for them.
- Files on a volume without ACLs (FAT, exFAT, such as a USB stick) are likely writable. Not measured.
- Codex writes its own state in CODEX_HOME, outside the sandbox.
- There is no `workspace_changes` report, because DIR is not a Git worktree.
- Your `config.toml` does not apply; only the login is kept. Choose model and effort with `-p`, `--model` or `--effort`.
  A custom provider cannot be used. Instructions in CODEX_HOME are expected to load still; not measured.
- The network is not isolated: a command can open a plain TCP connection.
- DIR must be a folder the Codex sandbox can enter. An owner-only folder, such as one from Python's
  `tempfile.mkdtemp`, is refused before the turn.
- PeerHub must be able to start Codex itself. An install that it can only start through a `.cmd` or `.bat` script
  (pnpm, for example) is refused, because such a script can start a program that a turn put in DIR.
- Two asks may use one DIR at a time only if the launcher accepts that each can change the other's files.

`tests/communication/adapters/test_exclusive_root_codex.py` repeats the sandbox measurements with the installed Codex
against a local fake model server, without quota. Run it after a Codex update. It passed on codex-cli 0.180.0 on 2026-12-24,
where a [live check](../design/exclusive-writable-root-2026-12-22.md#live-turns-2026-12-24) on one Windows 11 host also
found that a first and a resumed exclusive turn (`unelevated` sandbox) wrote in DIR and at none of the four targets tried outside it.

## Host checks

Some test suites cannot pass inside the Codex Windows sandbox: a test that checks that its storage folder is private
fails because the sandbox adds its own entries to every folder it can write (#1213). A host check lets PeerHub run
one owner-approved command on the host after the cx turn and record the result on the ask. It is off until the owner
writes and approves an entry, Windows only, and for single writable cx asks (chains and batches refuse it). The
design record (PR #1227) lists the threats and the owner decisions.

```text
peerhub ask cx --writable --expect-paths "src/pub/**" --expect-paths "tests/test_pub.py" \
  --host-check pytest-node --host-check-arg node=tests/test_pub.py::test_private_dir --query-file brief.md
```

The owner writes the allowlist only in the user config folder, `~/.peerhub/config/host-checks.toml` (or
`PEERHUB_CONFIG_HOME`), never in a workspace:

```toml
version = 1
[[repo]]
root = 'D:\Cognia\workspace'                  # the main checkout; checks run in its registered linked worktrees
[[repo.check]]
id = 'pytest-node'
argv = ['D:\Cognia\_sys\venv\Scripts\python.exe', '-B', '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
        '--confcutdir={workspace}', '--rootdir={workspace}', '{node...}']
slots = { node = 'workspace_test_path' }      # {node...}: one or more caller values; {node}: exactly one
env = ['COGNIA_TEST_PROFILE']                 # extra names copied from the caller's environment
timeout_seconds = 600
appdata_in_scratch = true                     # point LOCALAPPDATA and APPDATA into the check scratch
```

Then `peerhub host-check approve` records the digests of the file and of each program, its venv base interpreter
and the `*.pth`, `sitecustomize.py` and `usercustomize.py` files of its site-packages. Every later edit refuses the
check with `allowlist_changed` until the owner approves again. `peerhub host-check list`, `show ID` and
`verify ID -w WORKSPACE --host-check-arg NAME=VALUE` print the entries and run every static check without running
anything.

The rules, each refused or skipped with a reason that `peerhub explain host_check` lists:

- The peer never names the command. `{workspace}` is the resolved `-w`; a slot takes only caller values of its type,
  and `workspace_test_path` accepts a workspace-relative `/` path or pytest node ID of plain names, with no link,
  junction, `..`, drive, `:` stream, device name, leading `-` or `@`, dot folder or virtualenv folder.
- The program is an absolute `.exe` path outside every writable root of the ask; `.cmd`, `.bat`, `.ps1` and similar
  programs are refused. The allowlist and approval files are refused when they or a folder above them is a link, lies
  under a writable root, or can be written by anyone but the user, SYSTEM, Administrators and TrustedInstaller
  (Windows itself). They are also refused while another program holds them open for writing. The config home must be
  an absolute path on a local drive, not a network one. A refusal for access rights lists up to three paths and
  three accounts per path, with separate counts for omitted accounts and paths.
- The workspace must be a linked worktree registered in the entry's `root` Git folder, and that Git folder must lie
  outside every writable root (`git_dir_writable`): a main checkout's `.git` is writable by the peer, so it could
  move the `HEAD` that becomes the trusted base. The workspace's own `.git` file is never trusted. Git runs by its
  absolute path from `PATH` entries outside every writable root, from its own folder.
- A pytest entry must pass `--confcutdir={workspace}` and `--rootdir={workspace}`, so pytest reads no configuration
  above the workspace. An `--add-dir` that contains the workspace is refused (`add_dir_contains_workspace`), and so is
  a site-packages `*.pth` line or `__editable__` finder of the program that points under an `--add-dir` root.
- Before the peer starts, PeerHub records the commit `HEAD` names. After the turn, and only when the peer's process
  tree exited, it re-hashes that commit's trees itself and compares the whole workspace with them: the check is
  skipped when a tracked file outside `--expect-paths` differs, an untracked importable or runnable file (`.py`,
  `.pyd`, `.dll`, `.exe`, `.cmd`, `.bat`, `.ps1` and similar) lies outside them, an
  execution-config file (`conftest.py`, `pytest.ini`, `pytest.toml`, `pyproject.toml`, `setup.cfg`, `tox.ini`, `*.pth`,
  `sitecustomize.py`, a `pytest` namesake, a `python*.exe`) is untracked, ignored or changed anywhere, or an
  untracked link or junction exists.
- A host-wide lock skips the check (`cx_ask_live`) while another writable cx ask of this user is live, and new
  writable cx asks wait until the check ends (at most 15 minutes, then they end `failed_not_started` with
  `host_check_running`). Codex runs started outside PeerHub are not seen.
- The check runs from a duplicate of the user's token lowered to Low integrity, suspended, in a kill-on-close job,
  with only its standard handles. Its environment is built from a fixed list plus the entry's `env` names; `PATH`
  drops entries under writable roots and `NoDefaultCurrentDirectoryInExePath` keeps the workspace out of program
  lookup; `TEMP` and `TMP` (and with `appdata_in_scratch`, `LOCALAPPDATA` and
  `APPDATA`) point into a per-check folder outside every writable root with a private ACL and a Low label, removed
  afterwards. `PYTHONSAFEPATH`, `PYTHONDONTWRITEBYTECODE`, `PYTHONPYCACHEPREFIX`, `-p no:cacheprovider` and
  `PYTEST_DISABLE_PLUGIN_AUTOLOAD` are set, so pytest loads only the plugins the entry names with `-p`.
  At Low integrity the check cannot write the workspace, the venv, the profile, the store or the allowlist, and is
  refused most process launches outside the job; it can still read the user's files and use the network
  (`network: not_restricted`).

The ask's `host_check` field records the entry ID, the allowlist and program digests, the base commit, the tree
digest, the argv with the workspace shown as `{workspace}`, the integrity read from the child's own token and, per
attempt, the exit code, timeouts, whether the job emptied, 4 KiB output tails and whether HKCU Run keys or scheduled
tasks changed. `status` is `pass`, `fail`, `skipped`, `refused` or `uncertain`; a delivered reply keeps exit 0 and
anything but `pass` sets `inspect`. `--host-check-retries N` (0 to 3, default 0) resumes the same cx session with a
failed check's sanitized output tail and checks again, within the first ask's total limit and quota gate, gated
against the first launch `HEAD`. The final ask result combines workspace evidence from every turn that started.
A missing comparison makes the merged evidence partial. If no edits were seen in a partial comparison, compact output
shows `changed=?` and JSON reports an unknown count. If the last retry gives no reply or never starts, the workspace
notice and receipt still reflect earlier turns.
