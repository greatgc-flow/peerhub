# Temp reaper: list and remove PeerHub's own leftover temp folders (#1285)

Status: Draft, not scored. Goal: a user can see which folders in the temp root PeerHub left behind, how large and old they are, and remove those that are proven to be PeerHub's and no longer in use. It lists by default. Losing user data is the failure that matters; keeping a leftover is not.

## Today

Every folder below is made under a temp root by the running code (paths under `peerhub/`). None carries anything that says who made it or whether it is in use.

| Name | Made at | Normally removed by | Left behind when |
|---|---|---|---|
| `peerhub-ask-<32 hex>` | `extensions/adapters/ask_scratch.py:228,235` | `AskScratch.cleanup` (`:339`) | the process dies; a worker may be live; POSIX after any worker (`:327`) |
| `peerhub-pytest-*`, `peerhub-tmp-*`, `peerhub-pycache-*` | `extensions/adapters/cli_runtime.py:636` | the invocation's exit stack | the process dies; errors are ignored |
| `peerhub-schema-*` | `cli_runtime.py:354` | same | same |
| `peerhub-ag-*` | `extensions/adapters/ag.py:751` (second choice: the config home) | `_cleanup_settings` | same |
| `peerhub-gate-*` | `extensions/adapters/gate_snapshot.py:36` | `atexit` | the process is killed |
| `tmp*` (no PeerHub name) | `extensions/adapters/cc_instructions.py:140` | its own cleanup | same |
| `peerhub-proof-<nonce>` | `extensions/adapters/cx.py:401` | `finally` (`:420`) | the process dies |

`cc-ws-*`, named in the issue, is made only by a test (`tests/communication/adapters/test_native_resume_adapters.py:269`). The product does not make it, so the reaper does not know it; the test is fixed separately with `tmp_path`.

Folders beside the store (`peerhub-batch-*`, `peerhub-job-*`, `core/workspace.py:36`), in the artifact store, beside backup targets and below an exclusive writable root are not in the temp root and are not touched.

## Rule

One rule for every row: **a folder is removable only if its owner record proves who made it, every possible user of it is proven gone, and nothing in it changed for 24 hours.** A name is necessary and never sufficient. There is no rule per kind.

### Owner record

A new module `core/temp_owner.py` is the only way product code makes a folder in a temp root. All rows above call it (`temp_owner.allocate(kind, parent)`); it writes a record only when `parent` is the temp root (an exclusive writable root and the config home get none, so nothing new appears in a user folder). The existing creation code (modes, ACL inheritance, pins) stays at each site, and the call wraps the name and the record.

- Folder `peerhub-<kind>-<32 hex>`. Record: a regular file `<folder name>.owner` **beside** it, mode 0600. Beside, so that a worker's sandbox, pytest's wiping of its basetemp, or cleanup of the folder cannot change it.
- Order: create the record exclusively, lock it, make the folder, write the record. A crash in between leaves a record without a folder identity, which proves nothing about any folder.
- Content (JSON): format version, folder name, the folder's device and file ID, creation time, machine ID, platform, user ID (Windows: SID), Windows logon session ID, Linux boot ID, and `workers`.
- The creator holds an OS lock on the record (`flock`; Windows `msvcrt.locking` on one byte far past the end, so others can still read) for as long as it holds the folder. The OS drops it when the process dies, so a reused PID cannot fake a live creator. A lock call that fails for any other reason than "held" means unknown.
- `workers`: at every worker launch, **before** the worker is released, the launching process adds the worker's job name (`null` when the launch has no named job) to every record it holds. One rule, no wiring per folder: any worker may use any temp folder its creator holds. It errs only toward keeping. If the record cannot be written, the launch is refused as for other scratch failures.
- `peerhub-pytest` hands pytest a subfolder (`<folder>/b`) as `--basetemp`, because pytest removes and remakes its basetemp.
- Removal by the creator removes the folder first and the record last.

### Users are gone

All must hold; anything unreadable or unknown means "in use or unproven".

1. The record lock can be taken (creator gone).
2. Each entry in `workers`:
   - Linux: the record's boot ID differs from the current one. A session can be left with `setsid`, so only a reboot proves that all workers ended.
   - Windows: the job name is not `null`, the logon session is the current one (`Local\` names are per session), and `open_ask_job` (`extensions/win_job.py:105`) finds no job or a job with no active process. An orphan observer that keeps the job open therefore keeps the folder.
   - Other POSIX (macOS): never proven. Listed, not removed.
3. Linux: a different boot ID also covers item 1. Same machine ID and platform are required everywhere (a temp root shared between hosts or with WSL is left alone).

Residual risk on Windows, stated not solved: an ordinary ask job does not kill on close (`win_job.py:155-161`), so a grandchild that outlives both the creator and the launch gate, holds no handle in the folder, and uses it again after 24 h would find it gone. It loses only per-ask scratch.

### Ownership

All must hold:

1. The entry is a direct child of the temp root, a real directory (not a symlink, junction or other reparse point), and its name is `peerhub-<kind>-<32 hex>` (or that plus `.reap`, see Removal).
2. The record is a regular file, not a link, owned by the current user, well formed, of a known format version, and its name field equals the folder name.
3. The folder's device and file ID equal the recorded ones. A copy, a restored backup or a same-named replacement has another ID.

### Age

The newest modification time of the folder and of everything in it (directories included, so a file moved in counts) is more than `--older-than` old: default 24 h, not below 1 h. A future time counts as new.

## Command

`peerhub temp [--older-than DURATION] [--apply] [--json]`

A new command, because no present one fits: `diag` promises to be read-only (`cli/diag_cmd.py:81`), `store` maintains one store (`cli/store_cmd.py:20`), and the temp root belongs to neither. It opens no store and needs none. `--apply` follows `store retarget`: without it, nothing is changed (locks are taken and released only to test them).

- Temp root: the one `temp_parent_without_probe()` returns for this process (`ask_scratch.py:139`), printed first. There is no option to name another folder; set `TEMP`/`TMPDIR` as for any program.
- One line per entry whose name starts with `peerhub-`: name, size, age, `removable` or `kept`, reason. Then totals: count and bytes, removable and kept. Text fits 80 columns, names are escaped. JSON: `{"root", "older_than_seconds", "applied", "entries": [{"name", "bytes", "age_seconds", "removable", "reason", "outcome"}], "totals"}`; `bytes` and `age_seconds` are `null` when not fully readable, `outcome` is `null` without `--apply`, else `removed`, `skipped` or `partial`.
- Reasons (stable codes, first match): `no_record`, `not_a_directory`, `bad_record`, `other_owner`, `identity_differs`, `other_host`, `in_use`, `worker_unproven`, `unreadable`, `crosses_device`, `too_new`, then `removable`.
- `no_record` covers look-alikes and everything made by earlier versions. The reaper never removes them.
- A record whose folder is gone is listed (`record_only`) and removed with `--apply` when items 1 and 2 of Users and item 2 of Ownership hold.
- Exit: 0 listing done, or every removable entry removed; 1 at least one removable entry was skipped or partial; 2 usage; 4 the temp root cannot be read.

## Removal

Listing and `--apply` call the same function, `judge(entry)`; there is no second set of conditions. `--apply` can only refuse more, when the operating system refuses.

For each removable entry, one at a time:

1. Take the record lock and keep it; judge again.
2. Rename the folder to `<name>.reap` within the root. On Windows this fails while any process has a handle or current directory inside: report `in_use`, change nothing.
3. Check the file ID again, then remove through the existing safe removers: `_remove_scratch_entry` (Windows: by handle, a junction or symlink is deleted as a link, `ask_scratch.py:286`) and `_remove_posix_scratch` (relative to a pinned directory descriptor, `:266`). The root is pinned first, as at allocation.
4. Remove the record only after the folder is gone.

- Never follows a link or junction. Never leaves the root: every removal is below a checked child of the pinned root.
- A mount point or another device inside the folder (`crosses_device`) keeps the whole entry; `shutil.rmtree` would cross it, so the judging walk must refuse first. Windows volume mount points are reparse points and are removed as links.
- Access denied or any other error: the entry is reported and skipped, the others continue. No permission or attribute is changed to force it (the Windows disposition flag that ignores a read-only attribute stays as it is). A removal that fails partway is `partial`; folder `<name>.reap` and its record stay, and the next run judges them by the same rule (the record matches the ID).
- Two reapers at once: the lock makes the second one see `in_use`. Interrupted: repeat the command.

## Not done

- Nothing outside the temp root: not the store, its `.peerhub/tmp`, the config home, or a workspace.
- No other program's temp entries, and no `tmp*`, `pytest-of-*` or test leftovers.
- No removal of folders without a record, so the present backlog is not cleared by this command. No "force" option.
- No automatic run at `ask` start and no count in `diag`, which the issue also proposed: the owner approved a reaper that lists by default. Either can follow once the records have proved themselves.
- No protection against a program of the same user that forges a record: it can delete the folder itself. A user who puts own files into a PeerHub folder and leaves them unchanged past the age loses them with `--apply`; the guide says so.

## Tests first

`tests/communication/temp/`. Each fails today (no command, no record). Unit tests use their own temp root; job and lock tests use real child processes.

| Case | Expected |
|---|---|
| Folder made by `allocate`, creator exited, old | removable; `--apply` removes folder and record |
| Planted look-alike `peerhub-ask-<32 hex>` with user files, no record | kept `no_record`; still there after `--apply` |
| Copy of a real record beside a same-named replacement folder | kept `identity_differs` |
| Record or folder replaced by a symlink; record of another format | kept |
| Junction (Windows) and symlink (POSIX) inside a removable folder, pointing outside the root | link removed, target files unchanged |
| Junction or symlink as the top entry | kept `not_a_directory`, target unchanged |
| Creator still running (holds the lock) | kept `in_use` |
| Creator dead, job with a live child | kept `worker_unproven` |
| Creator dead, worker with no job name; other logon session; macOS | kept `worker_unproven` |
| Linux: worker recorded, same boot / other boot (injected) | kept / removable |
| Process with its current directory inside (Windows) | `--apply`: `in_use`, nothing changed |
| Unreadable child (ACL or mode 000) | kept `unreadable`; other entries still removed |
| Fresh file deep in an old folder; future time | kept `too_new` |
| Another device inside (injected `st_dev`) | kept `crosses_device` |
| Failure between steps of removal | `partial`, then removed by the next run |
| Listing changes no file, time or record; list and apply give equal verdicts on all cases above | holds |
| No product code creates a temp-root folder except through `temp_owner` (scan of `peerhub/`) | holds |
| pytest run of a read-only ask keeps its record valid | holds |

## Documents

`docs/requirements.md` (new requirement naming the tests), the guide and CLI help, `docs/adapters/feature-matrix.md` (platform limits), `changelog.d/`, the issue (what is left out and why).

## Alternatives

- Age and name prefix, as in the issue and the host cleanup script: removes look-alikes and live folders. Refused.
- Creator PID and start time: says nothing about workers, and is weaker than a lock.
- Marker inside the folder: a worker or pytest can remove or rewrite it, and it changes what the worker sees.
- One ledger in the config home: folders made under another config home (every test run) would be unknown, and the reaper would depend on what it must not touch.
- A subcommand of `diag` or `store`: see Command.
- Rename-only probe as proof of disuse: a process that holds no handle passes it. Kept only as a last barrier.

## Task order

1. `temp_owner` with tests. 2. Move the creation sites, record workers at launch. 3. `judge`, listing, command. 4. Removal. 5. Documents. Steps 1, 3 and 4 form one lane; nothing runs in parallel with step 2 (it edits the adapters).
