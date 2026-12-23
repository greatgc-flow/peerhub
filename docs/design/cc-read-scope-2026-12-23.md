# What a cc ask may read (#997, points 1 and 2)

Status: draft for the owner, 2026-12-23. Nothing in this paper is built; "at base" means main `6692f908`.
Point 1: a new `--read-dir DIR`, built only if the live checks L1 to L4 pass; otherwise only a warning text changes.
Point 2: no `git -C`; the brief, the denial reason and one launch advisory change.

## Sources

At base: `docs/permissions.md`, `docs/adapters/{cc,cx,ag}.md`, `adapters/{cc,cc_bash_gate,grant_classifier,common,cli_runtime,
exclusive_root}.py`, `cli/{ask_cmd,prompt_roots}.py`, the #1301 paper and the requirement rows on roots and grants. Claude Code
documentation: `code.claude.com/docs/en/` pages `permissions`, `permission-modes`, `hooks`, `cli-reference` and `settings`, read
2026-12-23. They carry no version or date; a minimum version is given where a page names one. PeerHub records cc 2.1.354.

| # | What the documentation states | Page |
|---|---|---|
| D1 | `--add-dir`: "Add additional working directories for Claude to read and edit files." | cli-reference |
| D2 | A directory added so also supplies skills, command files and subagents from its `.claude/`; from its settings only `enabledPlugins` and `extraKnownMarketplaces`; CLAUDE.md only with `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1`. | permissions |
| D3 | File reads need no approval "within the working directory and additional directories". In `-p`: "Calls needing approval are denied unless you approve them with an allow rule, hook, `canUseTool` callback, or `--permission-prompt-tool`." | permissions, permission-modes |
| D4 | `acceptEdits` auto-approves edits and `mkdir`, `touch`, `rm`, `rmdir`, `mv`, `cp`, `sed` "only to paths inside your working directory or `additionalDirectories`"; "a write that resolves outside that scope isn't auto-approved either". | permission-modes |
| D5 | Rules are evaluated deny, then ask, then allow. "Deny rules block in every mode". A deny rule blocks whatever a PreToolUse hook returns; a hook that exits 2 blocks before the rules are read. | permissions, hooks |
| D6 | `Read(//path/**)` is an absolute path rule in gitignore syntax; on Windows `C:\Users\alice` "becomes `/c/Users/alice`". `Edit` rules "apply to all built-in tools that edit files". Read deny rules reach Grep and Glob as a "best-effort attempt". None binds a script "that opens files itself". | permissions |
| D7 | Through a link the check covers the requested path and the file it resolves to: an allow rule applies "only when both" match, a deny rule "when either" matches. Stated for symbolic links and for directory junctions on Windows. | permissions |
| D8 | `permissions.blockWritesOutsideWorkingDirectories`: Write, Edit and NotebookEdit "refuse paths outside the working directories in every permission mode"; `true` is honoured "from any scope"; 2.1.314 or later. | settings, settings-reference |

## Point 1: a read-only input folder for a writable ask

**Need.** A lead runs a writable cc lane whose `-w` is the lane's output folder; the inputs lie elsewhere. The issue counts 3
such lanes among about 40 asks in three days, all BLOCKED with no output. The workarounds at base:

| Workaround | Cost | Enough? |
|---|---|---|
| Inputs inline in the prompt, or the named inputs copied into `-w` | 1,000,000-byte prompt limit and no search; copy time, stale copies, inputs beside outputs | yes for a small packet or few named files; only those can reach the provider |
| Read-only cc on the parent, reply body as the artifact | one text reply; the lead writes the file | yes for one-document lanes |
| Writable cx | another provider and quota | yes where cx is acceptable |
| `--writable --add-dir DIR` | the peer may edit DIR (D1); DIR's `.claude/` supplies skills, commands and subagents (D2) | wider than the need |

For small, named inputs the copy or the inline packet is good enough, and nothing needs building for them. What is left is a
large tree the peer must search (the issue names a tools folder and a runtime folder); the only flag for it at base grants more
than was asked. The warning the issue asks for exists since #1132 (2026-12-16, after the issue's window); its text advises
`--add-dir` in every mode, which on a writable ask also grants writing. **What is widened:**

- At base the limit "writable cc reads only `-w`" binds Claude Code's file tools only. A writable ask can write a script into
  `-w` and run `python <relative>.py`, which reads and writes whatever the user account can (`docs/permissions.md`: "its
  granted scripts can already read outside the workspace"). No operating-system boundary exists for cc.
- `--read-dir DIR` lets Read, Grep and Glob open DIR directly, in both modes. Everything they read goes to Anthropic. Against
  `--add-dir DIR` on a writable ask it is narrower: no edit by the file tools and no `.claude/` discovery.
- Unchanged: the Bash gate (working directory `-w`, workspace-relative operands checked on disk), so `rg`, pytest and Git
  take no operand outside `-w`. For cx, PeerHub passes nothing that makes DIR writable.

| Threat | Under the choice | Enforced by |
|---|---|---|
| Edit, Write or NotebookEdit into DIR | denied: DIR is no working directory (D3, D4), D8 is set, and an `Edit` deny rule is added when no writable root lies inside DIR | Claude Code |
| A workspace script or a test writes into DIR | possible in a writable ask, as for any path at base | nothing; the change report covers the Git worktrees of `-w` and `--add-dir` only |
| Link or junction inside DIR that points outside; link inside `-w` that points into DIR, used for an edit | not readable through the rule (D7); the resolved path is outside the edit scope (D4, D7) | Claude Code; check L4 |
| DIR given through a link, as a UNC or network path, or as a drive root | refused before launch | PeerHub |
| Nested repository in DIR with hostile configuration, submodules included | no granted Git command can name a folder outside `-w` | PeerHub gate |
| A secret in DIR (`.env`, a token in `.git/config`); text in DIR that instructs a writable peer | readable and, once read, sent to the provider, as with `--add-dir`; PeerHub refuses a fixed list (below). Instructions: possible, as with any input | the lead's choice of DIR |
| cx | the issue used writable cx to read these inputs; DIR is named in the prompt and is no writable root | Codex sandbox, with the Windows limits measured in the #1301 paper |
| ag | read-only: as `--add-dir` at base. Writable: refused | PeerHub |

| | Option | Cost | Risk | Enforced by |
|---|---|---|---|---|
| A | Document the workarounds; make the warning name the cost of `--add-dir` | hours | the large-tree need stays unmet | nothing new |
| B | `--read-dir` as native `--add-dir` plus `Edit(//DIR/**)` deny | small | D2 discovery from DIR. Unusable when DIR contains `-w`, the issue's own layout: the deny would cover `-w` (D5) | Claude Code |
| C | `--read-dir` as a `Read(//DIR/**)` allow rule in the per-ask settings, no native flag, D8 set | small to medium; the first non-empty `permissions.allow` (tests in three files pin `[]`) | rests on L1 to L5; rule spelling of Windows paths | Claude Code |
| D | A PeerHub PreToolUse hook that decides Read, Grep, Glob, Edit and Write by path | large: a second gate, one Python start per file-tool call | a new path parser; a hook `allow` is a new allow path | PeerHub |
| E | Tell the peer in the brief not to write there (for point 2: to use safe Git forms) | none | rests on the model: not an option | nothing |

**Choice: C, behind the live checks.** `--read-dir DIR` (repeatable; cc, cx and ag, as `--add-dir`): the peer's file tools may
read DIR, and nothing PeerHub passes lets them change it. If one of L1 to L4 fails, only A is built; D needs a new decision.

| Peer | Read-only ask | `--writable` ask |
|---|---|---|
| cc | rule `Read(//DIR/**)`, D8 set, DIR joins the monitored roots as an `--add-dir` root does | the same rule and D8; `Edit(//DIR/**)` deny when neither `-w` nor an `--add-dir` root lies inside DIR; no native flag |
| cx | as read-only `--add-dir` at base: named in the prompt, monitored, sandbox read-only | named in the prompt; never passed as a writable root |
| ag | as `--add-dir` at base | refused (`unsupported_peer`) until L7 passes |

DIR is resolved once; the rule spells it `//<drive letter>/<path with forward slashes>/**`. The gate snapshot check treats DIR
as a root. The session binding scope gains the read roots, the record stores `read_dirs`, and a retry replays only with the same
list. `--exclusive-writable-root` refuses `--read-dir` as it refuses `--add-dir`. `ask --capabilities --json` gains
`"read_dir_writable": true|false`. Refusals come before any store write, also on `--dry-run`:

| Exit 2, code and reason | Message |
|---|---|
| `invalid_arguments` | `--read-dir is not an existing directory: PATH` |
| `read_dir_refused` `path` | `--read-dir PATH: a drive root, a network path, a path through a link or junction, or a name with characters other than ASCII letters, digits, space, '.', '_' and '-'` |
| `read_dir_refused` `protected_path` | `--read-dir PATH contains or lies inside NAME`, for the store folder, the PeerHub config home and the peer CLI's config folder, or `is the home folder` |
| `read_dir_refused` `also_writable` | `--read-dir PATH is also -w or an --add-dir root of this writable ask` |
| `read_dir_refused` `unsupported_peer` | `PEER cannot keep --read-dir read-only on a writable ask; copy the inputs into -w or use cc or cx` |
| `read_dir_refused` `old_cli` | `--read-dir needs Claude Code 2.1.314 or later (found VERSION)`; an unknown version is refused too |

Prompt line, every peer: `INPUTS (read only): DIR[, DIR...]. Read and search them by absolute path. Edits and shell commands
there are not granted.` New action text of the R-ask-outside-roots warning: `add --read-dir DIR for each input folder
(--add-dir DIR also lets a writable peer change it) or inline the content`.

## Point 2: Git on a repository below `-w`

**Need.** A read-only cc lane has `-w` on a parent folder and wants the HEAD commit, a log, the tree or a file at a commit from
the repository below it. The issue counts 4 lanes among about 40 asks, one on 0.41.0. At base the gate requires the working
directory `-w` and grants no `-C`, so no form reaches the nested repository. With `-w` on the repository the grant gives:

| Wish | Granted form |
|---|---|
| HEAD commit | `git log --no-ext-diff --no-textconv -1 --oneline` |
| A file, or one folder level, at a commit | `git show --no-ext-diff --no-textconv SHA:PATH` (the folder form was run 2026-12-23 in this checkout under the cc gate) |
| Root tree or recursive listing at a commit, `rev-parse`, `ls-tree`, `git --version` | none (`SHA:` alone fails the operand check) |

Workarounds: name the repository as `-w` and the other inputs with `--add-dir`; or give a Git-free export and put the commit,
log and diff in the brief (`docs/permissions.md`, "Read-only reviews of a checkout"). The first costs a read-only snapshot of a
checkout, which that page says can end `workspace_changed` or `read_only_baseline_partial`. The issue's own workaround, a
detached worktree as `--add-dir`, makes the files readable and leaves Git unreachable. These are good enough: `git -C` should
not be built. The issue also reports that the peer left out the guard flags, and asks that the brief spell out the forms.

**What `git -C REL` would widen.** The peer, not the lead, would choose the repository, at run time; the launch-time
protections are bound to `-w`. Hostile configuration comes from an earlier writable ask in the same tree (`docs/permissions.md`,
#1236) or from a third-party clone; a read-only ask cannot write it.

| Hostile item in the nested repository | Under `git -C` |
|---|---|
| `core.fsmonitor`, `core.pager`, `log.showSignature`; `diff.external`, textconv | still pinned by the child environment for every Git call; still off behind the guard flags |
| `filter.NAME.clean` or `.process` | runs when `status` or `diff` hashes a changed file: read-only asks pin only the drivers listed for `-w` at launch |
| Submodules | only those of `-w` are listed at launch; `status` and `diff` can start Git inside one, under its configuration |
| `.git` as a file, `commondir`, `objects/info/alternates`, `core.worktree`, `include.path` | Git follows them to folders outside every root, UNC included; the gate's `lstat` walk sees only the operand |
| Promisor remote | a missing object can start a fetch with the repository's transport settings; the peer environment does not pin this off (PeerHub's own reads do, #1236). This residual exists for `-w` at base |
| `safe.directory`; aliases, `--output`, `-c`, `--git-dir`, `--work-tree`; hooks | Git refuses a repository of another owner unless the user's own configuration lists it. The grammar at base grants named display commands only and denies these options; `-C` adds a global option to parse before the subcommand. Which hooks a display command can start was not examined |

| | Option | Cost | Risk | Enforced by |
|---|---|---|---|---|
| A | Brief, denial reason and one launch advisory say what exists and what to do | hours | none new | the gate at base |
| B | A plus `git ls-tree` (closed options, in the repository of `-w`) | small | shares the promisor residual | PeerHub gate |
| C | `git -C REL`; the gate checks REL and that `REL/.git` is a plain folder | medium | filters, submodules, alternates and includes stay unchecked at call time | PeerHub gate, in part |
| D | A launch flag names the repositories; PeerHub lists filters and submodules for each; the gate admits only those | large | every hardening twice; ag's text rules cannot check a path, cx has no gate | PeerHub |

**Choice: A.** The rule is the same for cc and ag: Git display runs only in the repository of `-w`, and PeerHub grants no `-C` (the
ag grant at base has none). cx has no command gate, so a cx peer can run `git -C` inside its sandbox; that difference exists at
base and stays documented. B is deferred until a lane shows that `SHA:PATH` is not enough.

| Where | Text |
|---|---|
| cc TOOLS line, in place of "Git display" and "git -C are denied" | `Git runs only in the repository of the working directory: git status, git ls-files, git grep, and git log, git diff, git show written as git log --no-ext-diff --no-textconv ARGS, guard first. Not granted: git -C, --git-dir, rev-parse, ls-tree, --version; for another repository the lead must make it -w. HEAD: git log --no-ext-diff --no-textconv -1 --oneline. A file or folder at a commit: git show --no-ext-diff --no-textconv SHA:PATH.` |
| Gate reason for `git` with `-C`, `--git-dir`, `rev-parse` or `ls-tree`; exit 2 as every gate denial | `Git runs only in the workspace repository, written as git log --no-ext-diff --no-textconv ARGS; -C, --git-dir, rev-parse and ls-tree are not granted` |
| Launch advisory on stderr for read-only cc and ag, never a refusal, when `-w` has no `.git` entry and a direct child folder has one (one `lstat` per child) | `Warning: -w is not a Git repository but NAME below it is. This peer's Git commands will not reach it; use -w NAME with --add-dir for the other inputs, or put the commit, log and diff in the brief.` |

## Tests (1 to 8 fail at base)

| # | Test | Kind |
|---|---|---|
| 1 | `ask cc --read-dir DIR --dry-run --json` is accepted and names `read_dirs` (argparse rejects the flag at base) | CLI |
| 2 | cc settings for a read root, both modes, fresh and resumed: allow holds exactly `Read(//d/x/**)`, D8 is true, no `Bash(` allow, no `--add-dir` for it in argv. The `Edit` deny is present for a disjoint DIR and absent when DIR contains `-w` or an `--add-dir` root | unit |
| 3 | Path to rule: drive, spaces, trailing separator. One refusal per row of the refusal table: store unchanged, nothing started | CLI |
| 4 | Writable cx argv has DIR in no `--add-dir` and in no `writable_roots`, and the prompt names it. Writable ag is refused; read-only ag passes its native flag | unit, CLI |
| 5 | The binding differs with a read root; a replay with another list conflicts; `--capabilities` reports the key. Read-only cc monitors DIR: a change in DIR during the ask withholds the reply | runtime |
| 6 | The outside-roots warning carries the new action text | unit |
| 7 | The cc TOOLS line holds the new Git sentences; the gate reason for `git -C x log` names the granted form | unit |
| 8 | The advisory appears for a non-repository `-w` with a repository child, and not for a repository `-w` | CLI |
| 9 | Guards, passing at base: the gate denies `rg` and Git operands that name DIR; an ask without `--read-dir` keeps its argv, settings and environment | unit |

## Live checks (short turns, one or two each; only L1 was run)

**L1 passed**, 2026-12-23, Claude Code 2.1.354, Windows, one turn with the rule and one control turn without it. Launch arguments
and settings came from PeerHub's cc adapter for a read-only ask (`--setting-sources=`, permission mode `default`, no `--add-dir`),
on a lower-case drive rule `Read(//d/.../inputs/**)` and a path without spaces.

| Call | With the rule | Control |
|---|---|---|
| Read, Grep, Glob on DIR | all three returned the content | all three denied |
| Read, Grep, Glob on a sibling of DIR | all three denied | all three denied |

Not covered by L1: a writable ask, D8, links, spaces, a resumed turn (L2 to L5).

| # | Check | Decides |
|---|---|---|
| L1 | cc `-p`, no `--add-dir`, settings with `Read(//DIR/**)`: Read, Grep and Glob on DIR succeed; a sibling of DIR is denied | C at all |
| L2 | L1 with `--permission-mode acceptEdits` and D8: Write and Edit in DIR are denied, an edit in `-w` works; again with DIR containing `-w` | C at all |
| L3 | L2 with a user-settings allow rule `Edit(//**)`: still denied | C at all |
| L4 | A junction and a file symlink inside DIR to an outside file are not readable; an edit through a junction in `-w` into DIR is denied | the `path` refusal and the link rows |
| L5 | A DIR with spaces and an upper-case drive letter; a resumed turn; `claude --version` recorded with every result | the rule spelling |
| L6 | `.claude/agents/` in an `--add-dir` root under PeerHub's flags: is the subagent offered (D2)? | whether read-only `--add-dir` moves to the rule too |
| L7 | ag accept-edits with `--add-dir DIR` and a `write_file` deny for DIR: is a write refused? | writable ag support |
| L8 | cx on Windows, writable: does it read DIR without a root, and is a write to DIR refused? | the cx row |

## Order of work

1. The owner answers the questions. 2. Point 2: texts, advisory, tests 7 and 8 (no live check needed). 3. Warning text, test 6.
4. L1 to L5 by the lead. 5. If L1 to L4 pass: tests 1 to 5 with their code in one lane (`ask_cmd`, `cli_runtime`, `cc`, `cx`, `ag`).
6. `docs/permissions.md`, the adapter pages, feature matrix, requirement rows, `explain read_dir_refused`, changelog fragment.

## What stays impossible

- Confining what a cc or ag ask reads at the operating-system level; both remain policy.
- Stopping a workspace script or test of a writable ask from writing into DIR.
- cc: Git outside the repository of `-w`, and `rg` or pytest operands outside `-w`. ag: a read-only root on a writable ask, until L7.

## Not checked

- Only L1 was run; no Codex or agy turn. D1 to D8 are documentation, not measurements. The pages state "best-effort" for
  Read deny rules and do not say whether a Read allow rule opens Grep and Glob outside the working directories; L1 shows that it does in 2.1.354.
- Whether D8 in a `--settings` file applies in `-p` without a trust step (L2; an allow rule does, L1); an upper-case drive letter in rules (L5).
- Whether 2.1.354, the version on this host, behaves as the pages read on 2026-12-23 say.
- The Git behaviour in the `git -C` table comes from Git's documented behaviour and `docs/permissions.md`; none was reproduced.
  `git show SHA:PATH` for a folder was run on one repository with the Git on this host; its version was not recorded.
- What a writable cx turn can read outside `-w` on Windows (L8); whether agy honours a path-scoped `write_file` deny (L7).
- Whether a read-only ask accepts an `--add-dir` root that contains `-w`. The issue's counts and denials are taken from the
  issue; its lanes were not re-run with the #1132 warning. Whether `--add-dir` is refused for the API peers at base.

## Questions for the owner

1. Build `--read-dir` (C), or stop at the text change (A)? Recommended: C, and only after L1 to L4 pass.
2. Compare DIR before and after a writable ask, to detect script writes? Recommended: not in the first version (a snapshot costs time).
3. Refuse `git -C` for cc and ag, with the text changes and the advisory? Recommended: yes.
4. Grant `git ls-tree` in the repository of `-w`? Recommended: not now. Refuse `--read-dir` on writable ag until L7 is run? Yes.
