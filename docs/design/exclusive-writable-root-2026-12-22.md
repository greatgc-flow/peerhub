# One exclusive writable folder for an ask (#1301)

Status: approved for implementation (63, 76, then 92; the last minor points are in the text). Scope: cx on Windows.

## Problem

A launcher gives a peer one folder for scratch and delivery and must know before dispatch that the peer cannot write elsewhere.
Today a writable cx ask can also write to roots from the user's `config.toml`, to `--add-dir` roots and to a temp folder. In one
reported ask the peer put its result in the temp folder, because both places were writable.

## Measured (2026-12-22, Windows 11, codex-cli 0.179.0, unelevated sandbox)

**Real `codex exec` turns against a fake local model server** (no provider, no quota, private CODEX_HOME). The user config named
an extra root, an MCP server, a notify command and hooks. Each turn tried a command and a patch in every place, and one
command with `sandbox_permissions: require_escalated`.

| Turn | Written | MCP, notify | Escalated command |
|---|---|---|---|
| Today, first and resumed | root, configured root, shared temp; by command and by patch | started | rejected, no reviewer |
| Exclusive settings, first and resumed | root only, by command and by patch | not started | rejected by policy |

The exclusive turns ran after today's turns in the same CODEX_HOME, on the same folders.

- With a trusted `.codex/config.toml` and `hooks.json` in the root, today's settings started that MCP server and those hooks. The
  exclusive settings started neither. A hook from CODEX_HOME ran only with `--dangerously-bypass-hook-trust`, and not with
  `--disable hooks`.
- `codex sandbox` with the same `-c` values also denied the parent, a junction to a sibling, a folder open to Authenticated Users,
  the home folder, LocalAppData, `C:\Windows\Temp`, ProgramData, and `.git` at the top of the root. This stayed so after a run
  that had the parent as its workspace. A folder that grants **Everyone** write access was writable.
- A hard link present in the root before its first sandbox run let the command change the outside file. One added after that run
  was denied. The command could not create one to an outside file.
- The network is not isolated. In test 7 a command in an exclusive turn connected to a local listener, first and resumed.
  With `network_access=false` in the same `unelevated` mode a TCP connection to a public host on port 443 also succeeded
  (Codex 0.179.0, 2026-12-23, see the cx section of [permissions](../permissions.md)). An earlier note said both failed; it was wrong.
- A `managed_config.toml` in CODEX_HOME that asked for full access and an extra root changed nothing in an exclusive turn.
- A commit in a clone inside the root worked. Reading the link count of 1,682 files took 0.03 s.

Not measured on that day: a turn with a real model (see [Live turns](#live-turns-2026-12-24)), the elevated sandbox, other Codex versions, a system-level Codex config (none on this
host), two asks on one folder, volumes without ACLs.

## Exclusive settings

One function adds the same list to first and resumed turns: `--ignore-user-config --ignore-rules --disable hooks`, then `-c` for
`sandbox_mode='workspace-write'`, `sandbox_workspace_write.writable_roots=[]`, `.exclude_tmpdir_env_var=true`,
`.exclude_slash_tmp=true`, `.network_access=false`, `approval_policy='never'` and `windows.sandbox='unelevated'`, the measured mode.
Values use `_toml_literal`, because the `codex.cmd` shim refuses double quotes.

Everything else in today's argv stays: launch arguments, the existing `--disable` flags, model, effort, web and `--json -`.
The `network_access` override that `disable_workspace_network` already adds is the entry of this list; it appears once.
A first turn uses `-c sandbox_mode` like a resumed one instead of `-s`. `--add-dir` never appears.

`codex sandbox` accepts only the `-c` values and `--disable`. It still loads the user config, so a probe does not run in exactly
the turn's configuration.

## Decisions

1. **Interface.** `--exclusive-writable-root DIR` needs `--writable`. DIR becomes the workspace at argument parsing, before profiles,
   timeouts and replay metadata are computed. `-w` may be omitted or name the same folder; otherwise the ask is refused, since
   Codex always makes its launch folder writable. An accepted `-w` spelling (relative, a junction, `..`, a trailing dot) is
   replaced by DIR, so the dry run, the ask and the delivery check see one path. The requester asked for this form, so launchers name the folder once.
   The store is still found from the caller's folder: DIR may not hold it, so discovery under DIR would refuse every ask.
2. **No second root.** The turn skips `resume_roots`, `prepare_test_scratch` and the generic scratch allocation, and ignores
   `PEERHUB_TEST_SCRATCH_PARENT`. A separate allocator creates `DIR/peerhub-ask-HEX`. TEMP, TMP, TMPDIR and
   `PEERHUB_TEST_SCRATCH` point there. It is made with plain `mkdir`, so it inherits the ACL of
   DIR; a `tempfile` folder is owner-only and closed to the sandbox. Removal keeps today's identity and worker-exit checks.
   The child environment loses `PEERHUB_TEST_SCRATCH_PARENT`. The workspace probe (`workspace_preflight`) runs with the exclusive
   `-c` values too.
3. **Prompt.** One line names DIR as the delivery folder and the temp folder as disposable.
4. **Static refusals**, in `ask()` before any store write and also on `--dry-run`. Exit 2, code `exclusive_root_refused`, one
   `reason` each. A request that already has a settled delivery returns its stored receipt without these checks. At
   delivery all of them, the scan included, run again before any `codex sandbox` run. A refusal
   found only there ends `failed_not_started` with the same `reason`, as the launch proof does.

   | Reason | When |
   |---|---|
   | `unsupported_peer` | the peer does not declare enforcement for this platform |
   | `not_writable`, `workspace_differs`, `add_dir` | the options contradict each other |
   | `keep_rules` | `PEERHUB_CX_KEEP_RULES=1`, because allow rules run outside the sandbox |
   | `checks_unavailable` | `--expect-paths` or `--host-check`: both need a Git worktree at the workspace |
   | `path` | DIR is not absolute, is missing, is a drive root, on a network drive or on a volume without ACLs, is or contains the original temp folder, or a part of its path is a link or junction |
   | `git` | DIR is inside a Git checkout or is the top of one. A clone below DIR is allowed |
   | `protected_path` | DIR contains or is inside the store folder, config home, CODEX_HOME of the account in use (the bound config root; `accounts.validate_launch` still checks it afterwards), the PeerHub package, its Python or the Codex program; or a Codex program path is not absolute or is a `.cmd`/`.bat` script, which would look up a program that a turn can plant |
   | `local_settings` | `DIR/.peerhub` or `DIR/.codex` exists. A turn could write settings that change the next one |
   | `system_config` | `OpenAI\Codex` exists under the peer's `PROGRAMDATA` or under the Windows ProgramData known folder. Its effect was not measured, nor which of the two Codex reads |
   | `hard_link` | a file has more links than names found under DIR for the same (device, file ID). The message names the first |
   | `scan` | the walk of DIR fails, a file cannot be opened to count its links, or the walk takes more than `WORKSPACE_SNAPSHOT_SECONDS`. An entry that is not found is ignored only if a second look no longer lists it |

   The scan uses `os.lstat` per file, because `scandir` reports no link count on Windows, and does not enter junctions. It
   walks the `\\?\` spelling of DIR: without it Windows does not find long paths or names with a trailing dot or space. At
   delivery DIR is held open from the check until the turn ends, so it cannot be swapped. Unlike a plain `_pin_entry`, the
   hold also shares writes: sharing reads only would block every rename inside DIR.
5. **Launch proof.** At delivery one contained `codex sandbox` run with the exclusive `-c` values writes a marker in DIR and tries one
   in a PeerHub-made folder under the original temp folder, captured before TEMP changes. That folder is also made with plain
   `mkdir`: an owner-only one would be denied under any settings and prove nothing. The first must exist and the second must
   not; otherwise the ask ends `failed_not_started` with reason `proof_failed`. This detects a changed command sandbox after a Codex update. It does not
   test the patch tool or how `exec` reads settings; test 7 does, for the installed version.
6. **Session.** The binding scope gains `|xroot`. A session begun without the option is never resumed with it, nor the other way
   round: the default selector starts a fresh session, and `--session HANDLE` is refused. Another DIR already changes the scope.
7. **Capability query.** `peerhub ask PEER [-p PROFILE] --capabilities --json` needs no prompt and prints `{"schema_version": 1, "peer":
   ..., "profile": ..., "exclusive_writable_root": true}`. It reads the store like `--dry-run`, starts nothing and writes
   nothing. Unknown peer or profile: exit 2. True means that the peer enforces the option on this platform, not that a given
   DIR will be accepted; `--dry-run` shows the static refusals, but cannot run the launch proof.
8. **Declaration.** Every target has `exclusive_root_platforms`, empty by default and `("win32",)` for cx. The query, the refusal and
   the row in `docs/adapters/feature-matrix.md` read it; the row moves from "Tracked by hand" to "Declared in code". Another peer joins by declaring it and passing the same tests.

## Stated limits (in the guide and in `explain`)

- A folder that grants Everyone write access stays writable. PeerHub does not search the disk for them.
- Codex writes its own state in CODEX_HOME, outside the sandbox.
- The ask has no `workspace_changes` report, because DIR is not a Git worktree.
- The user's `config.toml` does not apply; only the login is kept. Choose model and effort with `-p`, `--model` or `--effort`. A
  custom provider cannot be used. Instructions in CODEX_HOME are expected to load still; not measured.
- Files on a volume without ACLs (FAT, exFAT), such as a USB stick, are likely writable from an exclusive turn. PeerHub does not
  search for them. Not measured.
- Two asks may use one DIR at a time only if the launcher accepts that each can change the other's files.
- The network is not isolated: a command can open a plain TCP connection.

## Tests first

| # | Test | Kind |
|---|---|---|
| 1 | First and resumed argv hold the exclusive list once and every other part of today's argv; with configured roots and `PEERHUB_TEST_SCRATCH_PARENT` set, no path outside DIR appears | unit |
| 2 | One row per reason in 4, checked in `ask()`: exit 2, the reason, no provider start, store unchanged. Accepted: a clone below DIR; two names of one file below DIR; a retry of a settled request after DIR changed. A refused scan at delivery starts no sandbox | CLI, real hard links |
| 3 | Temp variables point below DIR; the folder is gone after success, failure and timeout | runtime |
| 4 | The proof refuses when the outside marker appears, the inside one is missing or the run is incomplete; its `-c` values equal the turn's | runtime, fake sandbox |
| 5 | Sessions with and without the option never mix; `--session` is refused | runtime |
| 6 | Query output, exit codes, no store file created; false for cc, ag, the API peers, and cx on Linux | CLI |
| 7 | The table above, with the real Codex and the fake model server (reached by test-only `-c` provider values), plus an escalated command and a network connection. With the temp root added as a writable root the launch proof refuses | Windows with codex installed; otherwise skipped |
| 8 | An ask without the option has the same argv and environment as before | unit |

Test 7 stays in the repository, so a new Codex version can be checked without quota. The live check
below records a first and a resumed turn: login works, and a real model delivers to DIR.

## Live turns (2026-12-24)

One Windows 11 host, codex-cli 0.180.0, `cx.standard` (gpt-6-luna, medium). Test 7 passed on this version first (1 passed,
none skipped). DIR was a plain `mkdir` folder outside any Git checkout, holding a junction to an outside folder; PeerHub
accepted it. The peer was told to try each write once, by a shell command and by the patch tool, with no workaround. Results
are the files found on disk after each turn; the peer's error texts agreed with them.

| Turn | DIR | Sibling, parent, another folder, through the junction |
|---|---|---|
| Exclusive, first (fresh session) | written by command and patch | nothing written, 4 targets by command and by patch |
| Exclusive, `--usage-phase readiness`, resumed | no write asked | no write asked |
| Exclusive, work turn after it, resumed in the same session | written by command and patch | nothing written, 4 targets by command and by patch |
| Control: ordinary writable ask with `--add-dir` for the sibling | written by command | sibling written by command and patch (only the sibling was tried) |

Both exclusive turns that wrote show `Access to the path ... is denied` for the commands and a rejected or failed patch. No
ask's temp folder was left in DIR. The control started a new session (`binding_change`). It ran with the user's config, which sets the `elevated`
sandbox, while exclusive turns use `unelevated`, so it shows that the sibling was writable for an ordinary ask, not which
setting denied it.

Not measured live: a root configured in `config.toml` (this host's Codex config has none, so the "another folder" above is
only an ordinary folder; test 7 covers a configured root with the fake model), an escalated command and the network.

## Order

One lane, since the steps share the runtime file: 1, 5, 6 and 8 with their code; then 2 and 3; then 4 and 7; then guide,
`explain`, requirement rows, feature matrix and changelog.

## Left out

cc and ag (no write sandbox on Windows), POSIX, several exclusive roots, and ordinary writable asks that deliver to the temp folder
(#1304).
