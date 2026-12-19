# Host-brokered checks for writable cx asks (#1213)

Status: **Draft**, design only, 2026-12-19, at main `6a3038c1`. Nothing here is implemented. Owner decisions are listed
in [Decisions needed](#decisions-needed).

## Problem and evidence

A writable cx ask runs every command inside the Codex Windows sandbox (`-s workspace-write`,
`peerhub/extensions/adapters/cx.py` `CxSpec.argv`). On 2026-12-19 three Cognia lanes (nx-root, ny-trace, ny-fts)
stopped at the setup gate: fixture setup failed with `Publication path unavailable` because the project's tests
check that their storage directory is private. The root cause, verified in the issue:

- Sandboxed commands run as a separate local account (`CodexSandboxOffline` / `CodexSandboxOnline`). The project's
  check trusts only the current token user, SYSTEM, Administrators and TrustedInstaller, so a host-owned folder is
  not private to that account.
- The sandbox adds Modify ACEs for its capability SIDs on every writable root (8+ SIDs on a lane worktree), so no
  folder the sandbox can write can ever be private.

The check is working as designed. No path inside the sandbox fixes it, and loosening the product check weakens the
product. Today the lead runs red/green on the host and resumes the peer by hand. The issue proposes
`peerhub ask cx --writable --host-check "<allowlisted command>"`: after the peer's turn, PeerHub runs the command on
the host and records the result, optionally feeding a failure back to the same session (`--host-check-retries N`).

**The safety fact this design starts from:** a host check runs *peer-written code* (tests, conftest, the code under
test) as the host user, outside the sandbox. An argv allowlist bounds which program starts and with which arguments;
it does not bound what that program does. The phase E broker contract says the same
([E18](roadmap-2026-12/06-phase-e.md#e18--grant-enforcement-and-declarative-catalog-755-784-787789): "test,
type-check and repository-script classes are trusted code execution, even when their names sound read-only").
The trust level matches what cc and ag writable asks already have (pytest and `python <script>.py` as the host user,
owner exception 2026-12-08 and 2026-12-16, [permissions](../permissions.md#cc-claude-code)), but cx is the peer the
owner picks *because* it has an OS sandbox. So the feature must be opt-in per repository, off by default, and
honest about what it does not contain.

## Threat model

Attacker: content the peer read (a prompt-injected issue, file or test output) steers a writable cx turn. The peer
can write anything under its writable roots (workspace, `--add-dir`, per-ask scratch) and can choose its reply text.
It cannot run commands outside the sandbox today, because `--ignore-rules` stays on (#978).

| Threat | What an attacker wants | Control in the recommended design | Residual |
|---|---|---|---|
| T1 Injected command | Make the host run a command of its choice | The peer never names a command. `--host-check` takes an **entry ID** from the caller's command line, resolved before spawn against an owner allowlist the peer cannot write (below). Nothing in the reply, the workspace or a workspace config layer can add or change an entry. | None for the command itself. |
| T2 Code under test | Run arbitrary code as the host user via tests it wrote | Not preventable by argv. Mitigated: default off; per-repo opt-in; the check runs only when the peer's `workspace_changes` stay inside `--expect-paths` and touch no execution-config file (T3); evidence names the exact tree digest that ran. | **Accepted risk, owner decision D1.** Same as cc/ag writable pytest. |
| T3 Execution hijack | Make an *allowed* argv run other code: `conftest.py` outside the expected paths, `pytest.ini`, `pyproject.toml`/`setup.cfg`/`tox.ini` (`addopts`, plugins), `sitecustomize.py`, `usercustomize.py`, `*.pth`, a namesake `pytest.py`/`pytest/`, a `python.exe` shim on `PATH` | Refuse (`host_check: skipped, reason=execution_config_changed`) when the peer changed any such path. Interpreter: absolute path from the entry, fingerprinted with the file-ID key (#1212), outside every writable root together with its `site-packages`. `PATH` is rebuilt without entries under a writable root. `python -m` namesake check reused from the cc gate (`python_grant`). | A change inside an expected test file still runs (T2). |
| T4 Path/argv smuggling | Slip options or paths into argv (`-p plugin`, `@argfile`, `--rootdir`, `..\`, `C:`, device names, ADS, links) | Entries are argv arrays, `shell=False`, no `.cmd`/`.bat` targets (cmd re-parses them). Optional slots take caller-supplied values only, each typed (`node`: workspace-relative test path or node ID under the closed grammar of `grant_classifier`, checked on disk with `lstat` per component like the cc gate: no link, junction, `..`, drive, `:` other than `::`, device name, leading `-` or `@`). | Link swapped between check and open (TOCTOU), as for the cc gate; the peer's tree has exited by then (below), so only another process could do it. |
| T5 Environment leakage | Read tokens from the host environment | The child environment is built from an allowlist, not inherited: `SYSTEMROOT`, `WINDIR`, `COMSPEC`, `PATHEXT`, `OS`, `NUMBER_OF_PROCESSORS`, `PROCESSOR_*`, `USERPROFILE`, `LOCALAPPDATA`, `APPDATA`, rebuilt `PATH`, plus names the entry lists. `TEMP`/`TMP`/`TMPDIR` point to a fresh per-check folder the host user creates (owner-only ACL, which is exactly the private storage these tests need). `PYTHONDONTWRITEBYTECODE=1`, `PYTHONPYCACHEPREFIX` in that folder, `PYTEST_ADDOPTS=-p no:cacheprovider`. No `GH_*`, `GITHUB_*`, `*_TOKEN`, `*_KEY`, provider or `PEERHUB_*` variables. | Files the host user can read (`gh` config, `~/.codex/auth.json`, SSH keys, browser stores) stay readable by test code. |
| T6 Long-running and background processes | Leave a daemon running as the host user after the ask | `BoundedProcess(...).start(suspended=True, contain_tree=True)`: kill-on-close Job Object, breakaway disallowed (the #1216 lesson: never `subprocess.run`). Per-check timeout and silence timeout, both capped by the ask deadline; stdin closed; `CREATE_NO_WINDOW`; stdout/stderr head-tail capped (64 KiB each stored). A result counts only when `tree_exited` is confirmed, otherwise `uncertain`. Windows only; other platforms refuse before launch (POSIX cannot prove a tree exited, see permissions). | None on Windows within the job. |
| T7 Network | Exfiltrate or fetch as the host user | Not enforceable for the host user without admin (no per-process firewall, Job Objects have no network limit). The design states this in the evidence (`network: not_restricted`). Option C below is the only variant that blocks it. | **Accepted risk in A, owner decision D1.** |
| T8 Writes outside the workspace | Persist as the host user (Startup folder, profile, other repos, `.git/hooks`) | Detection only: the workspace and Git metadata are snapshotted again after the check, and the check's own changes are reported separately from the peer's (`host_check.workspace_changes`). Writes elsewhere are not observed. | Not contained (as for cc/ag writable). |
| T9 Retry loop abuse | Burn quota or loop on crafted output | Retries are bounded (default 0, max 3), share the ask deadline, pass the quota gate before each resume, and feed back only a sanitized tail (4 KiB, control characters stripped, fenced as data). | Quota spent on up to N extra turns. |
| T10 Allowlist tampering | Add an entry from inside the sandbox | The allowlist lives only in the user config layer (`~/.peerhub/config/host-checks.toml`), never in a workspace or the store. Before each ask PeerHub refuses the file when it is under any writable root, `--add-dir` or scratch, is a link or reparse point, or its DACL grants write to anyone but the host user, SYSTEM and Administrators (Codex sandbox SIDs and `Users` included). The ask records the file's digest. | An attacker who already runs as the host user can edit it; out of scope. |

## Options

### A. Owner allowlist of exact argv entries, run as the host user in a contained job (recommended)

The owner declares, per repository, a small set of entries in the user config layer:

```toml
[[repo]]
root = 'D:\Cognia\workspace'            # canonical path; matched by samefile against -w and its main checkout
[[repo.check]]
id = 'pytest-node'
argv = ['D:\Cognia\_sys\venv\Scripts\python.exe', '-B', '-m', 'pytest', '-q', '{node}...']
slots = { node = 'workspace_test_path' } # typed; values come only from the caller's --host-check-arg
env = ['COGNIA_TEST_PROFILE']           # extra names copied from the caller's environment
timeout_seconds = 600
approved = '2026-12-20 owner'           # free text, recorded with the digest
```

`peerhub ask cx --writable --host-check pytest-node --host-check-arg node=tests/test_pub.py::test_private_dir`.
The command line never carries argv text, so T1 is closed by construction, and `peerhub host-check list|show|verify`
prints the effective entries and runs every static check without spawning.

Run order inside one ask: peer turn → job empty confirmed (`tree_exited`) → writable `workspace_changes` captured →
gates (T3 changed-path rules, `--expect-paths` scope, interpreter identity, allowlist file checks) → host check in its
own contained job → second snapshot attributing the check's own writes → per-check scratch removed after its job is
empty → optional retry: resume the same cx session with the sanitized result, then repeat. A gate failure skips the
check with a named reason; it never fails the peer's reply.

Pros: covers the Cognia case now with existing parts (BoundedProcess containment, `python_grant`, `grant_classifier`,
`workspace_changes`, the ag denial-continuation pattern for the resume). Flexible for non-pytest repos. Cons: owner
writes and maintains entries; network and host-user file access are not contained (T5, T7, T8).

### B. Fixed built-in verb set, no configuration

PeerHub ships one verb, `pytest`, rendered with the closed read-only option set from
[permissions](../permissions.md#capability-policy-one-for-every-peer) and the interpreter recorded for the workspace
venv. The owner only enables it per repository (`host_check = true`).

Pros: nothing to author, grammar already tested. Cons: same residual risk as A (the code under test still runs as the
host user), and the interpreter choice is implicit: the venv is often inside or next to the writable root, which T3
must then refuse. Other repos (npm, cargo) need a new release each. B is a good *template* for A's first entry rather
than a separate mechanism.

### C. Dedicated low-privilege check account with outbound network blocked

The owner creates once, as administrator, a local account (for example `PeerHubCheck`) with an outbound firewall
block, no rights on the owner's profile, read and execute on the workspace and interpreter (`peerhub sandbox
grant-read` exists for this), and write only on its own per-check scratch. PeerHub runs the entry as that account in
the same contained job. The account's own folders are private *to it*, so the project's ACL check passes while the
host user's credentials and network stay out of reach.

Pros: the only option that contains T5, T7 and most of T8. Cons: needs admin setup and a stored credential
(`CreateProcessWithLogonW` needs a password; S4U needs `SeTcbPrivilege`), a new attack surface of its own; tests that
look up the *owner's* `%LOCALAPPDATA%` path would need that variable pointed at the account's profile; unmeasured.
A restricted token or AppContainer for the host user does **not** work: both add capability or restricting SIDs that
must be granted on the folder, which makes it non-private again (the same wall as the Codex sandbox).

Recommendation: ship **A** with B's pytest grammar as the only slot type in v1, Windows only, default off. Keep C as
a follow-up if the owner wants the host user's credentials and network out of reach for cx.

## Decisions needed

- **D1** Do you accept that, for opted-in repositories only, a host check runs peer-written test code as you, with
  your network and file access (the same trust as the 2026-12-08 cc/ag pytest exception)? (recommended: yes)
- **D2** Allowlist model A (owner entries with typed slots) rather than B (fixed pytest verb only) or C (dedicated
  account)? (recommended: A)
- **D3** Is the allowlist kept only in the user config layer, never in a workspace or the store, and refused when the
  file is writable by anyone but you, SYSTEM or Administrators? (recommended: yes)
- **D4** Is your approval the act of editing that file, recorded by digest in every ask, rather than a separate
  signing step (`peerhub host-check approve` writing a hash pin)? (recommended: yes; a signing step can be added later)
- **D5** Is the feature off by default, Windows only and single-ask only (chains and batch refuse it, like
  `PEERHUB_CX_KEEP_RULES`)? (recommended: yes)
- **D6** Should the check be skipped when the peer changed an execution-config file (T3) or a path outside
  `--expect-paths`, and should `--expect-paths` be required with `--host-check`? (recommended: yes, yes)
- **D7** Should an interpreter inside any writable root (for example a workspace `.venv`) be refused? (recommended:
  yes; point the entry at a venv outside the lane worktree)
- **D8** Are automatic retries allowed, bounded at 3, sharing the ask deadline and quota gate? (recommended: yes,
  default 0)

## Interactions

- **workspace_changed / workspace_changes.** A host check exists only on writable asks, whose
  `workspace_changes` is a receipt and never withholds the reply. The peer's receipt is taken *before* the check; the
  check's own writes go to `host_check.attempts[i].workspace_changes`, so a test that writes into the checkout is
  visible and attributed to the host run. `scope_breach` from `--expect-paths` gates the check (D6). Read-only asks
  refuse `--host-check` before launch, so the read-only `workspace_changed` rule is untouched.
- **Job containment (#1216).** Every host-check process starts suspended in a kill-on-close job with breakaway
  disallowed; nothing uses `subprocess.run`. The check starts only after the peer's job is confirmed empty, so a
  sandboxed process cannot edit files while the host runs them. If the peer's tree did not exit, the check is skipped
  (`peer_tree_not_exited`).
- **Quota.** The check itself costs no provider quota. Each retry is a resumed cx turn: it passes the same cached
  quota gate as a new ask before it starts, and the ask's usage sums the turns (cx resume counters are cumulative;
  the Bridge baseline applies). A gate stop ends the ask with the last check result and `retry_skipped: quota`.
  Lane AM's quota parser work is not touched.
- **Evidence.** `host_check` in ask JSON, the ASK-RESULT line and receipts: entry ID, allowlist digest, interpreter
  fingerprint, redacted argv, tree digest of the peer's changes, per attempt `rc`, `timed_out`, `tree_exited`,
  duration, sanitized stdout/stderr tails and truncation flags, `network: not_restricted`, and `status`
  (`pass`, `fail`, `skipped` with reason, `uncertain`, `refused`). A delivered reply keeps exit 0; a failed or
  uncertain check sets `inspect`. `peerhub explain host_check` documents each reason.

## Test and live-check plan

Unit and integration (fakes, no provider): allowlist parsing and refusal of duplicate IDs, unknown keys, schema
versions, a file under a writable root, a link, a group-writable DACL; slot grammar negative corpus (reuse the #780 and
`grant_classifier` corpora plus `..`, drive, ADS, device names, `@`, leading `-`, links and junctions per component);
T3 changed-path gates including case variants and namesakes; environment allowlist (a canary `GH_TOKEN` and
`OPENAI_API_KEY` absent in the child); `PATH` rebuild drops entries under writable roots; a fake check that starts a
detached grandchild is dead after the ask (Windows job test, as `test_agy_updater_containment.py`); timeout and
output caps; check skipped while the peer tree has not exited; retry bound, deadline sharing and quota gate stop;
evidence redaction; read-only ask, chain, batch and non-Windows refusals.

Live (NW checklist, one host, owner present): one Cognia lane with a known red test: (1) without an entry the ask
refuses before spawn; (2) with the entry, red result recorded, one retry, green; (3) a planted `conftest.py` outside
`--expect-paths` is skipped with `execution_config_changed`; (4) after the ask no process of the check remains
(job query) and the per-check scratch is gone.

## Out of scope

Weakening the Codex sandbox (`danger-full-access`), loosening the product's ACL check, letting the peer request a
check from its reply, and network-blocked host runs without option C.
