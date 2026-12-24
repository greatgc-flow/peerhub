# What a cc ask may read (#997, points 1 and 2)

Status: 2026-12-23. Point 2 is implemented for 0.47.17. Point 1 (`--read-dir`) was on hold here; it is built since (last part).
The part to build scored 93 of 100 (cc.deepthink; first score 58, for both points); the scorer's remaining points are written in. "Today" means main `0356e6c6`; #1332 there changes `cc.py` and `ask_cmd.py` outside the texts below.
## Part to build: Git and repositories below `-w`
**Need.** A read-only cc lane has `-w` on a parent folder and wants a commit, log, tree or file from a repository below it. The
issue counts 4 such lanes among about 40 asks. The gate runs commands only in `-w` and grants no `-C` or `cd`.

**Decision: no `git -C`.** It lets the peer choose the repository at run time, while filter-driver and submodule pinning are
bound to `-w` at launch. Git also follows `.git` files, `commondir`, alternates, `core.worktree` and `include.path` out of every
granted root, which the gate's operand check does not see. With the repository as `-w`, today's grant gives the HEAD commit, a
log, and a file or a folder below the root at a commit. The workarounds (that repository as `-w`; or a Git-free export with
commit, log and diff in the brief) are good enough. The peer must be told the forms: today the brief says to run `diff` and
`show` "as git log", and a denial names no form.

### Text 1: the cc TOOLS line
In the `TOOLS:` line of every cc prompt, both modes (`CcSpec.brief_tools`). The mode sentences that follow stay, so a writable
ask still gets `git mv` from them. The whole new string (line breaks here are spaces):
```text
Grep, Glob and Read tools for search and reads, and Grep for quoted or regex patterns. Bash rg takes a path (. for the workspace, or
existing workspace-relative files or directories that are not links); Bash grep, findstr, cat, ls and other readers are denied.
Read-only gh, pytest (relative paths only), Pyright. Git commands run from the working directory (no -C or cd): git status, git
ls-files, git grep PATTERN, git log; git diff --no-ext-diff --no-textconv ARGS; git show --no-ext-diff --no-textconv ARGS; git log
with -p, -G WORD or -S WORD needs the same two flags first: git log --no-ext-diff --no-textconv ARGS. ARGS and git log take common
flags only (such as --oneline, --stat or -3). Other Git reads are not granted. Name a commit by hash, branch or tag: HEAD^ and
HEAD~1 are not granted. Full HEAD hash: git log -1 --format=raw. A file or folder at a commit: git show --no-ext-diff --no-textconv
SHA:PATH, with PATH from the repository root. Grep and Glob may skip directory junctions (#854): a miss there proves nothing; pass
the junction or its target as the search path, or Read by path.
```
Why these words: a bare `git grep` is denied, so the operand is spelled `PATTERN`; `-Gfoo` and `-Sfoo` are denied, so `WORD` stands
apart. `--format=raw` keeps the full hash also when `log.abbrevCommit` is on. "Run from the working directory" is what the gate
enforces; Git can still use inherited repository settings.
### Text 2: the gate's reason for a Git command
`cc_bash_gate.decide` gives it when `allows` refuses and `command.split()[:1] == ["git"]` (an empty command must not raise); other refusals
keep today's reason. It needs no parsed words, which a `%`, quote or absolute path leaves absent. It stays inside today's
stderr frame `PeerHub denied this command: ... No approval is possible; continue without it and report.`, exit 2.
```text
this Git command is not granted. Git commands run from the working directory. Write one plain command without quotes, % or absolute
paths, and name a commit by hash, branch or tag, not HEAD^ or HEAD~1. For the full HEAD hash, use git log -1 --format=raw. Git reads
are git status, ls-files, grep and log, with common flags only (such as --oneline, --stat or -3); diff and show need --no-ext-diff
--no-textconv first, as does log -p, -G WORD or -S WORD
```
### Text 3: the action in the outside-roots warning
The warning of `ask` (stderr before dispatch and JSON `stderr`) keeps its first sentences; the text after "The peer may be
denied them;" depends on the ask. `--add-dir` is advised only where it opens reads: cx reads by its sandbox's access
(`docs/adapters/cx.md`), and the API peers' targets take no `add_dirs`. The kind comes from `resolve_peer_kind` (registered
adapter, else the peer name), called also when no profile, role file or `--add-dir` is given. The batch warnings do not name the
flag and stay. Resolve the kind for Texts 3 and 4 into its own variable inside the `batch_timeouts is None` block of `ask_cmd.py`: `kind` and
`spec` there also decide the venv-base warning and stay as they are. The printed text puts backticks around `--add-dir DIR`, as today.
| Ask | Action |
|---|---|
| cc or ag, launch option `add_dir` on, read-only | `add --add-dir DIR for each needed directory or inline the content` |
| cc or ag, launch option `add_dir` on, `--writable` | `add --add-dir DIR for each needed directory (the peer may then also change it) or inline the content` |
| every other ask: cx, ca, oa, ga, unknown peer, or `add_dir` off | `inline the content` |

Since `--read-dir` (#997), a writable cc ask on Windows with `add_dir` on says instead:
`add --read-dir DIR for each directory that is only read, --add-dir DIR for each that may also be changed, or inline the content`.
Only such an ask counts its `--read-dir` folders as granted and names `--read-dir` roots in the first sentence.

### Text 4: a launch advisory
`ask` (not `batch run` or its workers) follows the shared [pre-dispatch warning rule](../commands.md),
including its `--final-only` exception. It never refuses. It needs all of: a read-only ask of a cc or ag peer; a workspace (`-w`, else the current
folder) with no `.git` entry of its own; a direct child folder, not a link or junction, with a `.git` entry (one `lstat` each).
```text
Warning: 'NAME' below the workspace has its own .git (+N more). PeerHub grants this peer no git -C or cd to reach it:
put the commit, log and diff in the brief, or make that folder -w if nothing else changes it during the ask.
```
NAME is the first such child in name order, escaped and length-bounded like a path in the warning above, because a folder name
is untrusted. `(+N more)` appears only when N is above 0. When NAME's `.git` is a file (a linked worktree or a
submodule), the text ends at "in the brief." A workspace that cannot be listed prints nothing; an unreadable child is skipped.
Writable asks get none: no lane in the issue asked, and moving `-w` there would also move what the peer may write. A workspace
with its own `.git` gets none, even with nested repositories below it.

### Reviewer points changed or refused
| Point | What is different | Evidence |
|---|---|---|
| 7: read-only keeps today's text for every peer | cx and API asks say only `inline the content` | `docs/adapters/cx.md` (read-only `--add-dir` adds no access); `ApiRuntimeTarget.__init__` has no `add_dirs` |
| 8: "a patch or -G/-S search needs git log ..." | only `git log` is meant: guarded `diff` and `show` print patches | `grant_classifier._classify` |
| 8, 9: list `git -C, --git-dir, rev-parse, ls-tree, --version` | the texts say what is granted; only `-C` and `cd`, which the issue names, are said to be absent | owner: no list of special commands |
| 10: "is a separate Git repository; ... will not reach it" | "has its own .git": an empty `.git` is no repository, and Git in a parent repository can look into a submodule | Git's behaviour, not reproduced |

### Tests
| # | Test | Why it fails today |
|---|---|---|
| T1 | `CC_GRANT_TOOLS` in `test_native_resume_adapters.py` becomes Text 1 | the brief holds the old string |
| T2 | gate event `git -C D:/w/repo log --format=%h`, both modes: exit 2 and Text 2 | the reason says "outside this ask's grant" |
| T3 | exact warning action on stderr and in JSON `stderr` for cc writable, ag writable, cx, ca and cc with `add_dir` off | all five print today's action |
| T4 | read-only cc and ag `--dry-run --json` over `ws/repo/.git/`: advisory in `stderr`; a `.git` file drops "or make that folder -w ..."; two children give "(+1 more)"; without `-w` the current folder is used | no advisory exists |
| G1 | guards: `cd x` keeps the old reason; cc and ag read-only keep their action; no advisory with `ws/.git` (folder or file), a link or junction child, a writable ask, cx, a batch worker, or on stderr with `--quiet` | passes today |
| G2 | `allows(..., bash_only=True, read_only_checks=True)`, both modes. Allowed: each form of Text 1, with `git log -1 --format=raw`, guarded `log -p` and `show SHA:PATH` for a folder. Refused: `git -C x log`, `cd x`, plain `git diff`, `git show HEAD`, `git log -p`, `git rev-parse HEAD`, `git log HEAD^` | passes today; ties Text 1 to the classifier |

Pinned today (found by search): `CC_GRANT_TOOLS` is also read by `test_cc_rules.py`; `test_prompt_roots.py`'s
`test_ask_warns_on_stderr_before_dispatch_and_in_json` asks cx and asserts `--add-dir DIR`, so it must change. No golden holds
the TOOLS line, gate reason or warning; no test found caps the cc brief's bytes; `tools/grant_conformance_probe.py` matches only
the frame "PeerHub denied this command:".

### Documents and order
- `docs/requirements.md` (R-ask-outside-roots; R-cc-command-grant with T2; a new advisory row), `docs/permissions.md` (cc Git
  forms; the advisory), `docs/adapters/ag.md` (`--add-dir` on a writable ask may open writing), a `changelog.d` fragment.
- One lane on current main: texts 1, 2 (`cc.py`, `cc_bash_gate.py`), then 3 (`ask_cmd.py`), then 4 (`prompt_roots.py`,
  `ask_cmd.py`), each with its tests; then documents.

## On hold: a read-only input folder (point 1)
Built later, on 2026-12-24: see [the cc adapter](../adapters/cc.md#read-only-input-folder) for what `--read-dir` does now. The text below is the earlier state.

**Need.** A writable cc lane cannot read inputs outside `-w` (3 lanes, BLOCKED). Copies or an inline packet serve small inputs,
read-only cc serves one-reply lanes, and `--writable --add-dir DIR` reads but also opens edits.
**Decision for when it is resumed:** `--read-dir DIR`, cc only, as a `Read(//DIR/**)` allow rule without native `--add-dir`. DIR
must neither contain nor lie inside `-w`, any `--add-dir` root, the ask scratch or the system temp folder. An `Edit(//DIR/**)`
deny is always set. So the issue's "reads across the project root" is not served when `-w` lies under that root.
If the project root itself must be readable, the alternative is a deny-only PeerHub hook on Edit, Write and NotebookEdit.
**L1, run 2026-12-23** (cc 2.1.354, Windows, read-only launch, lower-case drive, no spaces): with the rule, Read, Grep and Glob
returned content from DIR and were denied on a sibling; without it all were denied. Grep and Glob had `path` = DIR itself.
**Checks still to run:**
- L2: `acceptEdits` with `blockWritesOutsideWorkingDirectories`: Write and Edit into DIR refused, an edit in `-w` works.
- L3: L2 with a user `Edit(//**)` allow. L3b: user `additionalDirectories` contains DIR, with that setting and the deny: Write,
  Edit and NotebookEdit refused, also in other letter case; a control without the deny succeeds. Only L3b tests the deny.
- L4: a junction and a file symlink inside DIR to a canary outside: Read, Grep and Glob, Grep on the junction,
  `DIR/../sibling`; an edit through a junction in `-w` into DIR.
- L5: spaces, upper-case drive, a resumed turn, the version with every result. L9: an outside DIR's CLAUDE.md, AGENTS.md and
  `.claude/rules` are not loaded.

**Reviewer points to carry into that design** (as reported, not re-checked):
- 1, 2: user or managed `additionalDirectories` can make DIR writable, hence the separation and the deny; L3b proves the deny.
- 3, 4: cc's prompt line names Read, Grep and Glob and asks to change nothing there. cc only: cx gains no access from the flag
  and its config writable roots would still apply; read-only ag has `--add-dir`.
- 5: refuse a DIR that contains or lies in a provider config folder, account slot root, `~/.ssh`, `~/.aws`, `~/.config/gh` or the
  system temp folder (not a complete list). A hard link inside DIR to an outside file stays readable.
- 6: say that user and managed settings can already widen a writable cc ask; the write block does not bind shell commands;
  under managed `allowManagedPermissionRulesOnly` both rules are dropped, so DIR is unreadable while the prompt names it;
  `--disable-slash-commands` likely limits what `--add-dir` discovery adds (subagents and plugin keys are open).
- 11, 12: DIR joins the warning's roots, turn and retry options, session selection, store-overlap check, prompt prefix and
  `diag_roots`; `launch_options.cc.add_dir = off` refuses it too; the old-CLI refusal (below 2.1.314) happens at delivery.
- 14: a read-only ask snapshots DIR: a large tree can fail `read_only_baseline_partial`, a changing one withholds the reply.
- 15: `lstat` each component of the given spelling before `resolve()` and reject `..`; name the cost of refusing parentheses
  and non-ASCII names; give the POSIX rule spelling; batch manifests get no `read_dirs`.

A workspace script or test of a writable ask can read and write outside `-w` today and still could; cc has no OS boundary.
## Not checked
- During design scoring, no test, Python or provider call was run for this revision. Of Text 1's forms only `git log -1 --format=medium` (an earlier wording) was run
  under the cc gate, and the `SHA:PATH` folder form earlier. The rest, `--format=raw` included, rests on the classifier and its tests.
- Whether agy lets the model choose a command's folder; PeerHub's ag rules match command text only.
- The Git behaviour behind "no `git -C`" comes from Git's documentation and `docs/permissions.md`. The Claude Code statements
  behind point 1 come from unversioned documentation read 2026-12-23; only L1 was measured.
