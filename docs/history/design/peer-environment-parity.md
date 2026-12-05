# Which instruction files did each peer load?

> Historical design for the instruction-file diagnostic. See [current diagnostic commands](../../commands.md#diagnostics-and-observation).

## Decision · 2026-12-05

Add an advisory **Instruction files** section to `peerhub diag` for the selected working directory (default: caller’s cwd). Report startup sources for cc and cx when the CLI identifies them. For ag, list files present in documented discovery locations under a separate candidate heading. PeerHub observes the environment. Rule files remain under their owners’ control.

Peer environments are unified by default. The owner defines named exceptions and ceilings, the lead selects them per task, and ask and monitor identify effective options. Git writes remain lead-only. A diagnostic difference or evidence gap has no effect on dispatch. [Existing launch options](../../adapters/cli-options.md)

## Reading the report

Illustrative output for `outer/repo/sub`, with `repo` as the worktree root:

```text
Instruction files   cwd=<repo>/sub   scope=startup
cc  InstructionsLoaded                      exact                  observed 10:20Z
    ancestor  <repo>/../CLAUDE.md           session_start
    repo      <repo>/CLAUDE.md              session_start
cx  app-server thread/start                 exact                  observed 10:21Z
    repo      <repo>/AGENTS.md
    cwd       <repo>/sub/AGENTS.md
ag  documented discovery                    candidates-unverified  scanned 10:21Z
    unverified (no CLI method) — candidates present
    user      ~/.gemini/GEMINI.md
    repo      <repo>/AGENTS.md
    cwd       <repo>/sub/GEMINI.md
Differs across peers: yes — cc loaded <repo>/CLAUDE.md; cx did not. ag unverified.
```

Each file inherits its peer’s method, confidence and timestamp. Levels are `user`, `plugin`, `ancestor` (above the worktree), `repo`, `nested` (between repo and cwd), `cwd` or `other`. At the repo root use `repo`. Compare normalized absolute paths using platform path semantics before abbreviating the home and repo paths for display. Preserve source order for display and ignore duplicates and order in the comparison.

**Exact** identifies a path reported by the runtime. Coverage is separate: a partial observation can establish presence. To print **yes**, require an exact startup path on one peer and a complete, comparable startup list omitting it on another. Name the pair and path. Print **no** only for complete, exact, equal sets across all peers. Otherwise print **unknown** and the gap. If cc and cx agree, the line reads `unknown — cc and cx agree; ag unverified`. Candidate presence, an empty candidate scan, a stale observation or silence from a hook cannot establish loaded-file equality or absence.

## Collection and failure modes

**cx · Codex app-server v2.** Launch `codex app-server` over JSON-RPC stdio with the target account, home and discovery settings. Send an `initialize` request with client info, await success, send the `initialized` notification, then request `thread/start` with `{"cwd":"<absolute cwd>","ephemeral":true}`. Read the matching response’s top-level `result.instructionSources` string array in server order (global first, when present). Close the child after the response or a bounded timeout. No turn or model call is needed. The owner’s 2026-12-05 check on 0.174.0 returned precisely the repo and subdirectory AGENTS.md paths. An explicit empty array is exact. Inspect the wire field before client defaults: missing field, malformed array, relative path, RPC failure or timeout yields `unknown` with the reason. [Protocol definition](https://github.com/openai/codex/blob/main/codex-rs/app-server-protocol/src/protocol/v2/thread.rs) · [Source change and older-server behavior](https://github.com/openai/codex/pull/17506)

**cc · Claude Code headless hook.** Capture `InstructionsLoaded` on a normal ask with per-run `--settings`, preserving existing hooks and settings. Each event identifies an absolute `file_path`, `memory_type` and `load_reason`. Include `session_start` and its `include` descendants in the startup set, using `parent_file_path` for imports. Keep `nested_traversal`, `path_glob_match`, `compact` and their imports separate as later loads. Preserve `trigger_file_path` and `globs` when supplied. If an import’s phase is ambiguous, mark startup coverage partial. The owner observed ancestor and local files on 2.1.336. Capture under `--setting-sources project,local` remains unverified. [Hook reference](https://code.claude.com/docs/en/hooks#instructionsloaded)

The hook misses AGENTS.md loaded directly through the **Project instructions** setting. An explicit CLAUDE.md import of AGENTS.md does fire it. Where direct loading is possible, label hook coverage partial even if other paths are exact. A compatible, already-running Agent SDK session can also report `(await query.getContextUsage()).memoryFiles` with path, type and tokens. Attribute those paths to the SDK and compare only a snapshot bound to the same session and startup phase. If instrumentation is unavailable or yields no evidence, show `unknown` with the reason. [Claude Code memory](https://code.claude.com/docs/en/memory#where-agentsmd-differs-from-claudemd) · [Agent SDK reference](https://code.claude.com/docs/en/agent-sdk/typescript)

**ag · Antigravity CLI 1.5.23.** Stream-json init, hooks and `/context` have no documented loaded-file list. Show `unverified (no CLI method)`. Enumerate present candidates from the CLI’s documented locations:

- At each directory from the start folder through the worktree root inclusive: `AGENTS.md`, `GEMINI.md` and direct `.agents/rules/*.md` children.
- In the effective user home: both filenames under `~/.gemini/` and `~/.gemini/config/`, plus `~/.gemini/config/rules/*.md`.
- For installed plugins: packaged rules under `~/.gemini/config/plugins/<plugin-folder>/rules/`.

Mark inaccessible scopes partial and an unavailable scan unknown. Display a successful empty scan as “no candidates found.” Activation conditions, a 24,000-byte per-file cap after includes, and a 20,000-token aggregate budget for active global and always-on rules limit what reaches context. File presence proves only candidacy. The internal conversation DB is outside this method. Proposed upstream feature request: expose loaded rule paths in documented headless output. [CLI rule discovery and limits](https://antigravity.google/docs/rules) · [Headless output](https://antigravity.google/docs/cli/headless)

## Freshness

Show the collection time for each peer. Reuse a cx snapshot or matching cc startup capture for up to five minutes, keyed by CLI version, account, cwd, worktree and effective discovery settings. Invalidate earlier on known rule or discovery-setting changes. An expired cx snapshot triggers a fresh local handshake. For cc, report stale or missing evidence until another matching normal ask. Keep resumed and fresh sessions separate. Rescan ag’s candidate locations on each diag. Report failures per peer. Store only path metadata and collection status. Collection requires neither model self-report nor rule contents.

## Acceptance cases and PR order

Use fixture transports, synthetic hook events, a file inventory and a controlled clock. Live checks are opt-in.

| # | Input | Expected |
|---|---|---|
| 1 | Fake app-server returns global, repo and nested paths, with an unrelated notification before its reply. | Validate handshake order, cwd and ephemeral flag. Display the matching response’s three exact paths in order. Child exits without a turn request. |
| 2 | Wire responses contain an empty array, a missing field, a relative path or an RPC error. Separately, child stalls. | Only the explicit empty array yields exact zero. Other rows are unknown with reason. Timeout releases the child. |
| 3 | cc startup file imports AGENTS.md. Later, traversal and glob events trigger imports, followed by compaction. Direct AGENTS loading is enabled. | Show startup import and parent, preserve lazy trigger metadata, exclude later events from startup comparison, mark hook coverage partial. A matching startup SDK snapshot can supply an exact missing path. Hook silence yields unknown. |
| 4 | ag files exist above, at and below the repo-to-cwd chain, plus global and installed-plugin rules. Repeat with an oversized file, unreadable scope and empty scan. | List only in-scope candidates with levels. Large files remain candidates. State partial coverage or zero candidates as appropriate. No DB access or inference. |
| 5 | cc positively reports a path absent from cx’s complete set. Then give cc and cx equal sets and ag different candidates. Finally omit a cx path only from a partial cc capture. | First result is yes with the witness. The other two are unknown. Candidate differences never decide the line. |
| 6 | Within five minutes repeat diag, then vary account, settings, cwd, worktree or version, change a known rule, expire the clock, or switch to resume. | Reuse only fresh matching evidence. Refresh cx on miss, indicate missing or stale cc capture, rescan ag. Other peers and dispatch continue after a collector failure. |

1. **Diagnostic section and cx** — implement the wire handshake, freshness and comparison. Cover cases 1, 2, 5 and 6.
2. **cc hook capture** — bind events to normal asks, identify imports and later loads, expose coverage gaps, and verify supported setting sources. Cover cases 3, 5 and 6.
3. **ag candidate inventory** — enumerate documented paths and exercise the full report with unverified ag evidence. Cover cases 4–6.
