# Host-brokered checks for writable cx asks (#1213)

Status: **Draft**, design only, 2026-12-19, at main `6a3038c1`; Low-integrity spike done (see
[Spike result](#spike-result-2026-12-19)). Nothing here is implemented. Owner decisions are listed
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
`peerhub ask cx --writable --host-check ...`: after the peer's turn, PeerHub runs an allowlisted command on the host
and records the result, optionally feeding a failure back to the same session (`--host-check-retries N`).

**The safety fact this design starts from:** a host check runs *peer-written code* (tests, conftest, the code under
test) outside the sandbox. An argv allowlist bounds which program starts and with which arguments; it does not bound
what that program does. The phase E broker contract says the same
([E18](roadmap-2026-12/06-phase-e.md#e18--grant-enforcement-and-declarative-catalog-755-784-787789): "test,
type-check and repository-script classes are trusted code execution, even when their names sound read-only").
At the host user's normal (medium) integrity, the trust level matches what cc and ag writable asks already have
(pytest and `python <script>.py` as the host user, owner exceptions 2026-12-08 and 2026-12-16,
[permissions](../permissions.md#cc-claude-code)). But cx is the peer the owner picks *because* it has an OS sandbox,
so the feature must be opt-in per repository, off by default, and honest about what it does not contain. This design
therefore runs the check at **Low integrity** when a spike shows the tests still pass (below).

## Threat model

Attacker: content the peer read (a prompt-injected issue, file or test output) steers a writable cx turn. The peer
can write anything under its writable roots (workspace, `--add-dir`, per-ask scratch), including files that an
earlier ask left behind, and chooses its reply text. It cannot run commands outside the sandbox today, because
`--ignore-rules` stays on (#978).

| Threat | Control in the recommended design | Residual |
|---|---|---|
| T1 Injected command | The peer never names a command. `--host-check ID` names an owner entry, resolved before spawn; slot values come only from the caller's `--host-check-arg`, never from the reply, and a retry reuses the original values. Nothing in the workspace, a workspace config layer or the store adds or changes an entry. | A lead *agent* that copies slot values from a peer reply is a channel; the slot grammar (T4) is then the bound. Briefs for leads say so. |
| T2 Code under test | Not preventable by argv. Default off; per-repo opt-in; tree gates (T3); Low integrity (below); evidence names the exact tree digest that ran. | **Accepted risk, decision D1.** |
| T3 Execution hijack: make an allowed argv run other code (`conftest.py`, `pytest.ini`, `pyproject.toml`, `setup.cfg`, `tox.ini`, `sitecustomize.py`, `usercustomize.py`, `*.pth`, a namesake `pytest.py`/`pytest/`, a `python.exe` on `PATH`) | Gate on the **whole tree against a trusted base**, not only this ask's changes: the base is the commit ID `HEAD` names when PeerHub launches the ask, recorded before the peer starts, and the comparison runs with the hardened Git display environment plus `GIT_NO_REPLACE_OBJECTS=1`, so a ref or replace object the peer writes during the ask cannot move it. Refuse (`skipped`, reason named) when a tracked file outside `--expect-paths` differs from the base, or an execution-config file is untracked or ignored anywhere in the workspace, or any such file differs from the base. The entry pins `--confcutdir` to the workspace root so no conftest above it loads. `--add-dir` roots are never on the check's `PATH` or `sys.path`. Interpreter rules in T9. | A change inside an expected test file still runs (T2). |
| T4 Path/argv smuggling (`-p plugin`, `@argfile`, `--rootdir`, `..\`, `C:`, ADS, device names, links) | Entries are argv arrays, `shell=False`. The program is an absolute path to a PE `.exe`; `.cmd`, `.bat`, `.com`, `.ps1` and file-association targets are refused (cmd re-parses them). A slot takes typed values: `workspace_test_path` is a workspace-relative test path or node ID under the closed `grant_classifier` grammar, checked per component with `lstat` like the cc gate (no link, junction, `..`, drive, `:` other than `::`, device name, leading `-` or `@`). | Link swap between check and open (TOCTOU) by a process outside this ask (see T6 lock). |
| T5 Environment leakage | The child environment is built from an allowlist, not inherited: `SYSTEMROOT`, `WINDIR`, `COMSPEC`, `PATHEXT`, `OS`, `NUMBER_OF_PROCESSORS`, `PROCESSOR_*`, `USERPROFILE`, `LOCALAPPDATA`, `APPDATA`, a rebuilt `PATH` without entries under any writable root, plus names the entry lists. `TEMP`/`TMP`/`TMPDIR` point to a fresh per-check folder the host user creates **outside every writable root and outside `PEERHUB_TEST_SCRATCH_PARENT`**, so no sandbox ACE is inherited and it is private to the host user. `PYTHONSAFEPATH=1`, `PYTHONDONTWRITEBYTECODE=1`, `PYTHONPYCACHEPREFIX` in that folder, `PYTEST_ADDOPTS=-p no:cacheprovider`. No `GH_*`, `GITHUB_*`, `*_TOKEN`, `*_KEY`, provider or `PEERHUB_*` variables. | Files the host user can read (`gh` config, `~/.codex/auth.json`, SSH keys) stay readable by test code, at either integrity. |
| T6 Concurrent writers | The check starts only after the peer's job is confirmed empty (`tree_exited`). That is not enough: the sandbox ACEs stay on the worktree, so another live cx ask could edit it during the check. PeerHub takes a host-wide lock and refuses the check (`skipped: cx_ask_live`) while any other writable cx ask in a PeerHub store on this host is live, and holds new writable cx launches until the check ends. | Codex runs started outside PeerHub are not seen. |
| T7 Long-running and background processes | `BoundedProcess(...).start(suspended=True, contain_tree=True)`: kill-on-close Job Object, breakaway disallowed (the #1216 lesson: never `subprocess.run`). Per-check timeout and silence timeout capped by the ask deadline; stdin closed; `CREATE_NO_WINDOW`; stdout/stderr head-tail capped (64 KiB each stored). A result counts only with a confirmed `tree_exited`, else `uncertain`. Windows only; other platforms refuse before launch. | At medium integrity the code can start processes outside the job through Task Scheduler, WMI `Win32_Process.Create`, COM or ShellExecute via Explorer, or a Run key. Low integrity blocks most of these; PeerHub also lists scheduled tasks and HKCU Run keys before and after and reports a difference. |
| T8 Network | Not enforceable for the host user without admin (no per-process firewall; Job Objects have no network limit; Low integrity does not block sockets). Evidence says `network: not_restricted`. Option C is the only variant that blocks it. | **Accepted risk, decision D1.** |
| T9 Persistence and tampering: rewrite the allowlist, the PeerHub store and receipts, the interpreter's `site-packages`, Startup, `.git/hooks` | Low integrity denies writes to every medium-labelled file and key, which covers all of these. In addition, at medium or low: the allowlist file lives only in the user config layer (`~/.peerhub/config/host-checks.toml`), opened once and checked and parsed from that one handle; it is refused when it or a parent folder is a link or reparse point, lies under any writable root, `--add-dir` or scratch, or has a DACL granting write to anyone but the host user, SYSTEM and Administrators. Its digest must equal the digest `peerhub host-check approve` recorded, else `refused: allowlist_changed`. The interpreter is an absolute path outside every writable root; its fingerprint is the file-ID key (#1212) plus digests of `*.pth`, `sitecustomize.py` and `usercustomize.py` in its `site-packages`, compared with the approved value. | At medium integrity check code can forge both the file and the approval record, so these are tripwires, not a boundary. |
| T10 Repo-root aliasing | An entry names a canonical `root`. `-w` matches only when it is that folder (`samefile`) or a worktree registered in host state: `<root>/.git/worktrees/<name>/gitdir` points back to `-w/.git`. The worktree's own `.git` file is peer-writable and is never trusted alone. | None known. |
| T11 Retry loop | Retries are bounded (default 0, max 3), share the ask deadline, pass the quota gate before each resume, and feed back only a sanitized tail (4 KiB, control characters stripped, fenced as data). Every retry recomputes all gates against the *original* trusted base, so writes by attempt i count as changes when gating attempt i+1. | Quota for up to N extra turns. |

### Low integrity

The check runs from a duplicate of the host user's token lowered to Low mandatory integrity (no admin needed). The
label lives in the SACL, so it adds no DACL entry and the per-check scratch stays private to the host user; the
token user is still the host user, so the product's ACL check should still pass. A Low process cannot write
medium-labelled files, folders or registry keys (profile, Startup, HKCU Run, `.git`, the venv, the allowlist, the
store, the workspace) and is refused most COM and WMI launches. It does not stop reads or network. It needs the
per-check scratch labelled Low, and `LOCALAPPDATA` for the check pointed into that scratch when the tests write
there. Measured by the [spike](#spike-result-2026-12-19): pytest passes at Low with `TEMP`/`TMP` (and, when tests
write there, `LOCALAPPDATA`/`APPDATA`) pointed into the Low-labelled scratch. The medium fallback is therefore not
needed (D2 = no stands).

## Options

### A. Owner allowlist of exact argv entries, run in a contained job at Low integrity (recommended)

The owner declares, per repository, a small set of entries in the user config layer:

```toml
[[repo]]
root = 'D:\Cognia\workspace'                 # canonical main checkout; worktrees matched as in T10
[[repo.check]]
id = 'pytest-node'
argv = ['D:\Cognia\_sys\venv\Scripts\python.exe', '-B', '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
        '--confcutdir={workspace}', '{node...}']
slots = { node = 'workspace_test_path' }     # {node...} = one or more values; {node} = exactly one
env = ['COGNIA_TEST_PROFILE']                # extra names copied from the caller's environment
timeout_seconds = 600
```

`{workspace}` is the resolved `-w`. `{name}` expands to exactly one caller value of that slot and `{name...}` to one or
more, each a separate argv element; no other substitution exists and a slot cannot appear inside another token.
The caller runs
`peerhub ask cx --writable --expect-paths "src/pub/**" --expect-paths "tests/test_pub.py" --host-check pytest-node --host-check-arg node=tests/test_pub.py::test_private_dir`.
`peerhub host-check list|show|verify` prints the effective entries and runs every static check without spawning;
`peerhub host-check approve` records the allowlist and interpreter digests.

Run order inside one ask: peer turn → peer job empty → writable `workspace_changes` captured → host lock (T6) →
gates (T3 tree against base, `--expect-paths`, T9 allowlist and interpreter, T10 root) → check in its own contained
Low-integrity job → second snapshot attributing the check's own writes → scheduled-task and Run-key comparison →
per-check scratch removed after its job is empty → lock released → optional retry (resume the same cx session with
the sanitized result, then repeat from the peer job). A gate failure skips the check with a named reason; it never
fails the peer's reply.

Pros: covers the Cognia case with existing parts (BoundedProcess containment, `python_grant`, `grant_classifier`,
`workspace_changes`, and the ag denial continuation in `cli_runtime.py` as the pattern for a same-ask resume that
shares the deadline and starts only after the tree exits). Works for non-pytest repos. Cons: the owner writes and
approves entries; network and reads of host-user files are not contained (T5, T8).

### B. Fixed built-in verb set, no configuration

PeerHub ships one verb, `pytest`, with the closed read-only option set from
[permissions](../permissions.md#capability-policy-one-for-every-peer) and the interpreter recorded for the workspace
venv. The owner only enables it per repository.

Pros: nothing to author. Cons: same residual risk as A; the venv is often inside or next to the writable root, which
T9 must refuse; other toolchains need a release each. B is the right *template* for A's first slot type, not a
separate mechanism.

### C. Dedicated low-privilege check account with outbound network blocked

The owner creates once, as administrator, a local account (for example `PeerHubCheck`) with an outbound firewall
block, no rights on the owner's profile, read and execute on the workspace and interpreter (`peerhub sandbox
grant-read` exists for this) and write only on its own per-check scratch. The account's own folders are private *to
it*, so the product's ACL check passes while the host user's credentials and network stay out of reach.

Pros: the only option that contains T5 and T8. Cons: admin setup and a stored credential (`CreateProcessWithLogonW`
needs a password; S4U needs `SeTcbPrivilege`), itself a new secret; tests that look up the owner's `%LOCALAPPDATA%`
need it pointed at the account's profile; unmeasured.

Not options: a restricted token or AppContainer for the host user adds capability or restricting SIDs that must be
granted on the folder, which makes it non-private again (the Codex sandbox wall); `danger-full-access` gives the peer
the host user's full rights; loosening the product check weakens the product.

Recommendation: ship **A** at Low integrity with B's pytest grammar as the only slot type in v1, Windows only,
default off. Keep C as the follow-up if the owner wants credentials and network out of reach.

## Decisions needed

- **D1** For opted-in repositories only, may a host check run peer-written test code as you, with your network and
  read access to your files? (recommended: yes)
- **D2** If the Low-integrity spike fails, may checks run at normal integrity, with the persistence and process-escape
  residuals of T7 and T9? (recommended: no; then consider C)
- **D3** Is the allowlist model A (owner entries with typed slots), rather than B or C? (recommended: yes)
- **D4** Is the allowlist kept only in `~/.peerhub/config/host-checks.toml`, never in a workspace or the store, and
  refused when it or a parent is writable by anyone but you, SYSTEM or Administrators? (recommended: yes)
- **D5** Is a check refused with `allowlist_changed` unless you ran `peerhub host-check approve` after the last
  edit of the file or interpreter? (recommended: yes)
- **D6** Is the feature off by default, Windows only and single-ask only (chains and batch refuse it, like
  `PEERHUB_CX_KEEP_RULES`)? (recommended: yes)
- **D7** Is `--expect-paths` required with `--host-check`? (recommended: yes)
- **D8** Is a check skipped when the tree differs from `HEAD` outside `--expect-paths` or holds an untracked,
  ignored or changed execution-config file? (recommended: yes)
- **D9** Is an interpreter inside any writable root (for example a workspace `.venv`) refused? (recommended: yes)
- **D10** Does a host-wide lock refuse the check while another writable cx ask is live and hold new ones until it
  ends? (recommended: yes)
- **D11** Are automatic retries allowed, bounded at 3, sharing the ask deadline and quota gate? (recommended: yes,
  default 0)

## Interactions

- **workspace_changed / workspace_changes.** A host check exists only on writable asks, whose `workspace_changes` is
  a receipt and never withholds the reply. The peer's receipt is taken *before* the check; the check's own writes go
  to `host_check.attempts[i].workspace_changes`, so a test that writes into the checkout is visible and attributed to
  the host run (at Low integrity such a write fails instead). `scope_breach` from `--expect-paths` gates the check.
  Read-only asks refuse `--host-check` before launch, so the read-only `workspace_changed` rule is untouched.
- **Job containment (#1216).** Every host-check process starts suspended in a kill-on-close job with breakaway
  disallowed; nothing uses `subprocess.run`. The check starts only after the peer's job is confirmed empty and under
  the T6 lock; otherwise it is skipped (`peer_tree_not_exited`, `cx_ask_live`).
- **Quota.** The check costs no provider quota. Each retry is a resumed cx turn: it passes the same cached quota gate
  as a new ask, and the ask's usage sums the turns (cx resume counters are cumulative; the Bridge baseline applies).
  A gate stop ends the ask with the last check result and `retry_skipped: quota`. Lane AM's quota work is untouched.
- **Evidence.** `host_check` in ask JSON, the ASK-RESULT line and receipts: entry ID, allowlist and interpreter
  digests, trusted base commit, redacted argv, tree digest, integrity level, per attempt `rc`, `timed_out`,
  `tree_exited`, duration, sanitized stdout/stderr tails and truncation flags, task and Run-key differences,
  `network: not_restricted`, and `status` (`pass`, `fail`, `skipped` with reason, `uncertain`, `refused`). A
  delivered reply keeps exit 0; a failed or uncertain check sets `inspect`. `peerhub explain host_check` documents
  each reason.

## Test and live-check plan

### Spike result (2026-12-19)

Lane AU, one host (Windows 11 26300, standard user at medium, no admin, no provider), PkgDev venv Python 3.15.2,
pytest 9.2.0. Launcher: a primary duplicate of the caller's own token (`DuplicateTokenEx`), lowered with
`SetTokenInformation(TokenIntegrityLevel, S-1-16-4096)`, started with `CreateProcessAsUserW` (`CREATE_SUSPENDED |
CREATE_NO_WINDOW`; no privilege needed), assigned to `win_job.Job(process)` (#1216 kill-on-close, no breakaway),
then resumed. Per-run scratch outside every writable root, created by the launcher with a protected DACL
`D:P(A;OICI;FA;;;<user>)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)` and label `S:(ML;OICI;NW;;;LW)` via `SetFileSecurityW`
(no `icacls`); children inherit both. The protected DACL matters: this host's `TEMP` tree already carries the Codex
sandbox capability SIDs, which an inherited DACL would copy in. Child environment rebuilt from an allowlist,
`PYTHONSAFEPATH=1`. Spike code and raw output stay in the lane scratch (not committed).

| Run (Low unless noted) | peerhub `tests/communication/core` | peerhub `tests/tools` | sample (Cognia-style private dir) |
| --- | --- | --- | --- |
| Medium baseline, `TEMP` and `LOCALAPPDATA` in scratch | 84 passed | 141 passed | 5 passed |
| V1: no mitigation | **pytest cannot start**: `No usable temporary directory found` | not run | same |
| V2: `TEMP`/`TMP` in Low scratch | 84 passed, 1 `PytestCacheWarning` | not run | 4 passed, 1 failed (`LOCALAPPDATA` write denied) |
| V2b: + `LOCALAPPDATA`/`APPDATA` in Low scratch | not run | not run | 5 passed, 1 `PytestCacheWarning` |
| V3: V2b + `PYTHONDONTWRITEBYTECODE=1` + `-p no:cacheprovider` | 84 passed, clean | 141 passed, clean | 5 passed, clean |

The sample creates a folder, sets a protected DACL for the token user and SYSTEM, and fails with `Publication path
unavailable` if any other SID has access, like the #1213 Cognia fixture; it passes at Low both under `tmp_path` and
under the redirected `LOCALAPPDATA`. Every run exited with the job empty (no member left after the root exited). Low
runs were not slower than the medium baseline. Cognia itself is not on this host; the live check stays on the NW
checklist.

Access probe from the same launcher (writes outside the scratch are access checks only: a handle opened with write
access, nothing written):

| Probe | Low | Medium |
| --- | --- | --- |
| Create a file in the Low scratch `TEMP` | allowed | allowed |
| Create a file in the checkout (throwaway worktree) | denied | allowed |
| Default `TEMP`, `%LOCALAPPDATA%`, Startup folder, `~/.peerhub`, the worktree's git dir: add file | denied | allowed |
| venv `site-packages`: add file; open `_pytest/__init__.py` for write | denied | allowed |
| `HKCU\...\CurrentVersion\Run`: open with `KEY_SET_VALUE` | denied | allowed |
| `Win32_Process.Create` through CIM (`cmd /c exit 0`, outside the job) | denied (access to CIM resource refused) | **created** (`ReturnValue=0`) |
| Read venv files; `git rev-parse HEAD`; `git status --porcelain` | allowed (exit 0) | allowed |
| TCP connect `github.com:443` | connected | connected |

What breaks at Low and what fixes it:

- **`TEMP`/`TMP` (required).** Without a Low-writable `TEMP` pytest aborts at start-up (`tempfile` finds no usable
  directory). Point both at the per-check Low scratch.
- **`LOCALAPPDATA`/`APPDATA` (per repo).** Tests that create their storage there get access denied. Point them into
  the scratch; the private-folder check still passes because the token user is unchanged.
- **`.pytest_cache` in the checkout.** Write denied, reported as `PytestCacheWarning`; harmless unless the repo
  turns warnings into errors. `-p no:cacheprovider` removes it (now in the A example).
- **`__pycache__` in the checkout and venv.** Write fails silently; tests unaffected. `-B` or
  `PYTHONDONTWRITEBYTECODE=1` avoids the attempts. A Low check also cannot leave `.pyc` files behind.
- **git.** Reads work; `git status` skips its index refresh silently (exit 0).
- **Network.** Not blocked at Low (as T8 states).
- Not measured: Task Scheduler task creation and COM launches other than CIM at Low; the before/after task and
  Run-key comparison (T7) stays.

Implementation notes: `subprocess.Popen` cannot take a token, so the Low child needs a `CreateProcessAsUserW` path.
The smallest change is in the launch gate (`win_job._run_launch_gate`): when the approval asks for Low, create the
suspended child from a lowered duplicate of the gate's token, inheriting the gate's std handles through
`PROC_THREAD_ATTRIBUTE_HANDLE_LIST` (the spike used `bInheritHandles` with the stdio handles only), and resume it as
today; the gate and the child stay in the same contained job. PeerHub creates and removes the scratch at medium
(deleting Low-created content works). Record `integrity: low` from the child token, not from the request.

Unit and integration (fakes, no provider): allowlist parsing, refusal of duplicate IDs, unknown keys and schema
versions, a file or parent under a writable root, a link, a writable DACL, a digest mismatch; slot grammar negative
corpus (the #780 and `grant_classifier` corpora plus `..`, drive, ADS, device names, `@`, leading `-`, links and
junctions per component); `.cmd`/`.bat`/`.ps1` programs refused; T3 tree gates including an execution-config file
left untracked by an *earlier* ask, case variants and namesakes; T10 with a forged worktree `.git` file; environment
allowlist (canary `GH_TOKEN` and `OPENAI_API_KEY` absent); `PATH` rebuild; a detached grandchild dead after the ask
(Windows job test, as `tests/communication/observation/test_agy_updater_containment.py`); a Low-integrity child
cannot write the allowlist or a medium file; lock refusal with a second live writable cx ask; timeout and output
caps; retry bound, gates recomputed per retry, deadline sharing and quota stop; evidence redaction; read-only ask,
chain, batch and non-Windows refusals.

Live (NW checklist, one host, owner present): one Cognia lane with a known red test: (1) without an approved entry the
ask refuses before spawn; (2) with it, red recorded, one retry, green; (3) a `conftest.py` planted outside
`--expect-paths` is skipped with its reason; (4) afterwards no process of the check remains (job query), the scratch
is gone and the task and Run-key comparison is empty.

## Review

Independent design review by cc.deepthink (claude-opus-5-5) on a Git-free export, 2026-12-19: APPROVE WITH
CHANGES (scored frame OBJECT, 62/100). All ten findings are addressed above: whole-tree gates against a trusted base
(T3), a host-wide lock against other live cx asks (T6), process escapes listed and compared (T7), tampering by check
code and Low integrity (T9, Low integrity), root matching from host state (T10), the lead-agent injection residual
(T1), gates recomputed per retry (T11), PE-only programs, `PYTHONSAFEPATH` and scratch outside writable roots (T4,
T5), and split decisions with a defined slot syntax.

## Out of scope

Weakening the Codex sandbox, loosening the product's ACL check, letting the peer request a check from its reply, and
network-blocked host runs without option C.
