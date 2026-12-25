# Temp listing: show what PeerHub left in the temp folders (#1285)

Status: Implemented 12-25 (read-only listing; see the review record). Goal: a user can see the entries in the temp roots that carry a name PeerHub's creators use, with size and age. The command writes nothing, removes nothing, and no creation behaviour changes. A name is not proof of ownership, and the command says so.

## Today

Paths are under `peerhub/`.

| Name | Made at | Left behind when |
|---|---|---|
| `peerhub-ask-` folder | `extensions/adapters/ask_scratch.py:228,235,253` | the process dies; a worker may be live; POSIX after some workers |
| `peerhub-pytest-`, `peerhub-tmp-`, `peerhub-pycache-` folders | `extensions/adapters/cli_runtime.py:636` (formatted from the kind) | the process dies; cleanup errors are ignored |
| `peerhub-schema-` folder | `extensions/adapters/cli_runtime.py:354` | same |
| `peerhub-ag-` folder | `extensions/adapters/ag.py:751` | same |
| `peerhub-gate-` folder | `extensions/adapters/gate_snapshot.py:36` | the process is killed |
| `peerhub-proof-` folder | `extensions/adapters/cx.py:401,407` (name built at 401, folder made at 407) | the process dies |
| `peerhub-job-` file | `extensions/runtime_port.py:419` (without a scratch folder) | the process dies |

Not listed: `cc_instructions.py:140` uses Python's default `tmp*` name, which other programs use too; `peerhub-batch-` is beside the store (`batch.py:732`); backup and restore staging is beside its destination (`backup.py:261,476`); host-check scratch has its own private root (`host_check.py:758`).

## One definition, shared with the creators

New module `core/temp_names.py`:

- The name prefixes of the table, each with a short label. Every creator takes its prefix from here instead of a literal. The names stay byte for byte the same, including the ones built by formatting (`cli_runtime.py:636`) and the proof name (`extensions/adapters/cx.py:401`). Tests take the emitted names from the creator paths, not only from a literal scan.
- `temp_candidates()`: every folder a creator can choose without a probe file, in order: `TMPDIR`, `TEMP`, `TMP`; on Windows `GetTempPathW` and the fallbacks of `tempfile` (`~\AppData\Local\Temp`, `%SYSTEMROOT%\Temp`, `c:\temp`, `c:\tmp`, `\temp`, `\tmp`); on POSIX `/tmp`, `/var/tmp`, `/usr/tmp`. Each value is made absolute with `os.path.abspath`, as `temp_parent_without_probe` (`ask_scratch.py:143`) and `tempfile` do (`tempfile` keeps a literal `.`, the same folder), so a relative `TMPDIR` or `TEMP` names the folder a creator in the same current folder uses. `temp_parent_without_probe` (`ask_scratch.py:138`) picks from the same parts in the same order as now; its behaviour is pinned by a test.

The listing reads all of them, so it does not matter which one a creator took. Not found, said in the help: folders made under an earlier temp setting or, for a relative value, from another current folder; the fallback to the current folder itself (no temp folder usable); the `ag` fallback in the config home (`ag.py:745`), ask scratch below an exclusive writable root, a custom scratch parent.

## Command

`peerhub temp [--json]`

A new command: `diag` and `store` are about a store (`cli/store_cmd.py:20`), and the temp folders serve every store. It is exempt from store selection, like `sandbox` and `host-check` (`cli/app.py`), and runs with no store or a broken one.

No store record is consulted. A store's pointer to a folder is the allocation name in an ask's scratch evidence (`scratch_allocated`, `scratch_retained`, `scratch_removed`; `ask_scratch.py:355-366`), in whichever store served that ask; one temp folder serves all stores, so "no record found" would read as "unused".

**Roots.** Candidates that do not exist are omitted. An inspection error is `unreadable`. Roots are deduplicated by path spelling first. An `ok` root is then checked with `lstat` and deduplicated by device and file ID, keeping the first spelling. A zero file ID cannot establish identity. Only `ok` roots are opened for enumeration.

| State | When |
|---|---|
| `network` | Windows: a UNC or device path (decided from the text, before any access) or a drive that is not local (`GetDriveTypeW` in `temp_names.py`) |
| `linked` | Windows: any component, from the drive down, is a reparse point (checked one by one without following); POSIX: the root itself is a symlink |
| `unreadable` | cannot be inspected or listed |
| `ok` | otherwise |

Windows attributes are read with `GetFileAttributesW` or the directory record (`st_file_attributes`), so every reparse tag counts, not only links, and nothing is followed to read them.

**Network mounts, a stated limit (accepted by the lead for this read-only listing).** Windows says cheaply that a root is on a network drive. POSIX does not: telling it needs a per-system table of mounts and file system types, which is a second thing to keep right for a command that only reads. So POSIX network mounts and linked parent folders are not detected, and on Windows or POSIX a listing can block on an unresponsive mount inside or under a root. It changes nothing, and Ctrl+C is safe. The help says the same.

**Entries.** All roots are enumerated first, then the found folders are sized. The entries are the direct children of an `ok` root whose name starts with a shared prefix; no other entry is inspected. A symlink, junction or other reparse point is shown as `link`, not opened.

**Size and age.** Only no-follow metadata; no file is opened and no inner name is printed. A link inside counts as itself. After listing a folder its identity is checked again; if it changed, the entry is `unreadable`. Age is the time since the newest modification seen (a future time gives 0).

**Bounds.** One run reads at most 200,000 directory records, whether their names match or not, at the root level and inside folders together, and takes at most 30 s. At either limit it stops reading: no further record is read and no further folder or root is opened. Names already read are listed; a folder not fully counted has `state` `cut`. The text then says `May be incomplete: the limit was reached; entries and bytes may be missing.`, the JSON has `"incomplete": true`, and a root not fully enumerated has state `cut`. The time limit is cooperative: it is checked between records, so one stuck system call can exceed it.

**Output.** Each entry shows label, name, kind (`folder`, `file`, `link`, `unknown` when it vanished or was denied before it could be read), size, age, and state (`ok`, `cut`, `unreadable`). Entries are ordered by root and then by name, and text groups them beneath their roots with readable sizes and ages. `Not searched: N root(s)` identifies skipped roots with their reasons. Entries there, if any, are not listed or counted. Totals cover the searched roots. A root that was not searched because it is `linked`, `network` or `unreadable` is named and leaves the totals as they are; a root left unfinished or unreached by a limit (`cut`, `not_read`) makes every total incomplete. An entry whose state differs from `ok` makes its label's total incomplete. The text explains that totals marked `>=` are lower bounds. Names and roots have control characters escaped and long names are cut in the middle to fit 80 columns. The text ends with: `Listed by name only: a name does not prove PeerHub made it or that it is unused. Nothing was removed.` The help says the same.

`--json` prints one document with `roots` (`path`, `state`), `roots_skipped` (`path`, `reason` using the root state code), `entries` (`path`, `label`, `kind`, `bytes`, `age_seconds`, `state`), `totals` by label (`count`, `bytes`, `complete`), `incomplete`, and `ownership_proven: false`. `bytes` is the counted sum (`null` for an entry if nothing could be counted). `age_seconds` is `null` when unknown.

**Exit:** 0 listing printed (skipped or cut items included); 2 usage; 4 candidates exist but none could be opened for enumeration (a root that was opened and then `cut` counts as opened). A candidate not reached before a limit has state `not_read`.

**Writes nothing:** no create, write, rename or delete by the command, the config home included. Interpreter bytecode caches and file-system access times are outside this.

**Residual.** In a shared temp root another process can change entries during the run; the listing can then be stale. A folder swapped for a link and back within one folder listing could add another tree to a size; nothing from it is named and nothing is changed.

## Tests first

`tests/communication/temp/` uses isolated temp roots and injected filesystem faults where needed.

| Case | Expected |
|---|---|
| One entry per shared prefix, and unrelated names | listed with label, size, age; others absent |
| Look-alike with user files | listed, the ownership sentence present, no inner name |
| A reparse point that is not a link (injected attributes) | not entered |
| Junction (Windows) or symlink as entry and inside, to a tree outside | `link` / counted as itself; outside sizes not included |
| Root that is a symlink or junction; UNC value | `linked` / `network` (never accessed) |
| Access denied on a child, an entry, a root; entry that vanishes | marked, the rest listed; exit 0, or 4 with no `ok` root |
| Record limit (also filled by unrelated names) and time limit (injected) | no record read after the limit; `cut`, `>=`, the may-be-incomplete line; after a fully sized entry, its label total is still `complete: false`; a cut only root exits 0; later roots `not_read` |
| Relative `TMPDIR` / `TEMP` with a current folder that holds it | listed; the root is the absolute path the creator uses |
| Control characters in a name; 80 columns | escaped, fits |
| Files, names and times before and after; no store; broken store; empty config home | unchanged; runs |
| `temp_candidates` contains `tempfile.gettempdir()` and `temp_parent_without_probe()` under each temp-variable setting, `TMPDIR=.` included; the latter returns what it did. Separately: when no temp folder is usable and both fall back to the current folder, the listing does not include it | holds |
| Every creator's prefix comes from `temp_names` (scan of `peerhub/` for `"peerhub-` temp literals) | holds |

## Documents

`docs/requirements.md` (requirement naming the tests), CLI help, command reference, `changelog.d/`, the issue. Not the guide: it holds decisions only and has no room without rewording other rules.

## Not in this PR

Marks written at creation, any proof of ownership or disuse, and removal of any kind, including a hidden or disabled path. All are [#1375](https://github.com/greatgc-flow/peerhub/issues/1375). No automatic run and no `diag` count.

## Alternatives

- A mark at creation: needed for removal, not for listing; it touches every launch path.
- Probing with `tempfile.gettempdir()`: writes a file.

## Task order

1. `temp_names`, creators use it. 2. Listing and command. 3. Documents. One lane.

## Review record

Independent review by cx.effort, pass bar 91 with no major.

| Scope | Scores |
|---|---|
| With deletion (drafts 1 to 3) | 49, 62, 74 |
| After the cuts (list only with marks, then read-only, two revisions) | 67, 75, 89 |

The last round had no major; its five minor points were fixed in the text and not rescored. Accepted by the lead 12-25 as passed under the owner's rule that small fixes need no new scoring round; the independent code review checks the whole at the end.
