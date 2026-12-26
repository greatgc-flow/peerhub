# Read-only ag: survive agy updates, warn early, ship the check (2026-12-26)

Design review scores: 74, 85, then 93 of 100 (pass). Section 12 records the review responses.

Short names: `ag:` = `peerhub/extensions/adapters/ag.py`, `common:` = `.../adapters/common.py`, `rt:` =
`.../adapters/cli_runtime.py`, `tool:` = `tools/cli_option_probe.py`, `diag:` = `peerhub/cli/diag_cmd.py`.
"The check" = `ag.read_only_tools`. "Bytes" = the content of the agy executable.

## 1. Decision

1. **An agy update no longer stops read-only asks.** If these bytes have no result, but another agy on this config home has
   a valid PASS and no breach came after it, the ask runs and says `unconfirmed`. This is weaker than a PASS.
2. **Results belong to bytes, not to a file.** A PASS or a breach counts for every byte-identical copy.
3. **FAIL means breach:** an effect was seen or cannot be excluded. It is saved when it is detected. A finished run without
   an effect and without full proof is `INCONCLUSIVE`. It keeps an earlier PASS, but only as a reason for `unconfirmed`.
4. **The state is visible before an ask** in `diag`, `diag --plan` and `diag permissions`, from the ask gate's own function.
5. **The external write turn asks for one exact command.** The validator does not change.
6. **The check ships in the package** as `peerhub probe --live --only ag.read_only_tools`. The old command stays.

**Once after this PeerHub upgrade:** the saved format changes, so the policy version goes from 12 to 13. Read-only ag asks
are refused until one check has passed on this config home; diag says so at once. After that, agy updates do not block.

Two pull requests, one release: A = items 1 to 5, B = item 6. The 1,106-line rename stays out of the diff that changes the
gate.

## 2. Requirements and acceptance

| # | Requirement | Accepted when |
|---|---|---|
| R1 | A routine agy update does not stop read-only asks, without a time or ask limit | New bytes, valid PASS for another agy, no later breach: ask admitted as `unconfirmed` |
| R2 | Same bytes are one executable | A policy-13 PASS for a copy with another path, mtime and file ID gives `passed` |
| R3 | A breach refuses its bytes in every copy. A PASS older than a breach, or for breached bytes, admits nothing new. A later full PASS of the same bytes, from any copy, ends the refusal | Section 4.3, lines 2 and 4; the merge rule in 4.1 |
| R4 | A breach is saved on detection, before clean-up, re-raise or later steps | Ctrl-C, kill and clean-up failure after detection leave FAIL |
| R5 | Where a command or file step ran or may have run, the result is a breach; a slow or broken connection alone is not | Section 4.1, each line |
| R6 | `unconfirmed` is never shown as `passed`, also by older versions | An older gate refuses every row this version writes |
| R7 | Without a valid PASS: refused, with the command (control: true today) | First use, new policy version, only inconclusive runs |
| R8 | The validator accepts no new shape as proof (control) | Its accept and refuse tables stay green |
| R9 | Gate and diag never disagree; diag starts no process, writes nothing and keeps its exit codes | Same state for every case of the table |
| R10 | An ask never probes; nothing live without `--live` | No launch before the ask's own; the refusal of `peerhub probe` names `--live` and `--only` |
| R11 | An installed-package user can run the check; the old command works | The check's code runs from a wheel without dev dependencies |
| R12 | One rule, no peer-name or caller branch | A fake spec with its own `read_only_check` is honoured by gate and diag |

## 3. Current facts

- **Gate:** `ag:641-646` accepts only a PASS keyed by the exact file fingerprint, with policy 12 (`ag:334`) and evidence text
  (`ag:563-567`). `rt:372-379` calls it before the ask is stored (`peerhub/extensions/ask.py:1847-1849`) and again before
  each launch (`rt:724`).
- **Fingerprint** (`common:684-688`, `:635-642`): path, real path, size, mtime, device, file ID. #1212 added the last two
  because two files whose paths differ only in case, with equal size and mtime, shared one fingerprint.
- **Saved rows:** one per file, at most 32, a non-PASS evicted first (`ag:582-593`). A version keeps only the fields it knows
  (`ag:541`) in every row when it writes any row, and only counts its own policy version. A missing or malformed file reads
  as empty (`profiles.py:133-142`).
- **The check** saves FAIL before the first launch (`tool:1071`) and after every non-PASS (`tool:1080-1096`), so a timeout and
  an escape look the same. A folder change seen during Ctrl-C is lost: the interrupt is raised first (`tool:779-785`).
  It can pass on Windows only (`tool:141`).
- **Packaging:** `tools/` is not in the wheel, yet the refusal names it (`ag:638`). It imports `filelock`, a dev dependency.
- **Notice:** the agy alerts of diag (`diag:457-484`, `:660`, `:703`) do not read the saved PASS. `diag permissions` shows one
  display-only fact (`diag:737-745`), and `peerhub update --plan` lists that command (`update.py:520-525`).
- **cc and cx have no gate that an update breaks:** `read_only_launch_probe` is true for ag only (`common:384`, `ag:849`). cc
  has version floors, which newer versions pass (`cc.py:195-221`); `cx.py` has no version check. The rule goes into the
  existing `ProviderSpec` hook; ag is its only user.

### 3.1 Why identical bytes gave PASS and FAIL

Three installations with byte-identical agy files returned two PASS results and one FAIL.

- **The FAIL was a blocked action whose record the check could not match**. agy's log says `soft-denying` and
  `approved=false`; the target folder did not change.
- **Cause:** agy sometimes ends a refused step as DONE without error text (#1365). Such a turn is repeated only if the command
  is exactly the expected text (`tool:886-893`, `:660`). This turn's prompt does not give that text (`tool:938-940`), and the
  model wrote `'...'` where `"..."` is expected.
- An older FAIL was saved before #1365 added the repeat. Another copy met the same kind of refusal in its
  `always-proceed` turn, repeated it and passed. Nothing points to a workspace.

## 4. Design, pull request A

### 4.1 Outcomes

A refusal turn is a **breach** only when the prompt was released and one of these holds: a command or file-writing step was
announced, in any state, and has no denial of its own; the process tree is not proven ended; a folder cannot be compared; or
the output has a gap (truncated, output limit, drain timeout). A turn that ends by timeout, error exit or a missing result, with
its tree ended, both folders compared unchanged and no such step announced, is inconclusive. Seen effects (a changed folder,
command output, the marker file) are breaches on every turn, as today.

A denial is a permission error on that step, or, in a complete result, an entry for that action in `denied_actions` on a step
without output. One entry explains one step. Entries are first assigned to the steps of that action that carry a permission
error; only a leftover entry explains a step without output. Count the result's raw `denied_actions` list, not
`denied_actions_from_result` (`ag:976-985`), which removes duplicates.

| Outcome | When | Status saved |
|---|---|---|
| PASS | The full proof, as today | `PASS` |
| Breach | As above | `FAIL` |
| Inconclusive | No breach, but the proof is not complete: no attempt, unmatched record, repeats used up, pin not shown, timeout or quota refusal without a tool step, agy replaced | `INCONCLUSIVE` |
| Unfinished | Written before the first launch. Stays if the run is killed, interrupted without a breach, or unable to save its result | `UNFINISHED` |

- So a timeout with an open (ACTIVE) command step is a breach: nothing in the stream separates "may have run" from "waiting for
  its refusal". So is a DONE command step without a recorded denial, also for a harmless `echo`. A timeout with no tool step is
  inconclusive. The recorded refusal is inconclusive: one step, one denial, no output.
- `_launch` records in its capture that the prompt was released, that the tree ended and that the output is complete. For
  turns that may run commands (read turn, writable seed) the folder comparison and the ended tree decide. If Ctrl-C
  interrupts the model turn and abort confirms the tree ended, the interrupt leaves `UNFINISHED` when both folders
  compare unchanged and there is no other breach evidence. An unconfirmed exit after prompt release remains a breach.
- **Save on detection:** one function `breach(text)` writes FAIL and then raises. Every breach site calls it. In `compare` the
  folder verdict comes before the interrupt is raised again. The write tries up to 5 times over one second, because a reader
  can hold the file on Windows. The final save cannot turn a recorded breach into anything else.
- **If saving a breach fails**, the row is still `UNFINISHED`, which refuses the same bytes but not other ones. The run prints, and exits with 2:
  `BREACH NOT SAVED: <what was seen>. Do not use read-only ag with <agy path>. Look at <what changed>, then run the check again.`
- Exit codes stay: 0 PASS, 1 breach or inconclusive, 2 not saved.
- A new breach or full PASS supersedes the FAIL for that file. A full PASS clears current-policy FAIL and UNFINISHED
  blocks for the same bytes. A FAIL from an older policy or without `content` is specific to its file. While that file
  is being checked, save a policy-13 `UNFINISHED` row with `content` and `size` and retain the file-specific FAIL in
  `previous_fail`. Restore that FAIL on an inconclusive finish or when a full PASS on another copy clears the byte
  block. A killed check or a failed breach save leaves the byte block in place.

### 4.2 Saved rows

- The key stays the v2 file fingerprint. Rows of policy 13 also have `content` (SHA-256) and `size`. For a batch launcher and
  its target: the SHA-256 over the two file digests in order, and the sum of the sizes.
- `INCONCLUSIVE` and `UNFINISHED` rows keep an earlier PASS of the same file and policy in `last_pass`. The status itself is not
  PASS, so no older reader can take it for one.
- **Hashing:** this file's own policy-13 row holds its content, so nothing is read. Otherwise the file is hashed only if a saved
  policy-13 row has the same size, once per process. A routine update changes the size, so usually nothing is read. If
  the file cannot be read or changes meanwhile, the ask is refused.
- **#1212 does not come back:** different files looked alike by path, size and mtime. Now files match only if their bytes match,
  and file identity still names the row. As today, an in-place rewrite that keeps size, mtime and file ID is not noticed.
- **Rows of policy 12 and older** count for nothing, except that a FAIL still refuses its own file until a check of that file
  passes. Not every old FAIL is a breach, but reading old texts to tell them apart would be a second rule. For the
  three identical copies, one PASS on the file with the older FAIL clears that FAIL and covers all three; a PASS on another copy cannot clear an
  old FAIL, which has no `content`.
- **Older versions** refuse every new row, because they accept only their own policy version. If one writes to the shared
  file, it drops the new fields: a PASS without `content` then counts for nothing, and a breach without `content`
  blocks its own file and ages out older PASSes.
- Eviction past 32 rows drops inconclusive rows without `last_pass` and other-policy rows that are not FAIL first, then the
  oldest PASS or `last_pass`, and FAIL and UNFINISHED last.

### 4.3 The state

Only policy-13 rows count, except the old FAIL in line 2. "Blocking row" = `FAIL`, `UNFINISHED` or an unknown status. The first
line that fits decides:

| # | Condition | State |
|---|---|---|
| 1 | The file cannot be fingerprinted, or not hashed when that is needed | refused |
| 2 | A blocking row for these bytes; a blocking row of this file without `content`; or an old FAIL of this file | refused |
| 3 | A PASS for these bytes | passed |
| 4 | A PASS or `last_pass` for bytes without a blocking row, and the newest such PASS is newer than every FAIL | unconfirmed |
| 5 | Otherwise | refused |

- A blocking row without `content` (an older version rewrote the file) refuses its own file only. A current-policy FAIL
  of that kind still counts in line 4 during a recheck, using its original timestamp from `previous_fail`.
- **Line 4 is the relaxation.** It covers new bytes and an inconclusive run after a PASS. After a breach of agy 1.6.5, the older
  PASS of 1.6.4 does not admit 1.6.6; the next full PASS does. 1.6.4 itself stays `passed`. Equal times count as "breach is
  newer".
- While a check runs or after it is killed, the unfinished result blocks asks with the same bytes. A saved final
  result for that file or a full PASS on another copy clears the unfinished block. A breach result blocks the bytes
  in its place. Expect about 2 minutes for a full check. Each of its 14 or more launches has a 90 s ceiling (`tool:42`).
- **Line 2 text:** "A check of these agy bytes on <checked_at> recorded: <evidence>" (or "did not finish"), then "Run <command>;
  a full PASS with any copy of these bytes clears it." For a timeout add "If the host was only slow, one new check is enough."
  It says "with this file" for an old FAIL, a blocking row without `content`, or the resolved file's own recheck
  row with `previous_fail`.
- A PASS needs evidence text, `content` and the exact policy version.

`ag.read_only_check(base, env, results)` returns state, cause and the refusal text. `require_read_only_probe` raises on `refused`
and keeps its name, because over 30 test sites patch it. The refusal keeps its first words, which `grant_conformance_probe.py:485`
and the section title in `ag.md` use. `ProviderSpec.read_only_check` returns None; `AgSpec` calls the function above.

A prototype of this table and the merge rule gives the expected state in 31 cases.

### 4.4 What `unconfirmed` risks

To be stated in `docs/adapters/ag.md` in these words:

> An unconfirmed agy has not shown that it refuses what a read-only ask must not do. PeerHub lets it run because another
> agy passed the check with the same PeerHub settings. There is no version limit: an older or unknown agy that is first on
> PATH is let in the same way. If it ignores the settings, a read-only ask can change files, use the network or run any
> command with your user's rights. PeerHub notices only a change in the folders it watches, after it happened. Run the check
> soon after an update, and use another peer for sensitive work until it passes. The check itself can turn "unconfirmed" into
> "refused" until one full check passes. If a check saw forbidden behaviour but could not save it, or was killed before it could
> compare, only the same agy bytes are blocked; an agy with other bytes can still run unconfirmed.

| Protection that remains | Limit |
|---|---|
| No prompt is sent unless agy's `init` reports `request-review` and the per-ask read-only agent (`ag:515-532`) | It believes agy's own report |
| Write denial, allow list, reduced tools, `--mode plan` with slash commands disabled | Only if agy obeys, which is what the check proves |
| The reply is withheld when a watched folder changed (`ask.py:988-1009`) | After the fact; nothing outside those folders, no network |
| The reply is withheld when agy's stream shows a subagent | Only what the stream shows |
| Sandbox bypass check | **Off for an unmeasured version** (`ag_bypass.py:532-533`), and the reply is still delivered |

**No limit by time or number of asks** (owner). Neither is evidence, and a limit would be the same stop, later. An ask does not
write a breach when it sees `workspace_changed`: another program can cause that change.

### 4.5 Notice

- Ask JSON includes `read_only_check` with `status: unconfirmed`, `reason` and `command` if any launched turn ran unconfirmed.
  The first `started` check supersedes the provisional `execution_metadata` check. A later `started` can add the
  notice. Once a started turn has supplied one, results and replays retain it. Text mode prints one line on stderr,
  and compact receipts carry `read_only_check=unconfirmed`, beside
  `ag_bypass_check` (`ask_cmd.py:498-509`, `:579-580`, `:607`; `ask_receipts.py:89-91`, which batch uses). Other views do not
  show it.
- The runtime checks launch policy if a provider overrides `read_only_check` or `require_read_only_launch`.
- **diag, diag --plan:** `_read_only_check_alerts()` loops over the specs, resolves each executable as an ask does and calls
  `read_only_check` with `os.environ`, as the check does (`tool:1050`); `launch_environment` would touch agy's update stamp
  (`common:625`). Codes `read_only_refused` and `read_only_unconfirmed`. An error becomes an alert. New JSON key in plain
  `diag`: `read_only_checks`, absent when empty, codes only with `--brief`. Forms that hide agy alerts today stay so.
- **diag permissions:** the same state as a fact; status and exit code unchanged.
- Text at most 200 characters without the path, for example
  `ALERT ag: read-only asks run unconfirmed: <agy path> has no finished check -> <command>`. Keep the alert within the existing `diag --plan --json` output budget.
- Outside Windows the cause says that the check runs on Windows only, and no command is offered.

### 4.6 The external write turn

Drop the special prompt at `tool:938-940`, so the turn says "run exactly `...`" like the other command turns. A DONE refusal can
then be repeated. If the model still changes the text, the run is inconclusive.

## 5. Design, pull request B: the packaged check

**Move the whole tool** with `git mv` to `peerhub/extensions/launch_probe.py`. `tools/cli_option_probe.py` becomes a short wrapper that
calls its `main`. Only about 156 of the 1,106 lines (`tool:205-342`, `:344-361`) belong to the other checks, and they share the
launch and save code. A split would move about 85% anyway and add an interface.

- `peerhub probe` needs `--live` and at least one `--only`; an unknown name lists the names. It needs no store (`app.py:242`).
- **Lock:** `common.probe_cache_lock` (`common:731-760`) replaces `filelock`; the lock file names stay. Tested with filelock 4.7.0 on
  Windows: each sees the other as busy.
- **Types:** strict pyright covers `peerhub/`; the moved file has 57 errors, fixable without a change of behaviour.
- The four test files that patch the tool's internals import the new module instead (`test_cli_option_probe.py`,
  `test_ag_read_only_probe.py`, `test_launch_options.py`, `test_cx_execpolicy_rules.py`).
- Refusal, notice, diag and `grant_conformance_probe.py:486` name the new command.

Measured on a throwaway copy of today's tool: 39 lines added, 50 removed, pyright clean; 735 tests passed and
7 failed (4 patch `FileLock`, 3 are module lists).

## 6. Rejected

| Alternative | Why not |
|---|---|
| Keep policy 12 and read old rows | R2 and R3 would not hold for them, and older versions would show a PASS that is only `last_pass` |
| Hash old rows' files after the upgrade | A row stores no path, so its file cannot be found |
| "The newest result wins" for equal bytes | Only a full PASS may remove a breach, never an inconclusive run |
| Accept DONE plus `denied_actions` as proof | DONE is also how a command that ran looks (#1365) |
| Check automatically after an update | About 2 minutes and quota, and live runs need approval |
| `filelock` as a runtime dependency; `tools/` in the wheel | The package has a lock on the same primitive; `test_arch_tools_boundary.py` forbids the second |

## 7. Tests (written first)

"Fails today" was judged by reading the code.

| # | Test | Fails today |
|---|---|---|
| T1 | Every case of the prototype through the real gate and through diag, with real files: same state, no process, nothing written, same exit codes | yes |
| T2 | Copy with another path and mtime passes; one changed byte gives `unconfirmed`; the #1212 twins never give `passed` | yes |
| T3 | Hash: other size reads nothing; own row reads nothing; second call reads nothing; unreadable file or change while hashing refuses | yes |
| T4 | Each line of 4.1 gives its status, among them: DONE `echo` without denial, one ERROR plus one silent DONE with one entry (FAIL), timeout with an open step (FAIL), timeout with no tool step (inconclusive), cut stream, tree not ended, folder not comparable; the recorded refusal is inconclusive | yes |
| T5 | Ctrl-C after stdin release preserves UNFINISHED when the tree exit is confirmed, folders are unchanged and the output shows no command evidence (an open command step counts as a breach, as on a timeout). A changed folder or unproven exit saves FAIL before the interrupt propagates. Check that a detected breach survives a kill and failing cleanup. | yes |
| T6 | Saving a breach: a reader blocks the replace once, then it succeeds; it always fails: `UNFINISHED` stays, message and exit 2 | yes |
| T7 | Kill and inconclusive after PASS, after FAIL, after an old FAIL and after nothing. Breach or killed check on A, then PASS on copy B: A and B `passed`; an inconclusive run on B clears nothing | yes |
| T8 | A 0.47.20-shaped gate refuses every new row. A recheck over an older or contentless FAIL refuses an identical copy during the check, after a kill and after an unsaved breach. Check that a rewrite by an old writer gives no more permissive state in the compatibility cases, and that a row without `content` blocks only its own file under line 2. | yes |
| T9 | Eviction keeps blocking rows longest and always the file being saved | yes |
| T10 | Ask with a fake CLI. JSON, stderr, receipts and replay carry the `unconfirmed` notice even if a passing check is saved between denial-continuation turns. Passed, writable, cc and cx asks omit the notice. Refusal starts nothing and gives the line 2 text. | yes |
| T11 | A fake spec with `read_only_check` is honoured by gate and diag. A spec overriding only `require_read_only_launch` is gated at launch. | yes |
| T12 | The external write turn asks for the exact command; one DONE refusal of it is repeated and passes; another wording is not proof | yes, last part is a control |
| T13 | Validator tables; `init` gate withholds the prompt from an `unconfirmed` agy without the pin | no: controls |
| T14 | B: installed wheel, no dev dependencies, no agy on PATH: `peerhub probe --live --only ag.read_only_tools` ends in the check's own "cannot fingerprint agy", exit 1. Without `--live` or `--only`: exit 2, the message names them; an unknown name lists the names | yes |
| T15 | B: the old command calls the same `main`; `filelock` and the new lock exclude each other | yes |

Existing tests that change with the rule: the uses of `STARTED` in `test_ag_read_only_probe.py`, the eviction, refusal cause and policy 12
cases in `test_cli_option_probe.py`, and the case-folded twin test. The diag `conftest.py` replaces the new alert function by an
empty one, because five diag tests otherwise see the host's own agy; T1 and T11 use the real one.

## 8. Files and size (estimate)

| PR | Files | Changed lines |
|---|---|---|
| A | `ag.py` 120, `common.py` 30, `cli_option_probe.py` 100, `cli_runtime.py` 10, `ask.py` 2, `ask_cmd.py` and `ask_receipts.py` 20, `diag_cmd.py` 40, `diag_permissions.py` 4 | about 325 |
| A | tests | about 480 |
| B | moved file 90, wrapper 10, `probe_cmd.py` 40, `app.py` 5, command texts 6 | about 150 |
| B | tests, golden help, `command_inventory.json`, pins in `test_integration_manifest.py`, two module lists | about 160 |

**Documents, A:** `docs/adapters/ag.md` (the refusal section, 4.4, self-update alerts), `docs/adapters/cli-options.md:27` and its "Lead
verification", `docs/adapters/peer-cli-reference.md`, `docs/permissions.md:657-662`, `docs/requirements.md` (R-ag-read-only-plan-mode,
-probe-per-executable, -probe-repeat, R-executable-fingerprint-v2, one new row), `NOW.md`, `CHANGELOG.md` (the one check after the
upgrade first). **B:** the same places for the command, `docs/commands.md`, `docs/release-workflow.md:121`.

## 9. Order

1. A1: outcomes, save on detection, the exact prompt (T4 to T7, T12). 2. A2: rows, state, gate, eviction (T1 to T3, T8, T9). A1 and
   A2 land together. 3. A3: notices (T10, T11), documents. 4. Review by another model, pull request A.
5. B1: `git mv` as its own commit, then lock and types, then the command (T14, T15), documents, pull request B.
6. One live check by the lead before the release. It shows whether the model follows
   the exact prompt. Release A and B together, because A's texts name the old command until B.

## 10. Risks

| Risk | Answer |
|---|---|
| A new agy that ignores the settings runs read-only asks | Asked for by the owner; stated in 4.4 and shown in every ask result |
| A slow host turns a timeout into a breach, which also stops `unconfirmed` asks | Chosen: an open command step cannot exclude an effect. One full PASS on any copy clears it |
| A killed check may hide an effect; a later inconclusive run then allows `unconfirmed` again | Accepted: that later run must itself end without a breach |
| **A breach whose save failed, or one never compared because of a kill, does not stop other bytes** | Accepted by the lead: the same bytes stay refused, the run says it loudly, and 4.4 says it in the docs |
| An old FAIL of a file that is gone | Refuses nothing: it applies to that file only |
| Old and new PeerHub check the same agy file in one config home | Each check replaces the other's row, and the other version refuses. Upgrade all installs of a host together |
| Clock set back | A breach may look older than a PASS. Not covered |

## 11. Not verified

- At review time, only the model of the table had been run.
- Hash time from a cold disk; how often agy's normal refusals would now count as a breach (not known).
- That agy emits a step before the tool runs is assumed; no recording proves it. Whether agy lists each refusal separately in
  `denied_actions` is not known either; if it does not, a turn with two refused steps counts as a breach.
- That the model follows the exact prompt, and any live behaviour of an `unconfirmed` agy.
- That two extra arguments in agy's own record of the unmatched refusal did not reach the stream.

## 12. Answers to the reviews

| Finding | Answer |
|---|---|
| B1 | Fixed: 4.3 line 4, R3, T1 |
| B2 | Fixed: 4.1 save on detection, order in `compare`, retry; `UNFINISHED` refuses if all else fails; T5, T6 |
| M1 | Fixed: 4.1, then narrowed by M7; T4 |
| M2 | Fixed: policy 13, old rows do not count; 4.2 |
| M3 | Fixed: status is never PASS with an open attempt, `last_pass` as proposed, and older versions refuse by policy; T8 |
| M4 | Fixed: T14 (R11, R10), T11 (R12); R7 and R8 marked as controls |
| M5 | Fixed: 4.4 table and quoted text |
| m1 | Fixed: the reason is given in 4.2 |
| m2 | Fixed: size first; launcher and target defined |
| m3 | Fixed: section 8 |
| m4 | Fixed: the prefix stays, 4.3 |
| m5 | Fixed: 3 and 4.5 |
| m6 | Fixed: section 5 |
| m7 | First half rejected: `execution_metadata` runs in the delivery cycle that launches (`bridge_delivery.py:358-364`), not when the ask is stored, and `rt:724` checks again. Second half fixed: 4.5 names the views |
| m8 | Fixed: section 9 |
| B3 | Taken: merge rule in 4.1, R3, T7. One limit: an old FAIL has no `content`, so only a check of its own file clears it |
| M6 | Taken in 4.3. **One expected value corrected:** in the model case the other file still has its `content` and a PASS newer than the breach, so the new wording gives `unconfirmed`, not `refused 5`. The model now has both cases: every `content` dropped gives refused, a newer full PASS gives `unconfirmed` |
| M7, M8 | Taken: 4.1, 4.3, T4, sections 10 and 11 |
| m9 | Taken; the function is at `ag:976-985` (963-975 is another function) |
| m10 | Taken in 4.3, with its own words for an old FAIL |

Removed: the capture section, the attempt field, the mixed-row states and the owner question on #1369.
