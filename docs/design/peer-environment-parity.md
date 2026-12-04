# Which instruction files did each peer load?

## Decisions · 2026-12-05

Add an advisory **Instruction files** section to `peerhub diag` for cc, cx and ag. It answers a lead’s question before delegating work: “Which standing instructions are visible from this working directory, and where do the peers differ?” Use the resolved working directory, defaulting to the caller’s cwd. A linked worktree has its own Git root. PeerHub observes native CLI discovery. Rule files and their maintenance belong to their owners.

The policy remains unified by default. The owner defines named exceptions and their ceilings, the lead selects them per task, and ask and monitor identify effective options. Only the lead writes Git. A diagnostic difference or evidence gap is informational and has no effect on dispatch. [Existing launch options](../adapters/cli-options.md)

## What the lead sees

Proposed output for `peerhub diag` in `outer/repo/sub`, using illustrative paths and times. Every file inherits the method, confidence and observation time on its peer row. Levels describe location relative to the selected cwd and worktree. Render every observed file, including imports.

```text
Instruction files   cwd=<repo>/sub
cc  InstructionsLoaded   exact           observed 10:20Z
    ancestor   <repo>/../CLAUDE.md
    repo       <repo>/CLAUDE.md
    cwd        <repo>/sub/CLAUDE.md
cx  debug prompt-input   reconstructed   observed 10:21Z
    repo       <repo>/AGENTS.md
    cwd        <repo>/sub/AGENTS.md
ag  conversation DB      best-effort     observed 10:18Z
    user       ~/.gemini/GEMINI.md
    repo       <repo>/AGENTS.md
    repo       <repo>/GEMINI.md
    cwd        <repo>/sub/AGENTS.md
    cwd        <repo>/sub/GEMINI.md
Differs across peers: yes — <repo>/AGENTS.md appears for cx and ag only.
```

Use `user` for a user rule, `ancestor` above the Git root, `repo` at the root (also when cwd equals root), `nested` between root and cwd, `cwd` at a deeper working directory, and `other` for a source elsewhere. Compare normalized absolute path sets before abbreviating paths for display. Ignore repeated events and enumeration order. Files with identical text at different paths still differ. The line compares observed sources only, with the confidence shown per peer. It makes no claim about rule precedence or model compliance.

Print **yes** with a witness path and peers when comparable observations differ. If a third peer is unknown, name the differing pair and leave the third peer’s membership unresolved. Print **no** when all three usable observations yield the same set. Otherwise print **unknown** with the missing evidence. Incomplete captures can show positively identified files with a partial label, but omissions from them cannot establish a difference. An empty list requires affirmative evidence that discovery completed with zero files. Missing evidence gets an `unknown` row with method and reason.

## How to collect evidence

The owner’s December 5 probe placed distinct rule files in `outer/`, `outer/repo/` (Git root) and `outer/repo/sub/` (cwd). The following observations apply to the tested versions and launch configuration. Reuse the working directory, account and discovery-affecting settings of the PeerHub invocation being described. Never ask the model to identify its sources. In the probe it misattributed paths.

| Peer and confidence | Observation and collection method |
|---|---|
| cc 2.1.336 · exact | A per-run `--settings` file registering an `InstructionsLoaded` hook produced `file_path`, `memory_type` and `load_reason`. Discovery reached from cwd through repo and outer to the drive root and included `CLAUDE.local.md`. Capture startup events on a normal ask, using a local collector that extracts only these fields. Preserve existing hooks and effective settings. Bound the observation to that invocation’s startup so later file reads do not enter the comparison. Stream-json init’s `memory_paths` identified only the auto-memory directory. The probe did not cover `--setting-sources project,local`. Test hook compatibility with that mode and with the adapter’s instruction-suppression settings before using a capture from either. If capture would change discovery, or hook completion cannot be distinguished from silence, report the gap. [cc adapter](../../peerhub/extensions/adapters/cc.py) |
| cx 0.174.0 · reconstructed | Run `codex debug prompt-input "<p>"` in the selected cwd with a fixed neutral prompt and matching discovery configuration. The probe took about 1.8 s without inference. Its JSON contained a merged `# AGENTS.md instructions for <cwd>` block with repo and sub content, excluding outer. The header identifies the working directory only. Enumerate eligible files in native order from the worktree root down to cwd, accounting for effective overrides, fallback names and any user instructions contributing to the block. Attribute paths only when the candidate contents uniquely explain the rendered block, allowing the CLI’s known separators and newline handling. Unexplained text, ambiguous identical candidates or unsupported truncation yield unknown coverage. Never list a candidate solely because it exists. |
| agy 1.5.23 · best-effort | The CLI exposed no inspection flag. The probe’s SQLite conversation DB under `~/.gemini/antigravity-cli/conversations/<id>.db` contained protobuf records with rule paths and contents for repo and sub `AGENTS.md` and `GEMINI.md`, plus `~/.gemini/GEMINI.md`. Project discovery stopped at the Git root. Open only the DB for a known matching normal ask and account, read-only with a short timeout. Decode recognized rule records for that startup. A pathname mentioned in a message, an older turn or tool output is insufficient. Missing conversation binding, locked DB, unrecognized format or unsupported turn boundary yields unknown. The format is internal. |

## Freshness and failure

On a diagnostic cache miss, run only the bounded local cx command. For cc and ag, reuse the most recent matching normal-ask startup observation. Until one exists, show `unknown — no matching observation`. Diag starts no model turn.

Cache per peer, CLI version, normalized cwd and worktree root, account, and effective discovery settings (including cc setting sources, suppression and launch mode). Keep the capture time and method. Proposed reuse window is five minutes. Invalidate sooner on a changed input or a created, changed or removed candidate in the monitored discovery chain, including known imports and user files. Where the full dependency set cannot be enumerated, retain the capture timestamp and its historical meaning. Never transfer a fresh-start observation to a resumed context. On expiry show stale age, exclude the row from comparison and refresh by the same method. Distinguish unsupported CLI/version, timeout, access denied and parse failure in the affected row. Other peers still render.

Extract locally and retain only the paths and metadata needed for this report. Abbreviate the account home in displayed paths. Discard raw prompts, rule text, hook payloads and DB blobs. Errors identify the failed method without dumping its input.

## TDD cases and PR order

Use synthetic CLI output, hook events, a fixture DB and a controlled clock. Live CLI checks require opt-in.

| Case | Input | Expected result |
|---|---|---|
| 1 | Three observations as in the example, with a repeated cc event and a Windows path case variant | Correct levels and confidence on every file. Deduplicated paths. Difference line identifies a witness. Reordered equal sets yield no. |
| 2 | cc startup includes an ancestor import and a local rule, then a later on-demand event. Repeat with only init memory paths or unverified setting sources. | First row shows both startup files as exact. Later event is excluded. Other runs show unknown with reason. Existing settings and hooks survive capture. |
| 3 | cx JSON merges distinct repo and sub text. Outer has another candidate. Repeat in a linked worktree, with a shadowed default, ambiguous content and truncated JSON. | Only uniquely matched sources in the selected chain appear. Shadowed and outer files are excluded. Ambiguity and parse failure are reported. No inference request. |
| 4 | Bound ag DB includes global and both project filenames at repo and sub, plus a path in chat text. Repeat with wrong conversation, locked DB and changed protobuf layout. | Five observed paths, best-effort. Chat path excluded. Failure variants show unknown. DB contents and state are preserved. |
| 5 | Change cwd, account, version, settings or a candidate file, create a nearer override, advance past five minutes, or supply a resumed session. | Old observation never represents the new context. A cx cache hit avoids a subprocess. A miss refreshes cx locally. Missing cc/ag evidence causes zero extra asks. |
| 6 | One peer unavailable, two comparable peers differ. Repeat with two equal peers, a partial list, and a peer with verified zero files. Include private rule text in fixture output. | First result names the differing pair. Equal pair plus missing peer yields unknown. Partial omissions never count as absence. Verified empty is displayed explicitly. Diag and cache omit rule text. Dispatch is unaffected. |

1. **Report and cx reconstruction** — add the diag section, path comparison, freshness handling and local cx inspection. Show explicit unknowns for the other peers. Cases 1, 3, 5 and 6.
2. **cc observation** — capture startup hook events on normal asks. Verify that capture preserves each supported launch mode, including `project,local`. Cases 2 and 5.
3. **ag observation** — add the read-only, version-tested decoder, bind it to a known startup and exercise the three-peer output. Cases 4–6. A CLI update that invalidates decoding leaves a visible unknown until the reader is verified.
