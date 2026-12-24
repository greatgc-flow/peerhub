# Temp reaper: list and remove PeerHub's own leftover temp folders (#1285)

Status: Draft 3, not passed (scores 49, 62). Goal: a user can see which folders in the temp root PeerHub left behind, how large and old they are, and on Windows remove those proven to be PeerHub's and no longer in use. It lists by default. Losing user data is the failure that matters; keeping a leftover is not.

## Today

Paths are under `peerhub/`. No folder carries anything that says who made it or whether it is in use.

| Folder | Made at | Normally removed by | Left behind when |
|---|---|---|---|
| `peerhub-ask-<32 hex>` | `extensions/adapters/ask_scratch.py:228,235` | `AskScratch.cleanup` (`:339`) | the process dies; a worker may be live; POSIX after any worker (`:327`) |
| `peerhub-pytest-*`, `peerhub-tmp-*`, `peerhub-pycache-*` | `extensions/adapters/cli_runtime.py:636` | the invocation's exit stack | the process dies; errors are ignored |
| `peerhub-schema-*` | `cli_runtime.py:354` | same | same |
| `peerhub-ag-*` | `extensions/adapters/ag.py:751` | `_cleanup_settings` | same |
| `peerhub-gate-*` | `extensions/adapters/gate_snapshot.py:36` | `atexit` | the process is killed |
| `tmp*` (no PeerHub name) | `extensions/adapters/cc_instructions.py:140` | its own cleanup | same |

Not covered: `peerhub-proof-<nonce>` (`cx.py:401-420`, its bare `mkdir` is part of a sandbox proof), `peerhub-job-*.out` (a file, `runtime_port.py:419`), `peerhub-batch-*` beside the store (`batch.py:732`). `cc-ws-*`, named in the issue, is made only by a test (`tests/communication/adapters/test_native_resume_adapters.py:269`); that test is fixed separately with `tmp_path`.

## Rule

One rule for every folder: **removable only if the folder itself carries PeerHub's mark for this very folder, the current user owns both, the machine has restarted since the mark was written, and nothing in it changed for the threshold (`--older-than`, default 24 hours).** A name is necessary and never sufficient. There is no rule per kind.

Why a restart: a live ask's workers can outlive their launcher (Windows launches without a job, jobs that do not kill on close, `win_job.py:155-161`; work handed to a service). No lock, PID or job check proves all of them gone. A restart does, with no tracking at launch and no change to how workers start. The price: a leftover is reclaimed only after the next restart.

The contract for contents: these are PeerHub's per-ask and per-process temp folders. PeerHub already removes each with everything in it when the ask or process ends (`ask_scratch.py:286`, `cli_runtime.py:636`). The reaper only finishes that cleanup, later and more carefully. A resumed session has no claim on an earlier ask's folder for the same reason.

**Removal is Windows only.** Elsewhere the command lists and never removes (`platform_list_only`). Safe removal there needs proof against bind mounts, directories moved while open and boot identities that differ between containers sharing one temp volume; the leftovers that started this are on Windows, and Linux and macOS commonly empty temp at boot. Platform support is one declared list, as for exclusive writable roots.

### Mark

New module `core/temp_owner.py`: `mark(folder, kind)`, called right after each creation site above makes its folder, and before the path is handed to anyone. Creation code (parents, modes, ACL inheritance, pins) stays as it is, except that `cc_instructions` gets the prefix `peerhub-cc-`.

- File `peerhub.owner` inside the folder. JSON: format version, folder name, the folder's identity, creation time (UTC), boot identity, host name. The identity is `ask_scratch._identity`: volume, file ID and birth time (`ask_scratch.py:107`).
- A folder that cannot be marked is still used; it is only never reaped. Marking never fails an ask.
- Inside, not beside: a removed and recreated folder has no mark, even if the file system reuses the file ID (the birth time differs too). A copy has the mark but another identity. Nothing extra appears next to user files (an exclusive writable root).
- `peerhub-pytest` hands pytest the subfolder `<folder>/b` as `--basetemp` (`common.py:163`), because pytest removes and remakes its basetemp.
- A worker can delete or damage the mark of its own folder; the folder is then kept.

### Restarted since the mark

Both must hold, and anything unreadable means no: the `BootId` counter (`HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management\PrefetchParameters`, read without elevation on the PkgDev host) differs from the recorded one, and `psutil.boot_time()` is later than the creation time.

Not measured yet. Task 1 records both values across restart, shutdown with fast startup, hibernation, sleep and a clock change. A case where processes of the old boot survive and both conditions hold stops the removal tasks; the command then only lists until another proof passes the same trial.

No check of running processes is needed: every process that was given the path belonged to an earlier boot. A process started later has no reason to know a random name.

### Ownership

All must hold:

1. A direct child of a scanned temp root, a real directory (no junction, symlink or other reparse point), named `peerhub-<kind>-<suffix>`.
2. The mark is a regular file (not a link), at most 4 KiB, well formed, of a known format version, and names this folder and this host.
3. The folder's identity equals the recorded one.
4. The owner SID of the folder and of the mark is the current user's (`GetNamedSecurityInfoW`, as in `low_integrity.py:217`). Another user's genuine allocation in a shared temp root is kept. Folders owned by anyone else, including the Administrators group or a sandbox account, are kept.

Refused: requiring that no other principal can write. On the PkgDev host the temp root grants write to 17 other account SIDs and to Authenticated Users, and every folder above it to Authenticated Users (measured 12-25), so such a rule would keep everything. A principal that can rewrite a mark there can delete the folder's content itself.

### Age

The newest modification time of the folder and of everything in it (directories included, so a file moved in counts) is more than the threshold old. A future time counts as new. `DURATION` is a whole number followed by `m`, `h` or `d`; default `24h`; below `1h` or any other form is a usage error.

## Command

`peerhub temp [--older-than DURATION] [--apply] [--json]`

A new command, because no present one fits: `diag` promises to be read-only (`cli/diag_cmd.py:81`), `store` maintains one store (`cli/store_cmd.py:20`), and the temp root is neither. It is exempted from store selection (`cli/app.py`): it opens no store and runs with none or a broken one. `--apply` follows `store retarget`; without it the command writes and removes nothing.

- Roots: the folder `temp_parent_without_probe()` returns (`ask_scratch.py:139`) and the folders named by `TMP`, `TEMP` and `TMPDIR`, resolved, deduplicated, existing, local drives only, and none equal to or inside the PeerHub config home; each printed. No option names another folder, and no probe file is written.
- Not found, by design: folders made under an earlier temp setting, the `ag` fallback in the config home (`ag.py:745-752`), and ask scratch below an exclusive writable root (`exclusive_root.py`). The guide says so.
- One line per entry whose name starts with `peerhub-`: name, size, age, `removable` or `kept`, reason; totals by verdict. Long names are cut in the middle to fit 80 columns, control characters escaped. `--json` prints one document: `{"roots", "older_than_seconds", "applied", "entries": [{"path", "bytes", "age_seconds", "removable", "reason", "outcome"}], "totals"}`; `bytes` and `age_seconds` are `null` when not fully readable, `outcome` is `null` without `--apply`, else `removed`, `skipped` or `partial`.
- Reasons (stable codes, first match): `not_a_directory`, `no_mark`, `bad_mark`, `other_owner`, `identity_differs`, `other_host`, `platform_list_only`, `unreadable`, `not_restarted`, `too_new`, then `removable`. Off Windows, item 4 is the file owner's user ID and the identity check is the same.
- `no_mark` covers look-alikes and everything made by earlier versions. The reaper never removes them.
- Exit: 0 listing done, or every removable entry removed; 1 a removable entry was skipped or partial; 2 usage, including `--apply` on a platform that only lists; 4 no temp root can be read.

## Removal

Listing and `--apply` call the same `judge(entry)`; there is no second set of conditions. `--apply` can only refuse more, when Windows refuses. Nothing is renamed.

The existing `_remove_scratch_entry` (`ask_scratch.py:286`) already does what is needed: it opens the folder once with delete access without sharing delete (`_pin_entry(delete=True)`, `:35-49`, which blocks renaming or replacing it), checks the expected identity, removes each child by its own handle (a junction, symlink or volume mount point as a link), and disposes the folder through the first handle. It gains one optional step inside that pin; no second handle is opened on the folder:

1. Pin the root and its ancestors as at allocation (`ask_scratch.py:240-245`).
2. Open the folder as above and judge again while it is held.
3. Remove every child except the mark, then the mark, then dispose the folder.

A file in use, access denied or any other error: reported, that entry is left, the others continue. No permission is changed to force it. A failure before the mark is removed is `partial` with the mark intact, and a later run takes the entry again once it is old enough again. A failure to dispose of the folder after the mark is gone leaves an empty unmarked folder, which stays (`partial`; it holds nothing). Two runs at once: the second cannot open a held folder and reports `skipped`.

## Reachable cases

Removable on Windows: any marked folder, of every kind in the table, owned by the current user, after a restart and the threshold. Never: folders from earlier versions, elevated or sandbox-owned folders, a host without a readable boot counter, any folder off Windows.

## Not done

- Nothing outside the temp roots: not the store, its `.peerhub/tmp`, the config home, or a workspace.
- No other program's temp entries, and no `tmp*`, `pytest-of-*` or test leftovers.
- No removal of unmarked folders, so the present backlog is not cleared by this command. No force option.
- No removal before a restart, and none off Windows.
- No automatic run at `ask` start and no count in `diag`, which the issue also proposed: the owner approved a reaper that lists by default.
- A user who keeps files in a PeerHub temp folder past a restart and the threshold loses them with `--apply`; the guide says so. A program of the same user that forges a mark inside a matching folder can delete that folder itself anyway.

## Tests first

`tests/communication/temp/`, each with its own temp root and an injected boot identity. All fail today (no command, no mark). Removal tests run on real marked folders on Windows.

| Case | Expected |
|---|---|
| Marked folder, earlier boot, old | removable; `--apply` removes it completely |
| Same, current boot; boot counter unreadable; only one of the two conditions | `not_restarted` |
| Same off Windows | `platform_list_only`; `--apply` exits 2 and changes nothing |
| Look-alike `peerhub-ask-<32 hex>` with user files, no mark | `no_mark`; all files still there after `--apply` |
| Copy of a marked folder under the same or another name; recreated folder without a mark | `identity_differs` / `no_mark` |
| Mark a symlink, oversized, broken, unknown version, other host | kept |
| Folder or mark owned by another SID (injected) | `other_owner` |
| Junction inside, pointing out of the root | link removed, target unchanged |
| Junction or symlink as the top entry | `not_a_directory`, target unchanged |
| Folder replaced between listing and removal | refused, replacement unchanged |
| Unreadable child; file held open | `unreadable` / `partial`; other entries still removed |
| Fresh file deep in an old folder; future time; `--older-than 2h`, `30m`, `x` | `too_new`; usage error for the last two |
| Failure before the mark is removed / at folder disposal | a later run completes / empty folder stays, `partial` |
| Listing creates, changes and removes nothing; list and apply give equal verdicts above | holds |
| No store, broken store, no config | command works |
| Each creation site in the table leaves a marked folder; a marking failure does not fail the ask; a pytest run keeps the mark | holds |

## Documents

`docs/requirements.md` (new requirement naming the tests), guide and CLI help, `docs/adapters/feature-matrix.md` (platform limits), `changelog.d/`, the issue (what is left out and why).

## Alternatives

- Age and name prefix (the issue, the host cleanup script): removes look-alikes and live folders.
- Creator lock, PID and job tracking to reclaim before a restart (draft 1): needs wiring into every launch and still cannot prove that no descendant or service uses the folder.
- Record beside the folder or in the config home: survives the folder it describes and can then match a replacement; needs its own cleanup and protection.
- A subcommand of `diag` or `store`: see Command.

## Task order

1. Windows boot trial; `temp_owner` with tests. 2. `mark` at the creation sites. 3. `judge`, listing, command. 4. Removal. 5. Documents. One lane; step 2 edits the adapters.

## Review record

Independent review by cx.effort, pass bar 91 with no major. Draft 1: 49, seven majors. Draft 2: 62, five majors. Draft 3: 74, two majors. Three rounds used; **not passed**, no code. Every major was about removal or its proof of disuse; none was about listing.

Open after draft 3, not addressed in the text above:

- Major: a provider session resumed after a restart can recover an old scratch path from its history and read it without changing any time, while removal runs.
- Major: an account that may write `peerhub.owner` but not delete the folder's protected content can rewrite the boot evidence. The mark needs a restrictive DACL, checked on the handle that reads it.
- Minor: eligible roots need one definition at marking and at scanning (a `TMP` inside a checkout; `PEERHUB_TEST_SCRATCH_PARENT`); the judging walk must treat every link as a leaf; off Windows report `platform_list_only` before the identity check (the third identity field is ctime on Linux).

Not measured: the Windows boot trial, a complete removal of a marked folder, and which account owns the existing `peerhub-*` folders.
