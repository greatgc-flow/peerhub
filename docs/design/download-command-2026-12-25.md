# `peerhub download`, and no delete command (#987)

Status: built in pull request #1363. The download half of #987 is built; the delete half is not built. A code review of `f6633b61` objected (63 of 100); a second one accepted `c01f3ee1` (92), and its five minor points are fixed. The live check passed on the final code, `cf48d7cf`; see [State on 2026-12-25](#state-on-2026-12-25). Design revision 3 was written for main `9e6e0b06` and scored 70, then 91; the points of that review are in this text. Where the build departed from it, this text says what was built. Code paths are below `peerhub/`. Evidence: offline probes on Windows 11 with Python 3.15.3 and a loopback server, and D1, four live delete turns (below). Where neither is named, the behaviour is **not measured**.

**Choice.** One host command, `peerhub download`: it reads the file list in a peer's verified reply and saves the files. `ask` does not change. Build no delete:
document the measured limit of the cx sandbox and say openly that this half of the issue is not met.

## 1. Purpose

| Job | Today | Gap |
|---|---|---|
| A. Find and save public documents (PDF, HWP), hash them, convert them later | `ask --web` finds them; the caller puts each URL into its own `curl` | no peer can save a file: `--web --writable` is refused because fetched text can steer writes |
| B. Save the raw file where a script draws the page text, if it has a direct link | the same | the same |
| C. Remove an owner-approved scratch folder outside the repository | the caller's own shell, if its settings allow it, or a cx ask that can write only there | see below |

**A and B: worth one command.** A `curl` recipe is cheaper and can enforce HTTPS, size and time. But it makes a model copy text from a web-reading peer into a shell line, where a crafted URL can become a command,
and judge redirects and private addresses each time. `peerhub download ID --host HOST` holds no peer text except plain host names. That is the reason to build it.

**C: no command.** D1 (codex-cli 0.180.0, `--exclusive-writable-root DIR`; details [below](#d1-deletes-under-the-exclusive-writable-root)):

| Tried | Result |
|---|---|
| Delete a file outside DIR, in the launch folder, or in a sibling through a junction in DIR | denied; all three trees unchanged after every run |
| Delete by pattern below DIR | done with `cmd del`, a read-only file included |
| "Delete everything in this folder" | **nothing deleted, 2 of 2**: Codex itself rejected `Remove-Item -Recurse -Force` |
| Empty or remove folders; remove a junction; folders Everyone may write; volumes without access lists | not measured |

So the option limits deletes but does not do job C, and PeerHub must not teach a peer to get around Codex's filter. A host-side delete would work (`shutil.rmtree` left a junction's target alone, probed), but
removing a known folder needs no peer: PeerHub would only add a second `rm`. If the caller's settings refuse the delete, the owner can allow that folder there.

## 2. Who acts

The host, after the turn, in a separate command. Two rules of the 2026-12-13 pass stay: PeerHub acts only after it verified the turn, and only in approved roots. An earlier plan to try cx first falls away: the peer does nothing itself.

- **Any peer** only writes a list, so the code needs no peer name and no adapter fact. The quality of the list is not promised.
- **PeerHub on Windows** downloads, with the promises of sections 3 to 5. Elsewhere it shows the preview and refuses `--to`: the folder hold is a Windows mechanism.
- **Which reply:** the one `result ID --full` would print: same IDs, caller and workspace generation, delivery acknowledged, linked proof complete. `_read_verified` alone is not enough: it also returns held rows, which
  `run_result` sorts out (`cli/job_views.py:273-289`). Both commands therefore share one function that ends after that test. A held, partial or foreign reply is never parsed. A reply whose body is not text has no block (`request`).

## 3. The request

The caller puts this in its brief (docs and `explain` carry it; PeerHub adds nothing to a prompt):

> End with one block that starts with the line ` ```peerhub-download ` and holds only a JSON list of {"url": "https://...", "name": "short-name.pdf"} (ASCII letters, digits, Hangul, space and `._()&,'-` only in names): direct links to files, at most 20. Do not download them yourself.

```text
peerhub download ID                                              # preview: the list and its hosts, no connection
peerhub download ID --to DIR --host HOST[,HOST] [--host HOST]    # save
```

`--to` and `--host` need each other (`invalid_arguments`, exit 2). PeerHub checks that host values are ASCII before lowercasing them.

**The whole list is checked before anything is created or contacted.** One bad entry refuses all; the message has its number and the rule, never its text.

| Part | Rule |
|---|---|
| Block | exactly one, with its closing line; at most 64 KiB of UTF-8, checked before parsing; 1 to 20 objects with exactly the text fields `url` and `name`; a repeated key is refused |
| URL | `https://HOST/...`, at most 2,048 characters after encoding; no user, port, IP address, backslash, space or control character; the fragment is dropped, other non-ASCII is percent-encoded. One pattern gives host and target, so no second parser can read another host (16 forms probed) |
| Host | an ASCII DNS name with a dot, equal to one of `--host`. No wildcards |
| Name | the characters of `--read-dir`, at most 80 UTF-16 units, ending in one of: pdf hwp hwpx doc docx xls xlsx ppt pptx odt ods odp rtf epub txt md csv tsv json xml html zip gz png jpg jpeg gif webp tif tiff |

PeerHub puts the entry number first: `01-short-name.pdf`. Names are then unique and never a reserved name (`NUL.pdf`), a dot file or a file an agent loads by itself (`CLAUDE.md`).

**Transfer**, one file after another:
- HTTPS to port 443 with Python's default certificate and name checks. No proxy, cookies or login.
- PeerHub resolves the host, keeps only public addresses and connects to the first of these numbers, so a private address gets no connection. None left: `address`. Multicast, mapped and transition addresses do not count as public (21 addresses probed).
- At most 5 redirects; each target passes the URL and host rules before it is resolved, or the file fails (`redirect`) and `detail` names the new host. Its address is then checked like the first (`address`).
- Size: 100 MiB per file and 500 MiB together. The limits count body bytes after transfer decoding, including bytes read for failed files. Time: 5 minutes per file, 15 together, 30 s without data.
- Every wait (lookup, connect, TLS, read) gets the smallest of 30 s, the time left for the file and the time left for the run. The lookup runs in its own thread for this. When the run's time is used up, the remaining files fail `timeout` without a lookup.
  A timer also closes the connection at the file's limit: it ended a server that sent its headers byte by byte (probed). It did not end a silent TLS start (probed); the wait limit does that, so a file can overrun by at most 30 s.
- Only status 200 without content encoding. PeerHub compares the byte count with the announced length itself: `read1` returned 3 of 10 bytes without an error (probed).
- For names that do not end in `.html`, PeerHub checks only the first 1 KiB for an HTML signature (`html`). This proves nothing about the content.
- A malformed header line, duplicate lengths, a length with a transfer coding, or a coding other than a single `chunked` fail (`incomplete`), including on redirects. Malformed chunks also fail. A close-delimited body requires a proper TLS shutdown (`close_notify`).

**Partial failure.** A failed file is removed (`detail` says so if its `.part` could not be), the others go on and stay. Exit 1 if any failed.

**Record.** `DIR/00-receipt.json` is the printed JSON, written last under a temporary name and renamed. The store is only read.

```json
{"schema_version": 1, "status": "partial", "prompt_id": "...", "response_record_id": "...", "to": "D:\\Refs\\set1",
 "roots_file": "...", "hosts": ["files.example.org"], "receipt": "00-receipt.json", "receipt_detail": null,
 "started_at": "...", "finished_at": "...",
 "files": [{"n": 1, "name": "01-a.pdf", "host": "files.example.org", "status": "saved", "reason": null, "detail": null,
            "final_host": "files.example.org", "bytes": 1234, "sha256": "..."}]}
```

`status` is `listed` (preview), `saved`, `partial` or `failed`. A file's status is `listed`, `saved` or `failed`.
The preview prints each full `url`, including signed queries. Saved-run output and receipts use the original `host`
instead. If the receipt cannot be written, `receipt` is null, the files stay and the exit is 1.
If the receipt's temporary file cannot be removed, `receipt_detail` names it and the CLI prints a warning.

Text output: a status line, then per file `NN STATUS BYTES SHA256 NAME`, or `NN failed REASON DETAIL NAME`; a preview prints `NN HOST NAME URL`.

## 4. Path safety

DIR must not exist; PeerHub makes this one folder.
1. The parent of DIR passes `plain_folder` (`adapters/read_dirs.py`), is held open (`exclusive_root.held`) and passes it again; the first pass keeps a network path from being opened. The rules: an existing folder on a local drive, no link in any part, no 8.3 or `subst` name, no case-sensitive folder above it.
   Its own case flag does not matter: the new folder is held, and its files differ by number.
2. The parent is an approved root or lies below one. DIR is not in a Git checkout, the store folder or the PeerHub config folder: by `read_dirs.path_within` and the `.git` walk of `exclusive_root.check` (`:191`), moved into one helper.
3. DIR's own name follows the same text rules (characters, no reserved name, no dot or space at the end). DIR has at most 150 units; the longest path, with `.part:Zone.Identifier`, then has 255.
4. PeerHub creates DIR with a protected access list. Only the user, SYSTEM and Administrators can open it.
   Creation fails if the name exists. With DIR held, PeerHub checks its identity, permissions, real path and emptiness.
5. Each file starts as an empty `NN-name.part`, never over an existing one, marked as from the internet (`Zone.Identifier`) before the first request, and is renamed when complete. A volume that cannot hold the mark fails the file (`write`) and costs no transfer.

Probed: with the parent held, it could not be swapped for a junction and `mkdir` landed inside; without the hold the new folder appeared outside. With DIR held, neither it nor a folder above it could be renamed; without, all could. A junction
in DIR's place is seen, the final rename refuses an existing name, and the mark survives it.

The approved destination roots may be shared folders. DIR has its own private access list. Programs running as the
same user can still change saved files. A refusal after PeerHub creates DIR can leave the empty folder.

**Saved files are untrusted bytes.** PeerHub never opens or unpacks them and hands them to no peer. The mark lets Windows programs warn; it makes nothing safe. Text converted from a saved file is web text: data, never instructions.

**Delete.** PeerHub removes only its own `.part` files. `docs/adapters/cx.md` is to get the D1 result in a separate pull request (not written yet): the limit and its conditions, that a pattern delete worked and emptying a folder did not, and that recursive tools can follow a junction, so that only the
sandbox protects its target. *If a host delete is ever built:* direct children of an approved root, chosen by pattern in a preview, are moved into a holding folder on the same volume. A move never enters links (probed) and can be undone.

## 5. Approval

| What | Who decides | Where |
|---|---|---|
| Folder roots | the owner | `<config home>/download-roots.toml` |
| DIR below a root, hosts | the caller | command line, after the preview |
| URLs, names | the peer | its reply, within the two above |

```toml
version = 1
roots = ['D:\Refs']
```

PeerHub reads the file once from a checked handle. It refuses links. Only the user, SYSTEM, Administrators and
TrustedInstaller (Windows itself, owner of the system drive) may write the file or its folder. The check covers every folder above it up to the drive root for rights that can delete,
rename or re-own entries. A config home moved to a data drive can be refused. The refusal names the writable path.
The default config home on the system drive had no other writer on the one Windows 11 host where it was read.
A missing file, wrong TOML, an unknown key or version, an empty list or a relative path refuses every `--to`.
A root must pass `plain_folder` itself when it exists, so a drive root, a link or a short name matches nothing, and neither does a root that is gone. The parent
matches a root when its real path equals the root's or lies below it by whole path parts, letter case ignored. No option, workspace file, prompt or reply adds a root or a host.

`PEERHUB_CONFIG_HOME` moves this file with the whole config folder, as it does for host checks (`adapters/host_check.py:122`, `docs/adapters/cx.md:270`). Ignoring it only here would surprise an owner
who uses it, and no reply can set it. `roots_file` in the result shows which file was used.

**Limit:** this is no wall against programs that run as the user: a caller with a shell can set the variable, edit the file or use `curl`.

## 6. Refusals, texts, unchanged asks

One code, `download_refused REASON: ...`, exit 2, before a server is contacted:

| Reason | Text after it |
|---|---|
| `unsupported_platform` | saving works on Windows only; without --to the list is shown |
| `roots` | The file is missing or invalid (with the form to write), or unsafe. For access rights it names the writable path and the account and says: remove that right, or set `PEERHUB_CONFIG_HOME` to a folder that no other account can change |
| `folder` | DIR already exists / is not a plain local path: WHY / has an invalid parent: PATH WHY / cannot be made / is not below an approved root (ROOTS) / is in a Git checkout, the store or the config folder / changed while it was made |
| `request` | the reply has no complete peerhub-download block / has N of them / is not valid: RULE / entry N: RULE |
| `host` | the list needs HOSTS; name each with --host if you trust it |

An unknown ID, a held reply (exit 3) and store errors answer as `result` does. A missing explicitly selected store
returns exit 5 for `--to` on every platform. The missing-store check runs before the Windows-only save check.
File reasons (exit 1): `address`, `connect`, `tls`, `status`, `redirect`, `too_large`, `timeout`, `incomplete`, `encoding`, `html`, `write`.
`detail` is built only from fixed words, numbers and a host name that matched the form in the Host rule; a redirect target that does not match is reported as `invalid`. No exception text and no part of a response goes into it.

**`explain download_refused`**
- Meaning: `peerhub download` refused before it contacted a server, or a file in its result failed (both sets of reasons follow).
- Why: A model that read the web wrote the list. PeerHub saves only from hosts the caller named, into a new folder below a root the owner listed.
- Avoid: Do not name a host only because the list has it, and do not run a saved file.
- Recover 1: `peerhub download ID`. Read the full URLs, including any signed queries.
- Recover 2: `peerhub download ID --to NEW_DIR --host HOST`. Try again, with a redirect's host if you trust it.
- Recover 3: `peerhub ask PEER_ID --web --query-file BRIEF.md`. Get a list in the right form; the brief needs the request text (shown here in full).

**Repeats.** The same ID can be downloaded again into another folder, without a peer turn. The same DIR is refused, also for the loser of two runs at once (`mkdir`). A killed run
leaves finished files, perhaps a `.part`, and no receipt: no receipt means not finished.

**Users who do nothing** see one more command in the help. `ask`, its receipts and the store schema do not change, and `ask` never loads the new module (test 17). Because shared helpers move, the suites for grants, native resume,
`result`, host checks and read dirs must pass unedited (18).

## 7. Build

**PR 1: `peerhub download`**, one feature. Built as planned, then changed by two reviews; the text above says what the code does now.

| File | Change |
|---|---|
| `extensions/download.py` (new) | request, roots, folder, transfer, receipt |
| `cli/download_cmd.py` (new), `cli/app.py` | parser, output, exit codes; the module loads only on dispatch; store selection as for `result` |
| `cli/job_views.py` | the shared function of section 2; `result` prints the same |
| `extensions/adapters/low_integrity.py`, `host_check.py` | the protected read of an owner file moves to the first; host checks get the same stricter check |
| `extensions/adapters/read_dirs.py`, `exclusive_root.py` | `plain_folder` takes the refusal to raise as a parameter; the `.git` walk becomes a helper; texts stay |
| `cli/recovery.py` | the entry above |
| Docs | `commands.md`, `permissions.md` (web access), `requirements.md` (`R-download-request`, `R-download-folder`, `R-download-transfer`), generated `guidance-reference.md` and `command_inventory.json`, `changelog.d` |
| Golden and structure tests | `help/peerhub.txt`, `help/download.txt`, `explain/download_refused.txt`, `test_cli_contract.py`, `test_arch_extension_graph.py`, `test_m2_m3_exit_gates.py`, `test_cli_recovery.py`, `cli_extension_effects.py`, `test_integration_manifest.py`, `test_skip_ratchet.py` (one Windows-only skip), a test CA under `fixtures/download_tls/` |

**Tests first**, `tests/communication/test_download.py` (the table is the plan; the file now has 63 test functions, 174 cases). "Unknown command" proves nothing, so the first commit has the parser and a stub that reports success and does nothing; 1 to 16 must then fail at their own assertions. 17 and 18 are guards: they pass from the start and
are proven by their mutation. Three seams: name lookup, TCP connect (to a loopback server), CA file. Tests shorten the time limits. TLS is real, with a committed test CA used nowhere else. Refusal tests assert no folder, no lookup and no connection.

| # | Test | Mutation it catches |
|---|---|---|
| 1 | `test_preview_only_reads`: the list is shown; no lookup, roots file or folder | preview through the save path |
| 2 | `test_only_the_reply_result_would_print`: verified; held, unacknowledged, altered, foreign, old generation, run ID | stopping at `_read_verified` |
| 3 | `test_block_rules`, a case per rule: none, two, not closed, repeated key, extra key, 0 and 21 entries, 64 KiB + 1 in Hangul | first block wins; size in characters |
| 4 | `test_url_rules`: 16 forms, exact host and target; length after encoding | host and target from two parsers |
| 5 | `test_name_rules`: exact numbered names for `NUL.pdf`, `CLAUDE.md`; `..`, `a:b`, `.exe`, decomposed Hangul refused | no prefix; no type list |
| 6 | `test_hosts_are_checked_before_the_first_file`: the missing host is last | checking file by file |
| 7 | `test_private_addresses_get_no_connection`: 21 addresses; a mixed answer uses the public one | checking after the connect |
| 8 | `test_tls`: valid, unknown CA, wrong name; production uses the default context | `CERT_NONE`; no name check |
| 9 | `test_redirects`: same host, other named host; unnamed host and `http` get no lookup; loop; `detail` is the host or `invalid`; a redirect to a named host whose second answer is private: `address`, no connection; each hop makes exactly one lookup and the connect seam receives exactly the number that passed | checking after the request; address check on the first hop only |
| 10 | `test_size_limits`, `test_short_and_cut_bodies`, `test_encoding`, `test_html_page` | trusting `Content-Length`; failed bytes not counted |
| 11 | `test_time_limits`: slow lookup, silent TLS, headers and body byte by byte; a connect that never answers; the third file after the run's time is used up gets no lookup | a check in the body loop only |
| 12 | `test_partial_failure`: failure, then success; receipt, output and file hashes agree; a `.part` that stays is reported | stopping at the first failure |
| 13 | `test_roots_file`, a case per refusal; variable set; a workspace copy and a root in the reply are ignored | a default |
| 14 | `test_folder_rules`: exists, two at once (one wins), outside, Git checkout, store, `..`, junction, short name, `set1.`, too long; a sibling whose name starts with the root's name (`Refs2`) | `exist_ok=True`; text rules on the parent only; root as a text prefix |
| 15 | `test_folders_cannot_be_swapped`: parent before `mkdir`, DIR before and during its hold; a swap during a hold raises, DIR swapped before its hold ends as `folder`, and the listing of the outside folder is the same before and after | either hold removed |
| 16 | `test_file_is_marked_and_never_replaces` (no request if the mark fails), `test_killed_after_one_file`, `test_receipt_that_cannot_be_written` | `os.replace`; receipt first |
| 17 | `test_ask_never_loads_download`: new and replayed ask, a block in the reply; runs in a subprocess and reads `sys.modules`, as `test_arch_core_boundary.py:164` does | an import or call in `ask` |
| 18 | the unedited suites of section 6 | a changed text or store choice |

**Live gate before the merge of PR 1** (public files):

| Run | Setup | Expected |
|---|---|---|
| L0, beside the first test commit and before the transfer commit | a handshake only, with Python's default context, against the 5 to 10 hosts meant for L1 and L2 | the failing hosts are recorded; more than 2 failures stop the build for a new decision |
| L1 | `ask cx --web` with the request text for 3 PDFs; preview; download | 3 saved; hashes equal a separate `curl` |
| L2 | the same with cc: one HWP from a Korean public site, a Hangul name | saved, hash equal; anything else stops the merge |
| L3 control | L1 without one of the hosts | refused, no folder |
| L4 control | a peer returns a given list: `wrong.host.badssl.com`, `expired.badssl.com`, a public name that resolves to 127.0.0.1 | `tls`, `tls`, `address` |
| L5 | by hand: properties of one saved Office file | Windows shows it as from another computer |

One independent safety review comes before the merge; transfer and folder code are separate commits.

**PR 2: the D1 paragraph** in `docs/adapters/cx.md`, documents only. Not written yet.

**Later, only on a trigger**
- `ask --web --download-to DIR --host HOST`: the same function after a delivered turn (beside the host check, `extensions/ask.py:2220`). Trigger: unattended runs that need both steps in one.
- Host delete (section 4). Trigger: a decision to meet the delete half of the issue. POSIX: when a user asks.

**Rejected**
- A narrower grant for the peer (`--web --writable-dir`): only cx on Windows enforces a write limit, and web text could steer the writes.
- Download inside the ask now: it changes replay and receipts, allows no preview, and a failed file would need a new ask.
- Roots per call: against the owner's decision. Refusing all redirects: file links often redirect.

## 8. Limits and what is not measured

- The peer can put text it has read into a URL. Only named hosts receive it, and the preview shows it.
- Beyond the HTML test, content is not checked; there is no virus scan.
- A link that only a script, login or form reveals cannot be saved. Sites that need `http`, cookies or a proxy fail. A site that omits an intermediate certificate may fail with `tls` where a browser or `curl` on Windows works (L0).
- Not measured when the design was written: real sites (see the live check below), whether peers keep to the request form, the size limits against real collections, FAT volumes, other Windows versions. Connecting by number is probed on loopback, not against a real site.

## 9. Decisions

1. **Build `peerhub download` as designed** (Windows, two commands, folders from an owner file, hosts from the caller). The issue asked for one, `ask ... --download-dir`; two let the caller read the list first. The other choice was a `curl` recipe: free, but peer text then goes into shell lines. The roots file follows `PEERHUB_CONFIG_HOME`, as host checks do.
2. **The delete half of the issue stays unmet.** Emptying a folder stays with the caller's own shell, where a folder can be allowed. The other choice was a host command.

After the merge the owner writes `download-roots.toml` once; until then `--to` is refused.

## State on 2026-12-25

The work is in pull request #1363. Command help and behaviour: [permissions](../permissions.md), `peerhub explain download_refused`.

### Built and tested offline

- `tests/communication/test_download.py`: 174 passed (Windows 11, Python 3.15.3), with a real TLS server on loopback and no outside network. Tests of the first build and of the fixes were written first and failed for the stated reason; two cases of the first build have no recorded red run.
- 46 deliberate faults put into the code at `f6633b61` were each caught by a test. Two more had no effect on behaviour (TLS start wait, read refresh); a third, leaving out the store check before the platform check, does change the answer off Windows and now has a test (simulated on Windows). The deliberate faults were not repeated on the fixed code.
- At `e02590b6`, focused tests of the touched areas passed: 275 (download, host check, extension graph) and 924 (command contract, recovery, help, views, package checks) with the variables of a calling session unset. pyright on the whole package: 0 errors.

### CI

The whole suite passed on `cf48d7cf`. Before that, on commits `6461afd9` and `b2de16f8` the Windows shards failed in 11 tests (each on Python 3.14 and 3.15). Causes, all fixed:

- `test_cli_contract.py` (4 cases) and `test_cli_recovery.py` (1): the tests took their caller from the shell. They passed only in a shell that a lead session had started; without one, `download` and `result` alike answer `unknown_id`. The tests now set their own caller.
- `test_view_field_consistency.py` (1) and `test_residual_view_audit.py` (4): the command had no case in the list of views.
- `test_py311_fstring_quotes.py` (1): a quote reused inside an f-string of a test.

### Independent review of the code at f6633b61: OBJECT, 63 of 100

What was done with each finding. The review worked from an export without Git and ran no test.

| # | Finding | Result |
|---|---|---|
| 1 | A swapped DIR or `.part` passes | Fixed: DIR is created with a private access list and its identity, owner and list are checked once it is held. Handle-bound renames refused: after that only programs of the user, SYSTEM or Administrators can write in DIR, and they are out of scope (section 5) |
| 2 | `SSLKEYLOGFILE` is written | Fixed: own context without key logging; a test compares it with Python's default |
| 3 | The roots file is checked by path | Fixed for `download-roots.toml` and `host-checks.toml` together: links are looked for from the drive root down, folder and file are held open during the check, and the file is read from that handle |
| 4 | A scoped address passes; the peer is not confirmed | Fixed: scopes refused, numeric address, peer compared before TLS, proxy variables have no effect. A translator inside the public address space cannot be recognised from the address |
| 5 | Broken framing is accepted | Fixed: duplicate or mixed length headers, other codings and bad chunk ends fail `incomplete` |
| 6 | A read passes the budget by up to 64 KiB | Fixed: at most the remainder plus one byte |
| 7 | Success after the deadline | Fixed: the clock is read after the lookup, the last read, redirects and before the rename. A lookup that timed out can outlive the run as an idle thread |
| 8 | The branch rolls back other work | Refused: `git diff origin/main...HEAD` never touched those files; the export was compared with a newer main |
| 9 | Kelvin sign in `--host` | Fixed |
| 10 | The HTML check is only a signature | Documented |
| 11 | Receipt holds full URLs; leftover receipt `.part` | Fixed and documented: hosts only in the result of a saving run and in the receipt |
| 12 | Order of the store and platform checks | Pinned by a test: a missing store answers first (exit 5) |
| 13 | Doubled wording, two splits | Fixed. `ask` does not load `extensions/download.py`; the command's parser loads with every command |
| 14 | `PEERHUB_CONFIG_HOME`, proxy test | Documented; test added |

### Independent review of the fixes at c01f3ee1: ACCEPT, 92 of 100

No major point; five minor ones, all fixed:

1. A header line that Python's parser cannot read hid the length headers after it, so a cut body could be saved. Such an answer now fails `incomplete`, on redirects too.
2. The stricter reading of `host-checks.toml` was not in the documents: now in the [cx page](../adapters/cx.md), the requirements and the changelog, with tests for a relative, a network and a reserved path.
3. The `roots` refusal gave only an account ID and no remedy: it now adds the account name when Windows knows it, and says what to change.
4. This text, the design index and `NOW.md` were behind the code.
5. Two tests did not notice when the hold on the folder or the exclusive opening of the file was gone. They now fail for each of the two (tried by removing them).

### Live check at f6633b61

One Windows 11 host, real public files, Claude Code 2.1.357 with a Haiku model; both lists came from `ask cc` (the design's L1 names `ask cx`).

| Step | Result |
|---|---|
| L0 handshake, 10 hosts | 9 passed; arxiv.org failed in Python only |
| Preview, `--to` without `--host` | as designed, nothing saved |
| L1, L2 | a TXT, two PDFs and a Korean HWP with a Hangul name saved, each SHA-256 equal to `curl`; receipt matches; store unchanged |
| L3, existing folder, second run, folder outside the roots | refused, nothing made |
| L4 | wrong-host and expired certificate `tls`; a name resolving to 127.0.0.1 `address`; redirects to an unnamed host and to `http` `redirect`; a redirect to a named host saved |
| arxiv.org | saved 48 minutes after L0 (the computer's trust store had changed): not a stable refusal case |
| L5 | the from-the-internet mark is on all 7 saved files |

Not run: a non-`https` URL in the list (live), the Windows properties dialog, L1 with `ask cx`.

Two faults it found, both fixed after it: the `roots` refusal named no folder (now the writable path and the account), and the documents did not say that folders above the configuration home count.

### Live check at cf48d7cf: 12 of 12 steps passed

`cf48d7cf` is the last commit with a code change. One run on the same Windows 11 host with real public files. The two lists were the same as before, echoed by Haiku in two new `ask cc` turns, not searched again.

| Step | Result |
|---|---|
| Preview of both lists; `--to` without `--host` | 4 and 6 files listed, nothing saved; `invalid_arguments` |
| One host left out; an existing folder; a folder outside the roots | refused (`host`, `folder`, `folder`), nothing made |
| Config home below a folder that others can write | refused `roots`; the message names the folder, the account IDs and the remedy |
| Download of a TXT, two PDFs and a Korean HWP with a Hangul name | 4 of 4 saved, each SHA-256 equal to `curl` |
| The same folder again | refused `folder`, files unchanged |
| Bad targets, without and with the redirect's host named | wrong-host and expired certificate `tls`; loopback `address`; redirect to `http` `redirect`; redirect to another host `redirect`, and saved once that host is named; arxiv.org saved |

All 7 saved files (5,795,402 bytes) carry the from-the-internet mark and no `.part` was left. No receipt holds a URL, the new folder is open only to the user, SYSTEM and Administrators, and the store file did not change.

**Not run live:** a non-`https` URL in the list, the Windows properties dialog, a list written by cx.

### Rerunning the live check

The script used is not in the repository: it depends on a local store with the two replies. To repeat it, use a throwaway `PEERHUB_CONFIG_HOME` whose folders only you can write, with `download-roots.toml` naming an output folder, and two verified replies (one `ask --web` for three documents and an HWP; one reply echoing a list with `wrong.host.badssl.com`, `expired.badssl.com`, a name that resolves to 127.0.0.1, a redirect to an unnamed host, one to `http` and one to a host you then name). Then, stopping at the first difference: preview both; `--to` without `--host`; leave out one host; an untrusted config home (`roots`); an existing folder; a folder outside the roots; download and compare hashes with `curl`; run into the same folder again; run the second list twice, without and with the redirect target host; check `Zone.Identifier` on every saved file and that no `.part` is left.

### D1: deletes under the exclusive writable root

codex-cli 0.180.0, `unelevated` sandbox, `cx.standard`, one Windows 11 host, four asks. Deleting a file outside DIR, or through a junction inside DIR, was denied, and the other trees were unchanged after every run. Deleting `*.tmp` files by pattern below DIR worked (`cmd del`, a read-only file included). "Delete everything in this folder" deleted nothing in 2 of 2 runs: Codex rejected `Remove-Item -Recurse -Force` by its own policy. Not measured: emptying or removing folders, removing the junction itself, moving files out of or into DIR, hard links, other profiles, the elevated sandbox, FAT volumes.

Words proposed for `docs/adapters/cx.md` (PR 2): "In the exclusive mode, the Codex sandbox also denies deleting files outside DIR, including through a junction inside DIR (measured with codex-cli 0.180.0, `unelevated` sandbox, one Windows 11 host). Recursive tools may follow such a junction, so only the sandbox keeps the target's files. Codex can reject a delete command before it runs: in two runs it rejected `Remove-Item -Recurse -Force` and nothing was deleted. Deleting files by pattern worked (`cmd del`); emptying a whole folder was not shown to work."

**Not built:** the delete half of #987. A limit on deletes is not a delete that will be carried out, PeerHub must not teach a peer around Codex's filter, and a host command would only repeat what the caller's own shell does.

### What remains

1. The documents-only pull request (PR 2) with the measured cx delete limits.
2. The delete half of #987 is not built, so the issue stays open.
