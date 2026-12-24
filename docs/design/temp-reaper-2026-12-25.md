# Temp listing: show PeerHub's own leftover temp folders (#1285)

Status: Draft 4, list only, not scored. The earlier drafts also removed folders and did not pass; see "Not in this PR" and the review record. Goal: a user can see which `peerhub-*` entries in the temp root PeerHub left behind, how large and old they are, and why each is or is not known to be PeerHub's. The command changes nothing and contains no removal code.

## Today

Paths are under `peerhub/`. No folder carries anything that says who made it.

| Folder | Made at | Normally removed by | Left behind when |
|---|---|---|---|
| `peerhub-ask-<32 hex>` | `extensions/adapters/ask_scratch.py:228,235,253` | `AskScratch.cleanup` | the process dies; a worker may be live; POSIX after any worker |
| `peerhub-pytest-*`, `peerhub-tmp-*`, `peerhub-pycache-*` | `extensions/adapters/cli_runtime.py:636` | the invocation's exit stack | the process dies; errors are ignored |
| `peerhub-schema-*` | `cli_runtime.py:354` | same | same |
| `peerhub-ag-*` | `extensions/adapters/ag.py:751` | `_cleanup_settings` | same |
| `peerhub-gate-*` | `extensions/adapters/gate_snapshot.py:36` | `atexit` | the process is killed |
| `tmp*` (no PeerHub name) | `extensions/adapters/cc_instructions.py:140` | its own cleanup | same |

Not marked: `peerhub-proof-<nonce>` (`cx.py:401-420`, its bare `mkdir` and `rmdir` are part of a sandbox proof), `peerhub-job-*.out` (a file, `runtime_port.py:419`), `peerhub-batch-*` beside the store (`batch.py:732`), the host-check scratch (its own private root, `host_check.py:758`). `cc-ws-*`, named in the issue, is made only by tests.

## Mark

New module `core/temp_owner.py`. `mark(folder)` is called at each creation site in the table, directly after the folder exists and before its path is handed to anyone. Creation code stays as it is, except that `cc_instructions` gets the prefix `peerhub-cc-`.

- File `peerhub.owner` inside the folder, created with exclusive create (`O_CREAT | O_EXCL`): an existing file or link is never opened or overwritten. JSON: format version 1, folder name, identity, creation time (UTC), host name.
- Identity: device and file ID of the folder; on Windows also its creation time, so a reused file ID does not match. On POSIX the change time moves with every new file and is not used.
- `mark` never raises. A folder that cannot be marked works as before and is listed `no_mark`. A half-written mark is listed `bad_mark`. A creation that fails before the mark leaves an unmarked folder. No failure makes a folder look more owned than it is.
- Inside, not beside: nothing appears next to user files (an exclusive writable root), and a copy or a recreated folder has another identity.
- pytest removes and remakes its basetemp, so a read-only ask passes `<folder>/b` as `--basetemp` (`common.py:163`).

## Command

`peerhub temp [--json]`

A new command: `diag` reports on a store and `store` maintains one (`cli/store_cmd.py:20`); the temp root is neither, and a later removal issue would not fit a read-only `diag`. Like `sandbox` and `host-check` it is exempt from store selection (`cli/app.py`): it opens no store and runs with none or a broken one.

**Roots.** The folder `temp_parent_without_probe()` returns (`ask_scratch.py:139`) and the folders named by `TMP`, `TEMP` and `TMPDIR`. Each must be absolute, on Windows on a local drive (checked before the path is touched, so no network path is opened), and an existing directory; resolved and deduplicated; each printed. No option names another folder and no probe file is written. Not found: folders made under an earlier temp setting, the `ag` fallback in the config home (`ag.py:745`), ask scratch below an exclusive writable root, a custom scratch parent. The help text says so.

**Entries.** Every direct child of a root whose name starts with `peerhub-`. Nothing else is read.

**Reason**, one per entry, first match. These are facts about ownership; the command makes no claim that an entry is unused or safe to delete, and prints that once below the list.

| Code | Meaning | `owner` |
|---|---|---|
| `not_a_directory` | a file, symlink, junction or other reparse point; not opened | `unproven` |
| `unreadable` | the folder or its mark cannot be read | `unproven` |
| `no_mark` | no mark: a look-alike, an earlier version, or marking failed | `unproven` |
| `bad_mark` | not a regular file, over 4 KiB, not the JSON above, unknown version, or naming another folder | `unproven` |
| `identity_differs` | a copy, a restore or a recreated folder | `unproven` |
| `other_host` | marked on another host that shares this temp root | `unproven` |
| `marked` | PeerHub made this folder | `peerhub` |

A program that can write in the folder can forge a mark; the listing is information, not authority.

**Size and age.** A walk below a directory entry, with no-follow metadata only: a symlink, junction or other reparse point counts as itself and is never entered. Only sizes and modification times are read; no file is opened except the mark, and no inner name is printed. Age is the time since the newest modification in the walk; a future time gives age 0. If any part cannot be read, or an entry vanishes during the walk, `bytes` and `age` are unknown (`?`, `null`); the listing goes on. A folder swapped for a link between the check and the listing of it can make the sum include a tree outside the root; nothing is changed or named.

**Mark reading** cannot hang or follow: `lstat` must say regular file (a FIFO or link is `bad_mark`), then open with `O_NOFOLLOW | O_NONBLOCK` where the platform has them, check the handle is a regular file, read at most 4097 bytes.

**Output.** One line per entry: name, size, age, owner, reason; then the roots' totals by reason. Names are cut in the middle to fit 80 columns, control characters escaped. `--json` prints one document: `{"roots": [...], "entries": [{"path", "bytes", "age_seconds", "owner", "reason"}], "totals": {reason: {"count", "bytes"}}}`. `path` is the root joined with the entry name; `totals.bytes` sums the known sizes. Exit: 0 listing done; 2 usage; 4 no root can be read.

**Changes nothing.** No create, write, rename or delete anywhere, including the config home. Access times are the file system's own.

## Tests first

`tests/communication/temp/`, each with its own temp root. All fail today (no command, no mark).

| Case | Expected |
|---|---|
| `mark` a folder, list | `marked`, `peerhub`, size and age |
| Look-alike `peerhub-ask-<32 hex>` with user files | `no_mark`; no inner name in the output |
| Copy of a marked folder under another name; mark moved to a recreated folder | `bad_mark` / `identity_differs` |
| Mark broken, oversized, unknown version, a directory, a symlink, a FIFO (POSIX); other host | `bad_mark` / `other_host`; no hang |
| `mark` where `peerhub.owner` exists or is a link; folder missing | returns, target unchanged |
| New file added to a marked folder | still `marked` (POSIX change time) |
| Top entry a junction (Windows) or symlink, a file | `not_a_directory`, target not read |
| Junction or symlink inside, to a large or unreadable tree outside | counted as itself |
| Unreadable child; entry that vanishes | size `null`, others listed, exit 0 |
| Listing leaves every file, name and time as it was; no store, broken store | holds |
| UNC or relative temp variable | ignored, not opened |
| Each creation site in the table leaves a marked folder; a marking failure does not fail the ask; a pytest run keeps the mark | holds |
| `temp` has no removal call: its modules call no `remove`, `unlink`, `rmdir`, `rmtree`, `rename`, `replace` on paths | holds |

## Documents

`docs/requirements.md` (requirement naming the tests), guide and CLI help, `docs/adapters/feature-matrix.md` if it lists commands, `changelog.d/`, the issue.

## Not in this PR

Removal of any kind, including a hidden or disabled path, and any automatic run or `diag` count. Removal is [#1375](https://github.com/greatgc-flow/peerhub/issues/1375): it needs its own design after a Windows restart trial.

## Alternatives

- Name prefix and age (the host cleanup script): cannot tell a look-alike from PeerHub's folder.
- Record beside the folder or in the config home: outlives the folder and can match a replacement.
- A subcommand of `diag` or `store`: see Command.

## Task order

1. `temp_owner` and `mark` at the creation sites. 2. Command. 3. Documents. One lane.

## Review record

Independent review by cx.effort, pass bar 91 with no major. With removal: draft 1 scored 49, draft 2 62, draft 3 74 (not passed). Every major was about removal or its proof of disuse.
Draft 4 (list only) scored 67 with five majors, **not passed**, no code. Open:

- Major: a mark in `peerhub-pycache-*` makes the cache prefix nonempty, and the cc gate refuses read-only Python module runs on that (`cli_runtime.py:635`, `python_grant.py:116`). Consumers need an empty child folder.
- Major: a local drive letter does not keep a root local (a link or junction to a share); on POSIX `temp_parent_without_probe` probes relative values and can fall back to the working folder.
- Major: listing and creators choose temp folders differently (`GetTempPathW` against `tempfile` fallbacks); one probe-free selection is needed, with errors isolated per root.
- Major: the walk and the mark read go by path, so a replacement between check and open redirects them; anchor them on verified directory handles.
- Major: `mark(folder)` by path can stamp a replacement made between creation and marking; pass the verified allocation handle and keep the parent pinned.
- Minor: mark point per allocation (partial three-folder unpack); backup and restore staging in the exclusions; reused or unusable file IDs; `RecursionError` on a deeply nested mark; literal Windows names; escape root strings; say whether "changes nothing" covers interpreter bytecode caches; POSIX cleanup claim in the table.
