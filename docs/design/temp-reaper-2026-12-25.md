# Temp reaper: list and remove PeerHub's own leftover temp folders (#1285)

Status: Draft 2, not passed (draft 1 scored 49). Goal: a user can see which folders in the temp root PeerHub left behind, how large and old they are, and remove those proven to be PeerHub's and no longer in use. It lists by default. Losing user data is the failure that matters; keeping a leftover is not.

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

One rule for every folder: **removable only if the folder itself carries PeerHub's mark for this very folder, the machine has restarted since the mark was written, and nothing in it changed for 24 hours.** A name is necessary and never sufficient. There is no rule per kind.

Why a restart: a live ask's workers can outlive their launcher (POSIX `setsid`; Windows launches without a job, jobs that do not kill on close, `win_job.py:155-161`; work handed to a service). No lock, PID or job check proves all of them gone. A restart does, with no tracking at launch and no change to how workers start. The price: a leftover is reclaimed only after the next restart.

The contract for contents: these are PeerHub's per-ask and per-process temp folders. PeerHub already removes each with everything in it when the ask or process ends (`ask_scratch.py:286`, `cli_runtime.py:636`). The reaper only finishes that cleanup, later and more carefully.

### Mark

New module `core/temp_owner.py`: `mark(folder, kind)`, called right after each creation site above makes its folder, and before the path is handed to anyone. Creation code (parents, modes, ACL inheritance, pins) stays as it is, except that `cc_instructions` gets the prefix `peerhub-cc-`.

- File `~peerhub.owner` inside the folder (`~` is listed late, so a failed normal cleanup tends to keep it). JSON: format version, folder name, the folder's device and file ID, creation time (UTC), boot identity, host name, platform.
- A folder that cannot be marked is still used; it is only never reaped. Marking never fails an ask.
- Inside, not beside: a removed and recreated folder has no mark, even if the file system reuses the file ID. A copy has the mark but another file ID. Nothing extra appears next to user files (an exclusive writable root).
- `peerhub-pytest` hands pytest the subfolder `<folder>/b` as `--basetemp` (`common.py:163`), because pytest removes and remakes its basetemp.
- A worker can delete or damage the mark of its own folder; the folder is then kept.

### Boot identity

"Restarted since the mark" must be certain; anything unreadable means no.

| Platform | Proof |
|---|---|
| Linux | `/proc/sys/kernel/random/boot_id` differs (`process_tree.boot_id`) |
| macOS | `sysctl kern.bootsessionuuid` differs |
| Windows | both: the `BootId` counter (`HKLM\...\Memory Management\PrefetchParameters`, readable without elevation on the PkgDev host) differs, and `psutil.boot_time()` is later than the creation time |

Windows is not measured yet. Task 1 records both values across restart, shutdown with fast startup, hibernation, sleep and a clock change. A case where processes of the old boot survive and both conditions hold makes Windows listing-only until another proof passes the same trial.

No check of running processes is needed: every process that was given the path belonged to an earlier boot. A process started later has no reason to know a random name.

### Ownership

All must hold:

1. A direct child of a scanned temp root, a real directory (no symlink, junction or other reparse point), named `peerhub-<kind>-<suffix>`.
2. The mark is a regular file (not a link), at most 4 KiB, well formed, of a known format version, and names this folder, this host and this platform.
3. The folder's device and file ID equal the recorded ones.
4. POSIX: folder and mark are owned by the current user. Windows: the folder's ACL decides; what cannot be deleted is reported.

### Age

The newest modification time of the folder and of everything in it (directories included, so a file moved in counts) is more than `--older-than` old: default 24 h, not below 1 h. A future time counts as new.

## Command

`peerhub temp [--older-than DURATION] [--apply] [--json]`

A new command, because no present one fits: `diag` promises to be read-only (`cli/diag_cmd.py:81`), `store` maintains one store (`cli/store_cmd.py:20`), and the temp root is neither. It is exempted from store selection (`cli/app.py`): it opens no store and runs with none or a broken one. `--apply` follows `store retarget`; without it the command writes and removes nothing.

- Roots: the folder `temp_parent_without_probe()` returns (`ask_scratch.py:139`) and the folders named by `TMPDIR`, `TEMP` and `TMP`, resolved, deduplicated, local and existing; each printed. This covers both selectors the creation sites use (`tempfile` and `GetTempPathW`) without writing a probe file. No option names another folder.
- One line per entry whose name starts with `peerhub-`: name, size, age, `removable` or `kept`, reason; totals by verdict. Long names are cut in the middle to fit 80 columns, control characters escaped. `--json` prints one document: `{"roots", "older_than_seconds", "applied", "entries": [{"path", "bytes", "age_seconds", "removable", "reason", "outcome"}], "totals"}`; `bytes` and `age_seconds` are `null` when not fully readable, `outcome` is `null` without `--apply`, else `removed`, `skipped` or `partial`.
- Reasons (stable codes, first match): `not_a_directory`, `no_mark`, `bad_mark`, `other_owner`, `identity_differs`, `other_host`, `unreadable`, `mounted`, `not_restarted`, `too_new`, then `removable`.
- `no_mark` covers look-alikes and everything made by earlier versions. The reaper never removes them.
- Exit: 0 listing done, or every removable entry removed; 1 a removable entry was skipped or partial; 2 usage; 4 no temp root can be read.

## Removal

Listing and `--apply` call the same `judge(entry)`; there is no second set of conditions. `--apply` can only refuse more, when the operating system refuses. Nothing is renamed.

For each removable entry:

1. Hold the folder itself: POSIX, open the root without following links, then the folder relative to it (`O_NOFOLLOW`); Windows, pin root and folder as at allocation (`ask_scratch._pin_entry`, which also blocks renaming them).
2. Judge again through that handle.
3. Remove everything except the mark, then the mark, then the empty folder.
   - POSIX: a walk by directory descriptors; every step is relative to the held folder, so swapping the name afterwards cannot redirect it. A link is unlinked, never entered. Linux: each directory's mount ID (`/proc/self/fdinfo/<fd>`) must equal the folder's, checked on the descriptor being emptied, so a bind mount of the same device is refused too. Other POSIX: the device must be equal. Unreadable mount ID: keep. `shutil.rmtree` is not used, it crosses mounts. The final `rmdir` removes only an empty directory and follows one more identity check.
   - Windows: the existing `_remove_scratch_entry` (`ask_scratch.py:286`) per child and then for the folder with the expected identity. It removes a junction, symlink or volume mount point as a link.
4. The judging walk applies the same mount test and reports `mounted`, so the listing and the run agree.

Access denied, a file in use or any other error: reported, that entry is left, the others continue. No permission is changed to force it. A removal that fails partway is `partial`; the mark is still there, and a later run takes the entry again once it is old enough again (the failed removal itself renewed its time). Two runs at once remove the same proven folders; what one finds gone it reports `skipped`.

## Reachable cases

Removable in practice: any marked folder, of every kind in the table, after a restart and 24 h. Never: folders from earlier versions; Windows without a readable boot counter; a temp root that the system empties at boot (nothing is left to reap there).

## Not done

- Nothing outside the temp roots: not the store, its `.peerhub/tmp`, the config home, or a workspace.
- No other program's temp entries, and no `tmp*`, `pytest-of-*` or test leftovers.
- No removal of unmarked folders, so the present backlog is not cleared by this command. No force option.
- No removal before a restart.
- No automatic run at `ask` start and no count in `diag`, which the issue also proposed: the owner approved a reaper that lists by default.
- A user who keeps files in a PeerHub temp folder past a restart and the age loses them with `--apply`; the guide says so. A program of the same user that forges a mark inside a matching folder can delete that folder itself anyway.

## Tests first

`tests/communication/temp/`, each with its own temp root and an injected boot identity. All fail today (no command, no mark).

| Case | Expected |
|---|---|
| Marked folder, earlier boot, old | removable; `--apply` removes it |
| Same, current boot; boot identity unreadable; Windows with only one of the two conditions | kept `not_restarted` |
| Look-alike `peerhub-ask-<32 hex>` with user files, no mark | `no_mark`; all files still there after `--apply` |
| Copy of a marked folder under the same or another name; recreated folder with the recorded ID and no mark | `identity_differs` / `no_mark` |
| Mark a symlink, oversized, broken, unknown version, other host | kept |
| Junction (Windows), symlink (POSIX) inside, pointing out of the root | link removed, target unchanged |
| Junction or symlink as the top entry | `not_a_directory`, target unchanged |
| Linux: same-device bind mount inside (needs privilege, else injected mount ID) | `mounted`, mounted files unchanged |
| Mount or link swapped in between listing and removal (injected) | refused, target unchanged |
| Unreadable child; file held open (Windows) | `unreadable` / `partial`; other entries still removed |
| Fresh file deep in an old folder; future time | `too_new` |
| Failure between steps | mark still present; a later run completes |
| Listing creates, changes and removes nothing; list and apply give equal verdicts above | holds |
| No store, broken store, no config | command works |
| Each creation site in the table leaves a marked folder; a marking failure does not fail the ask; pytest run keeps the mark | holds |

## Documents

`docs/requirements.md` (new requirement naming the tests), guide and CLI help, `docs/adapters/feature-matrix.md` (platform limits), `changelog.d/`, the issue (what is left out and why).

## Alternatives

- Age and name prefix (the issue, the host cleanup script): removes look-alikes and live folders.
- Creator lock, PID and job tracking to reclaim before a restart (draft 1): needs wiring into every launch and still cannot prove that no descendant or service uses the folder.
- Record beside the folder or in the config home: survives the folder it describes and can then match a replacement; needs its own cleanup and protection.
- A subcommand of `diag` or `store`: see Command.

## Task order

1. Windows boot trial; `temp_owner` with tests. 2. `mark` at the creation sites. 3. `judge`, listing, command. 4. Removal. 5. Documents. One lane; step 2 edits the adapters.
