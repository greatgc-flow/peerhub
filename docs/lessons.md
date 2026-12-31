# PeerHub Lessons

Generated from `peerhub/config_data/lessons.toml`; edit that file, then regenerate with:

```powershell
python -c "from pathlib import Path; from peerhub.cli.lessons import render_lessons_reference; Path('docs/lessons.md').write_text(render_lessons_reference(), encoding='utf-8', newline='\n')"
```

When you add or change a lesson, set `updated = "unreleased"`. Release preparation replaces it with the version.

Use `peerhub explain <free words>` for offline, case-insensitive AND-token lookup over titles and keywords.
Guidance codes and result labels take priority, followed by exact profile IDs (`peerhub explain <profile>`), the index (bare `peerhub explain`, `lessons` or `list`), exact lesson IDs and aliases, and keyword lookup. Each alias opens its lesson in full. Keyword matches list recipes first, then sort by ID. A single match prints in full. Open one of several matches with `peerhub explain <id>`.

## ag recipe for permissions, empty replies and long asks (`ag-recipe`)

- Aliases: `ag-requires-writable`, `ag-silence-long-asks`, `ag-bulk-profile-heuristics`, `ag-empty-reply-causes`, `ag-permission-limit`
- Updated: 0.30.4
- Keywords: ag, agy, recipe, permission, permissions, writable, read-only, sandbox, limit, failed_not_started, empty, reply, denied_empty, delivered, trustedWorkspaces, allow, allow-list, scope, glob, wildcard, grep, cat, inline, regex, command, files, binary, prompt, query-file, resume, pings, reviews, ask_delivery_failed, silence, silent, long, asks, timeout, uncertain, blocked, stream, profile, effort, flash, argon, bulk, image, WinError, 206, size
- Symptom: ag needs write permission for a writing task, returns an empty reply after a denied tool, stalls on a long ask, or rejects a large prompt.
- Fix: For inline votes or file-only asks, omit --writable to use agy's plan mode. It asks for approval before edits or modifying commands. Inline task text via --query-file and say "no tools" in an empty private workspace. Batch counts every ag task as a writer for overlap.
  - Repo access: Pass the trusted project root with -w. agy reads only that folder's GEMINI.md. In plan mode, ag can read within a trusted -w, including worktrees (measured 2026-11-27). PeerHub grants search and Git display rules such as `rg -n NAME` and `git status --short`. Inline files outside -w. Plan mode permits pytest with the read-only options in [docs/permissions.md](permissions.md). Use --writable for pyright and writing turns.
  - Empty reply: Headless agy can compose helper commands, and one denied command can leave the reply empty. PeerHub can resume the turn once under the same grant. If the reply stays empty, the ask reports denied_partial with workspace_changes. Read the brain transcript (.system_generated/logs/transcript.jsonl, field error). For file-only reads, say "use ONLY your file read tool; run NO shell command". If the reply is still empty after a confirmed read-only denial, retry with the content inlined on a new stream and request ID. For writable or uncertain asks, follow peerhub explain writes-and-uncertain first. See [docs/adapters/ag.md#empty-responses-and-denied-tools](adapters/ag.md#empty-responses-and-denied-tools).
  - Windows commands: agy runs commands in cmd. A bash-shebang wrapper can print nothing and lead to a denied fallback. Allow `python <absolute script>` with absolute paths and no `cd`, `&&` or `cmd /c` (#516).
  - If a model is rejected, compare the resolved profile from peerhub profile show with agy models. Direct Argon was retired. Choose a verified alternative explicitly and inspect the old stream before creating a new independent task. An unavailable model is not a timeout.
  - ag can stay silent until completion. The packaged silence limit is off. Use --silence-timeout-seconds off to disable an overlay limit and --timeout-seconds to extend the total if needed. Check for partial effects after an uncertain reply. See [docs/guidance-reference.md#ask_uncertain](guidance-reference.md#ask_uncertain).
  - Check the task grant first. If the launcher cannot grant writes, assign file-only reviews or votes to ag and route implementation and build/test work to a seat that can execute. Prompts and catch-up history go over stdin up to 1,000,000 bytes. ag uses argv if agy lacks stream-json input or if PEERHUB_AG_TRANSPORT=argv is set. The argv limits are 28,000 bytes on Windows and 120,000 on POSIX. Inlining a file still counts toward the limit. Split an oversized prompt, or start a new stream if catch-up history pushed it over. Use a new request ID for a changed prompt. For an ag argv limit, cc/cx can use stdin on a separate stream. Cross-check dense numeric image tables.
- Issue: #118, #140, #284, #287, #290, #300, #302, #309, #359, #391, #406, #512, #516, #536, #537

## API peers ca, oa and ga: text-only asks on API credits (`api-peers`)

- Keywords: ca, oa, ga, api, ant, openai, gemini, OPENAI_API_KEY, GEMINI_API_KEY, RESOURCE_EXHAUSTED, credits, credit, balance, stateless, truncated, incomplete, request_rejected, inline, vote, votes, text
- Symptom: A vote, text review or documentation check spends a subscription pool of cc, cx or ag although it needs no tools or files; or a ca/oa/ga ask is refused (request_rejected), ends truncated or incomplete, or does not see a file; or the credit balance of an API is wanted.
- Fix: Inline text with --query-file and choose --profile or --model. Use one ask per stream. For request_rejected, check the reported cause and correct the flags, model or stream. For truncated or incomplete output, inspect the reason and partial_response in ask --json output. Once the attempt is settled, use a new stream and request ID for a revised prompt, such as a shorter task or a smaller requested reply. For uncertainty, see peerhub explain writes-and-uncertain. See [docs/api-credits.md](api-credits.md) for API credits, credentials and outcomes.
- Issue: #378, #381, #384

## Ask basics: stream reuse, long asks, tiers, transport (`ask-basics`)

- Updated: 0.47.15
- Keywords: ask, basics, example, request-id, foreground, tiers, transport, blocks, image, images, pages, contact, sheet, hook, hooks, PEERHUB_PEER, PEERHUB_STREAM, SessionStart
- Symptom: A caller needs the reuse pattern, the tier choice, the long-ask behaviour or the transport options that the short guide states only as decisions.
- Fix: Use the same stream for follow-up turns in one task, with a new request ID per turn. Start a new stream for each new task or independent vote. Use --query-file for file prompts and --dry-run to preview the ask. For tier choice, see peerhub explain parallel-quota and peerhub profile show PROFILE. For long asks, see peerhub explain ask-timeouts. To have an ask send follow-ups you queue for its stream while it runs, pass --deliver-followups at launch (opt-in; one more turn only when something is queued). See [docs/commands.md#ask](commands.md#ask) for flags, transport and timeouts.
  - Image asks: one fresh stream per brief, at most 20 images, each output named after its image ID; a resumed image stream loses the image-to-output pairing (40/40 on the first brief, about 5/40 later). For bulk images, read numbered 3x3 contact sheets first. Peer processes get PEERHUB_PEER (cc, cx or ag) and PEERHUB_STREAM, so project hooks can skip lead-only output: `[ -n "$PEERHUB_PEER" ] && exit 0`.
- Issue: 0.25.0 plan D5, #513, #514, #681

## Ask receipts, outcomes, and profile measurements (`ask-metrics`)

- Updated: 0.30.0
- Keywords: receipt, outcome, class, profile stats, profile check, measurement, coverage, stream budget, query file
- Symptom: You want to compare profiles, mark an answer's outcome, or understand an ask receipt or a stream budget warning.
- Fix: Run peerhub profile stats --json for stored measurements. Record the task class with ask --class (or a batch row class) and compare like with like with profile stats --class C. Mark a reply when you discard it as unusable. An unused but sound reply is not marked. Use the receipt's mark if unusable: command (or outcome_command in ask --json). OK% (usable%, the same value in diag --plan) is an upper bound on usefulness and cannot establish correctness. See [docs/config-hierarchy.md#profile-measurements-and-stream-budgets](config-hierarchy.md#profile-measurements-and-stream-budgets).
- Issue: 0.25.0 plan M2; peer efficiency 2026-11-29

## Ask timeout policy by task class (`ask-timeouts`)

- Updated: 0.30.5
- Keywords: timeout, timeout-seconds, 600, implementer, review, writer, ask_uncertain, runtime_timeout, cc, cx
- Symptom: A long implementer or review ask ends as ask_uncertain (evidence runtime_timeout) with partial edits in the workspace.
- Fix: Use --class implement for a packaged total of 3600 seconds, or --class vote, review or plan for 1800 seconds. Lookup, other and unclassified asks default to 600 seconds, with at least 1800 seconds for a writable effort profile. Override the total with --timeout-seconds. The packaged silence limit is off. Use --dry-run to see the resolved policy and its sources. After losing the caller, check diag running in the same store and follow peerhub explain caller-timeout-claim-held. Inspect the workspace after an uncertain result. See [docs/commands.md#ask](commands.md#ask) and [docs/guidance-reference.md#ask_uncertain](guidance-reference.md#ask_uncertain).
- Issue: #350, #536, #573

## Shell batching on Windows (CRLF, last line) (`batch-shell-crlf`)

- Keywords: batch, shell, crlf, profile, newline, windows, read, job, ALL_DONE, dry-run, bash, heredoc, backslash, escaping
- Symptom: A shell loop passes a profile with a trailing carriage return, drops the final line, or prints ALL_DONE despite failures. A Windows Bash runner passed a doubled backslash through a quoted heredoc as a single backslash.
- Fix: Validate with `peerhub batch run tasks.json --batch-id ID --max-parallel 1 --dry-run`. Stage scripts that contain escapes in a file and use newline="\n" for Python text writes that require LF. See [docs/windows.md#job-lists](windows.md#job-lists) and [docs/windows.md#script-files-and-escapes](windows.md#script-files-and-escapes).
- Issue: #289 and Windows shell check, 2026-11-14

## Identify your session's running asks (`caller-ownership`)

- Updated: unreleased
- Keywords: caller, ownership, running, owner, session, PEERHUB_OWNER
- Symptom: A shared store shows running asks from several lead sessions.
- Fix: Generate one random PEERHUB_OWNER value unique to you as a lead and export it to every shell that runs PeerHub for the session. In PowerShell, run `$env:PEERHUB_OWNER = (python -c "import uuid; print(uuid.uuid4().hex)")`. In a POSIX shell, run `export PEERHUB_OWNER=$(python -c 'import uuid; print(uuid.uuid4().hex)')`. Keep the value for the entire session and reuse it after a restart to look up your earlier asks by prompt ID. Never share it or set it in a shell profile. Generate a new value for a separate caller identity. Set PEERHUB_LEAD to a readable label and use PEERHUB_BATCH_ID and PEERHUB_BATCH_TASK for batch work. `peerhub diag running` reports how the stored caller relates to the current reader. The first applicable rule wins. A difference in known hosts or PID namespaces takes precedence and means other. If both owner tokens are valid, equality means mine and a difference means other. Otherwise, two valid CLAUDE_CODE_SESSION_ID values are compared the same way. With insufficient evidence the result is unknown. Labels, paths, batch IDs and task IDs are descriptive. Mine includes asks started by this session and by processes it launched, including nested provider asks that inherit its identity. For other and unknown asks, only observe and report them. Never cancel them or reuse their streams.
- Issue: Monitor design record M10

## A cut-off reply usually means your tool timed out, not peerhub (`caller-timeout-claim-held`)

- Keywords: claim, claim_held, ask_claim_held, preamble, cut off, partial, timeout, timed out, background, request-id, replay, cx, long
- Symptom: An ask shows only a preamble ("I'll audit ..."), then the next ask on the same stream fails with ask_claim_held.
- Fix: In the same store, run peerhub diag running and peerhub diag health --stream ID --peer PEER. Wait while the ask is active. For a settled result, read it or rerun the identical command with the same request ID to replay without a new call. If execution is unresolved, follow peerhub explain writes-and-uncertain. Claim expiry alone does not prove writes have stopped. See [docs/guidance-reference.md#ask_claim_held](guidance-reference.md#ask_claim_held).
- Issue: #312

## cc and cx permissions, sandbox limits and long asks (`cc-allow-rules`)

- Aliases: `cx-sandbox-and-prompt-hygiene`, `concurrent-cc-lanes`
- Updated: 0.47.18
- Keywords: cc, claude, allow, rules, rule, allowlist, bash, permission, permissions, denied, denied_actions, model, fable, haiku, headless, prefix, exact, settings, cx, codex, windows, sandbox, unelevated, process, enumeration, AGENTS.md, file, query, forward, implementer, pytest, tmp_path, acl, basetemp, store, reader, orchestrator, checkpoint, receipts, runtime_error, silence, partial, concurrent, lanes, memory, reaper, supervisor, parent, shell
- Symptom: Headless cc denies a command or loses its parent shell, or a cx lane cannot read the store, run tmp_path tests or finish a long ask.
- Fix: For cc, check denied_actions for the exact command form the peer attempted. Models can wrap a command differently from the granted form. Editing Claude Code settings does not widen the grant: the PeerHub per-ask grant is the only Bash allow path, and read-only asks do not load user settings. Rephrase the ask to one plain granted command per call, or use a writable ask. See [docs/adapters/cc.md#headless-cc-peers-readtest-allow-rules](adapters/cc.md#headless-cc-peers-readtest-allow-rules).
  - For cx role-file asks and batches, name the authorized workspace reads and pytest node. Grant python -m pyright explicitly when needed. Use --web for read-only research. Report unavailable operations. See [docs/adapters/cli-options.md#named-options](adapters/cli-options.md#named-options).
  - Scratch: On Windows cx, owner-only tempfile directories can be inaccessible. If scratch is unavailable, report affected tmp_path nodes as NOT RUN for the lead. See [docs/adapters/cx.md#windows-sandbox-workflow](adapters/cx.md#windows-sandbox-workflow).
  - Shell and clone: Git Bash can fail to map shared memory in the sandbox. Use a .cmd entry that skips Bash. `git clone` can fail with exit 128 and `CreateFileMapping ... access denied`, even through a Python subprocess. Checks that need a clone (including installer drills and hooks) stay UNKNOWN in cx until run where cloning works (#547).
  - Store access: When cx sandbox lanes cannot open the peerhub store, reader asks must be launched by the orchestrator. Give the lane its task in the query file to avoid forwarding it as another ask.
  - Read-only cx reviews: Point `-w` at a Git-free export outside the active store and keep `--db` on the original store. Large checkouts can fail before launch with `read_only_baseline_partial`. Shared Git changes can cause `workspace_changed`. See [docs/permissions.md#read-only-reviews-of-a-checkout](permissions.md#read-only-reviews-of-a-checkout).
  - Writable cx resume on Windows: An ambiguous Codex home or dangling user config link leaves only the ask's `--add-dir` entries in the resume override (`config_roots_unread`). A dangling project config link gives the same fallback with `project_roots_skipped`. See [docs/adapters/cx.md](adapters/cx.md).
  - Long asks: Use checkpoint receipts and a silence timeout. A runtime_error can leave partial edits. Size memory-heavy lanes from the load line in peerhub diag --plan --all. Supervise long jobs with as few checks as the tool's time limits allow. Unelevated Windows process and task enumeration can report UNKNOWN. If the supervisor is reaped, check peerhub diag running and inspect receipts and partial effects before starting new work.
- Issue: #285, #286, #288, #303, #352, #391, #547, #1131, #1259; downstream lessons 2026-11-30

## Collaboration playbook: task classes, briefs and independent review (`collaboration`)

- Aliases: `playbook`, `multi-ai`, `review-protocol`
- Updated: 0.47.14
- Keywords: consult, consultation, health, heavy, collaboration, playbook, readiness, gate, role, roles, brief, briefs, review, vote, votes, safety, edge, family, packet, patch, integrator, done, recount, experience, feedback, class, route, routing, sync, tier, expect-paths, outcome
- Symptom: Several AIs work on one project and briefs, reviews or handoffs cost more tokens or rounds than the work.
- Fix: Record the task class with --class and use the tier floors in [docs/collaboration.md#route-by-task-class](collaboration.md#route-by-task-class). Use a new stream for each independent vote. For votes and short reviews, use an inline packet by putting the prompt and evidence directly in the ask. Use a pack for lookups and plans, a separate worktree with a brief card and --expect-paths for implementation. Sync only if the brief lacks acceptance tests. For PR gates and releases, see [CONTRIBUTING.md#releasing](../CONTRIBUTING.md#releasing). Use one opt-in top-tier seat only when the usual stage tier falls short on hard analysis, design or review. Mark a reply when you discard it as unusable. An unused but sound reply is not marked. Run the command after `mark if unusable:` in the receipt. Usable% (OK% in profile stats) is an upper bound on usefulness and cannot establish correctness.
  - Consult in one command with `peerhub batch run --prompt-file F --to <peer>:<profile> --batch-id ID --max-parallel n` (repeat `--to`). Before resuming a lane, read diag health --stream ID. A HEAVY resume is refused unless --allow-heavy.
  - Use [docs/collaboration.md#briefs-that-cost-little](collaboration.md#briefs-that-cost-little) for briefs. Writable implementers reply inline using [docs/roles/implementer.md#hand-back](roles/implementer.md#hand-back). Reviewers use [docs/roles/reviewer.md](roles/reviewer.md) for the frame, round limit and diff checks.
- Issue: #518; peer efficiency 2026-11-29; owner decision 2026-12-02; 0.47.13 cycle

## Repeated Windows Codex sandbox startup failures (`cx-sandbox-start`)

- Updated: 0.47.24
- Keywords: codex, windows, sandbox, 1909, 1326, orchestrator helper, worker exit
- Symptom: Codex 0.180.0 can finish a turn and exit 0 after repeated sandbox startup failures.
- Fix: Check cx_sandbox_start_failed and follow error.next before sending another ask. For Win32 1909, wait for the configured lockout interval or 10 minutes if unknown. Check for another elevated Codex home and inspect the workspace before resubmitting writable work. A held stream requires a new stream ID. A verified read-only ask leaves its stream available and keeps its partial reply in full JSON. The 1909, 1326 and setup helper lines were confirmed in session records and the 0.180.0 source, not in a live stream. See [docs/adapters/cx.md#repeated-windows-sandbox-startup-failures](adapters/cx.md#repeated-windows-sandbox-startup-failures).
- Issue: #1433

## Discovery and inspection commands (`discovery-commands`)

- Updated: 0.47.14
- Keywords: discovery, inspection, commands, diag, model, models, slugs, sessions, facts, needs_recheck
- Symptom: Which read-only commands show quota, pools, sessions, accounts and models, and how to recheck a facts drift alert.
- Fix: Use `peerhub diag --plan` for routing and `peerhub diag quota` for pool readings. `PICK` prints canonical IDs such as `cx.effort`. To request Codex deepthink, pass `--profile cx.effort --effort high` to `ask`. `peerhub diag --json` summarizes streams. Add `--all` for the full stream list. See `peerhub session list`, `peerhub account list`, `peerhub profile list`, `peerhub explain lessons` and [docs/commands.md](commands.md).
  - For a6 facts drift, see `peerhub explain monitor-states`. Rerun `peerhub diag --plan` after updating facts.
- Issue: 0.25.0 plan D5; #1267

## CLI exit codes and error output (`exit-codes`)

- Updated: 0.47.16
- Keywords: exit, code, error, stderr, json
- Symptom: A command returned an exit code or error.
- Fix: Ask returns 0 for delivery, terminal replay or a clear dry run, 2 for syntax, invalid selectors or idempotency conflict, 3 for a compare-and-swap conflict, 1 for uncertainty or delivery failure, and 1 for an unregistered peer (peer_not_found). Delivery failure includes denied_empty and session_lost.
  - Batch run returns 0 for a valid dry run or all tasks completed, 1 for an invalid manifest or unsuccessful tasks. An error-free empty terminal reply exits 0 in ask and 1 in batch (UNVERIFIED).
  - Diag health, quota, readiness, running, --plan and integrity use 0 for OK, 4 for a storage/read fault, 5 for an unavailable store, and 6 for an unsupported schema version. A missing --observation-db beside a healthy main store gives health 4 (PARTIAL) and quota 5 (UNAVAILABLE). Diag permissions exits 0 on OK or 4 on WARN.
  - Update --check returns 0; update --plan returns 0 when ready, 1 for possible active asks, and 4/5/6 for an unreadable/missing/incompatible store.
  - Explain exits 0 on match, 2 for an invalid topic or profile, 1 for invalid profile TOML.
  - Monitor snapshot/watch use 0 on success, 1 on agy token-use stop or failed final refresh. Observation refresh returns 0 for OK, else 1. Store errors use diag codes.
  - Outside ask, an unknown stream, peer or ask ID returns 1 and a locked store 4 (storage_busy).
  - Bad arguments exit 2. Coded errors go to stderr as [code] message; next: ... With --json, ask and manifest errors can carry code and message on stdout. See peerhub explain CODE.
- Issue: #446

## Independent review votes (`independent-peer-votes`)

- Aliases: `review-recipe`, `batch-review-and-verify`, `review-loop`, `review-scores-to-100`
- Updated: 0.47.14
- Keywords: peer, vote, votes, author, independent, unanimity, review, self-vote, batch, responses, verdict, fresh, consequential, review-loop, review-scores-to-100, loop, score, round, brief, materiality, contract, narrow, defects, deduction, unverified, suite, targeted, ports, WinError, worktree, cross-family, final, tag, gitlink, findings, mechanical, sweep, draft, verify, script
- Symptom: You need an independent review on a fixed diff.
- Fix: Run an independent review in a fresh session. Choose a different model family when available. Assign a reviewer who did not author the change, with a Git-free export or an inline packet and read-only permissions. Use a new stream: --fresh on a used stream can still include up to 100 earlier records (24 KB).
  - Reply within 1.5 KB using [docs/roles/reviewer.md#scoring-review](roles/reviewer.md#scoring-review). Classify findings as SAFETY, PRE-EXISTING or EDGE and report unrun checks as NOT RUN. See [docs/collaboration.md#reviews-and-votes](collaboration.md#reviews-and-votes).
  - Routine code and docs PRs need CI only. Also require one independent review at PR time for release tooling, safety or data-loss paths. Resolve open SAFETY findings before merge.
  - Independent review happens only at PR time. Require a passing `python -m tools.cli_snapshot --check` and read only changed golden CLI outputs. Automated shipped-artifact checks run in publish.yml. See [CONTRIBUTING.md#releasing](../CONTRIBUTING.md#releasing).
  - Batch multiple votes with `peerhub batch run --prompt-file F --to <peer1>:<profile1> --to <peer2>:<profile2> --batch-id ID --max-parallel n --responses --class vote`. There is no `vote` command. Use a manifest for different prompts or file-backed reviews. Set each vote row's `class` to `vote`. Set each reviewer's workspace to its own Git-free export and omit `writable`. For inline votes, use a private empty folder.
- Issue: #297, #298, #345, #366, 0.25.0 plan D6; downstream lessons 2026-11-30; owner decision 2026-12-02

## Installed vs checkout mismatch (`installed-vs-checkout`)

- Keywords: python, pip, installed, checkout, mismatch, PYTHONPATH, version, source, module
- Symptom: The pip-installed peerhub command behaves differently from the current checkout.
- Fix: Run python -m peerhub from the checkout (or set PYTHONPATH to it), or install that checkout with python -m pip install -e . using the same Python environment.
- Issue: #117

## Keep peer instructions, memory and quota spend small (`instruction-diet`)

- Updated: 0.47.14
- Keywords: instruction, diet, memory, quota, observation, refresh, snapshot, profile, ladder, pytest, launcher, allow, headless, cc, tokens, global, workspace, votes, deepthink
- Symptom: Every peer ask re-reads a large memory index or instruction file, a per-turn observation refresh burns quota, or 60-word votes run on the heaviest profile.
- Fix: Read peerhub diag --plan once per turn. Refresh and reread if a launch depends on stale quota, using peerhub observation refresh --peers PEER. Keep peer memory and instructions small and workspace-scoped. Keep global rules generic. See [docs/collaboration.md#route-by-task-class](collaboration.md#route-by-task-class) for tier floors.
- Issue: #337

## invalid_arguments CLI input (`invalid-arguments`)

- Keywords: invalid_arguments
- Symptom: The command arguments were rejected.
- Fix: Run peerhub COMMAND --help, correct the arguments and retry only if no execution began.
- Issue: none (lesson added in 0.24.0)

## Monitor layout, quota states and alerts (`monitor-states`)

- Aliases: `monitor-view`, `monitor-accounts`, `monitor-alerts`, `monitor-insuff`, `monitor-stale-window`, `monitor-probe-age`, `monitor-drift`, `plan-windows`, `cx-plan-windows`, `a1`, `a2`, `a3`, `a4`, `a5`, `a6`, `a8`
- Updated: 0.47.22
- Keywords: monitor, pace, low, fast, aged, cycles, tty, legend, quota, unknown, est, estimated, gone, overdue, orphan, view, order, rich, plain, glyph, glyphs, colour, color, colours, bar, pill, rule, rules, meter, palette, NO_COLOR, unicode, accounts, account, login, token, expiry, credits, display_plan, plan_changed, alerts, a1, a2, a3, a4, a5, a6, INSUFF, STALE, window, PROBE, age, DRIFT, cc, ag, cx, absent, not reported, plan, windows, cx-plan-windows, codex, claude, agy, pool, 5h, 7d, X-5H, X-7D, prolite, reported, incomplete
- Symptom: You want to interpret the terminal frame, account rows, quota readings or alerts.
- Fix: Use --expand for the full DB path and detail rows. PEERHUB_NO_LINKS disables OSC 8 and prints a copyable Guide: line when it fits. See [docs/monitor.md](monitor.md) for layout and refresh timing.
  - Pool states: ok enough | low >0-10% | fast >10% + threat (2+ samples) | out 0% | blocked parent pool out | aged stale | reset passed | n/a plan no longer reports it (diag quota may keep an older value) | ? unknown. A reset short window shows `reset · refresh pending`. Check age before using LEFT or PACE. For aged or reset readings or a failed probe, follow [docs/monitor.md#pools](monitor.md#pools). Use `peerhub diag --plan --all` for n/a pools. For pace advice and shared-pool limits, see `peerhub explain parallel-quota`.
  - Read ACCOUNTS in --expand or JSON capacity.accounts for the plan, login and token expiry. See [docs/monitor.md#accounts](monitor.md#accounts).
  - For gone, orphaned and overdue asks, see [docs/monitor.md#running](monitor.md#running). Alert meanings are in [docs/monitor.md#alerts](monitor.md#alerts).
  - a1 Ask ended badly.
  - a2 Ask is gone, orphaned or overdue.
  - a3 Quota pool is exhausted.
  - a4 Reserved.
  - a5 Account is logged out or its token has expired or is expiring.
  - a6 A group read failed or model facts need a recheck. A drifted CLI shows as `FAMILY: version_drift INSTALLED != TESTED (event shape unverified)`; it clears when the installed version equals the packaged tested version. For facts drift, refresh packaged facts or upgrade PeerHub. See [docs/model-profiles/README.md#refresh-from-installed-clis](model-profiles/README.md#refresh-from-installed-clis).
  - a8 A family's asks ended with reply_complete=false in a spike (the newest 3 asks of a family within 30 minutes, or more than 30% of at least 3 asks in 15 minutes). Inspect with `peerhub result PROMPT_ID` or replay with `peerhub ask PEER --stream STREAM --request-id REQUEST_ID --json` in the original scope. The replay shows only diagnostics and does not re-execute. Withheld text stays hidden. If the family also shows version_drift, the CLI's event shape may have changed.
- Issue: #310, #311, #328, #329, #376, #378, #412, #414, #422, #1278

## Orchestrator self-check: environment, permissions and lead-session token cost (`orchestrator-check`)

- Aliases: `lead-check`, `orchestrator-env`, `token-check`
- Updated: 0.47.21
- Keywords: orchestrator, lead, check, environment, settings, token, tokens, context, compact, compaction, output, cap, diff, MCP, skills, permissions, polling, background, brief, session, quota, efficiency
- Symptom: A lead session spends time and tokens on repeated calls, large context or output, polling, permission prompts or quota surprises.
- Fix: Run once per lead session and after upgrades. Reduce extra calls first, then context and output. Check managed, user, project, local, launch and environment layers. Treat unresolved layers and keys absent from your version's schema or help as unknown. Leave managed settings to the owner.
  - Settings: CC bashOutputMaxChars: default 30000 characters (range 4000–128000; checked 2026-12-03). Successful Bash and PowerShell output uses an inline preview and a saved file above the cap. Confirm this key in your CLI version.
    CC bashEditDiffEnabled: advisory. Controls terminal edit diffs. Check: Compare the modified-file note and hook payload in auto mode with the override unset.
    CC autoCompactWindow: unverified, do not set. Candidate compaction window. Check: Verify units and trigger for your CLI version.
    CX tool_output_token_limit: unverified, do not set. Candidate tool-output limit. Check: Confirm key, units and covered tool output in the CLI's schema or help and a before/after run.
    AG AGY_CLI_AUTO_COMPACT_OVERRIDE: unverified, do not set. Candidate compaction override. Check: Confirm the environment key and trigger in a before/after run.
  - Workspace settings, lead wait and /clear procedure: https://github.com/greatgc-flow/peerhub/issues/574
  - Handoff: carry forward the task, grants, relevant commit and receipt IDs, and unresolved effects.
  - Permissions: peerhub diag permissions checks peers.
  - Briefs: name role, grant, legal tools, symbols and ranges, tests and reply format. For writable asks use one --expect-paths per glob. Choose a class from peerhub ask --help. Keep stdout and stderr apart.
  - Sessions and quota: Use fresh streams for independent reviews and check peerhub diag health --stream ID before resuming the same objective. Defer exhausted pools and reconcile uncertainty before retry. See peerhub explain parallel-quota and peerhub explain collaboration.
  - Claude Code subagents: one started without a model runs on the lead's model, unless its agent definition or a configured default names another. Name a model on every delegation.
- Issue: owner request 2026-12-03; #574

## Route eligible parallel work by lowest PACE (`parallel-quota`)

- Aliases: `quota-aware-peer-runs`, `multi-peer-quota-shaping`, `batch-and-load`, `stream-reuse-cost`, `lane-briefs`, `handoff`, `lane-rules`
- Updated: 0.47.18
- Keywords: parallel, lane, lanes, brief, handoff, quota, pace, pools, batch, loop, distribute, minimal, ram, free, memory, slots, load, diag, plan, resource, resources, 429, reset, stream, pool, flash, workers, capacity, suite, cx, ag, cc, consolidated, draft, timer, sleep, concurrency, balance, cancel, manifest, cost, side-effects, reuse, resume, session, context, tokens, vote
- Symptom: You need to size a parallel wave, a shared pool is close to exhaustion, or a peer returns HTTP 429.
- Fix: Read peerhub diag --plan once per turn, and again after a refresh. Among profiles that qualify for the task and workspace policy, use the lowest 7D PACE within the same freshness tier, with no fixed peer order. A child uses its weekly parent's PACE and waits if the parent is unknown. PACE is even-burn remaining minus actual remaining, in percentage points. Negative PACE means slower use than even burn. Spread work across eligible pools, including distinct pools of one peer. Size the wave from HOST and RUN, including active asks from other sessions, and run one heavy local job (full test suite, build) at a time per host. For per-pool in-flight counts and thresholds, use the load line in peerhub diag --plan --all. Validate with peerhub batch run tasks.json --batch-id ID --max-parallel n --dry-run. Validation makes no provider calls. Execution spends quota.
  - `STATE fast` with `DO rest` advises against new launches. Running asks continue. For a confirmed parent and current measured readings, effective LEFT is `min(own, parent)`. Read `limited by` in `diag quota` or `monitor`. For example, F-7D at 40% with C-7D at 22% has 22% effective LEFT, and both `cc.deepthink` and `cc.fable` spend C-7D. `reset_credits=0` in `diag quota` counts spare window restarts, not quota left.
  - Refresh and reread if a launch depends on stale quota: run `peerhub observation refresh --peers PEER` and reread the plan. Pass your launcher's ceiling as `--max-pace-pp N` (expiry: `--pace-until TIME`). PICK chooses by value within the first family; see [docs/commands.md#diagnostics-and-observation](commands.md#diagnostics-and-observation). To wait in a script: refresh the peer, then read `peerhub diag --plan --json --monitor summary --peer PEER --max-pace-pp PEER=N` (without `--peer`, other peers are picked with no ceiling). Launch if `pick` is not null. Else sleep until `next.not_before` when it is there (at least 60 s), else 5 minutes, each with a random delay, and repeat from the refresh up to your retry limit. Profiles that share a pool add no quota. Defer exhausted pools, reconcile uncertain work before retrying, and use spare quota near reset for needed review or preparation. See [docs/batch.md#parallel-work-over-the-least-quota](batch.md#parallel-work-over-the-least-quota) for load thresholds and wave sizing.
  - Use `peerhub profile show PROFILE` for the resolved model and pools. Verify mappings with measured evidence before editing configuration. See [docs/model-profiles/README.md](model-profiles/README.md).
  - Keep shared rules in `AGENTS.md`. cx loads it, Claude Code can import it from `CLAUDE.md` when instruction loading permits, and `GEMINI.md` directs writable ag to it in a trusted `-w`. Writable cc uses `--setting-sources user`, and enabled `cc.disable_claude_mds` suppresses `CLAUDE.md`. Read-only ag uses `inheritCustomizations: false`. Supply batch `role_file` or name the role in the brief and include its file in the export or worktree. Give lanes disjoint files and topic-slug IDs. Supervise delayed jobs. For stream reuse, see `peerhub explain ask-basics`.
- Issue: #288, #297, #298, #299, #340, #1278, 0.25.0 plan D5, owner decisions 2026-11-22 and 2026-11-25

## Peer sub-agents inside one ask (`peer-subagents`)

- Keywords: subagent, subagents, sub-agent, sub-agents, Agent, spawn_agent, invoke_subagent, multi_agent, fan-out, loop
- Symptom: A large task could run as parallel helpers inside one peer ask, or a prompt expects /loop-style persistence inside an ask.
- Fix: Supported CLI peers can delegate within one ask. cc uses the Agent tool; cx uses spawn_agent when the prompt names that tool explicitly and features.multi_agent is enabled; ag uses invoke_subagent. There is no /loop-style persistence inside an ask. The ask ends with the peer's reply. Sub-agents spend the same peer quota. Give each a disjoint task and ask for one merged final report.
- Issue: #361

## Report an issue (`report-issues`)

- Updated: 0.28.4
- Keywords: report, issue, issues, github, bug
- Symptom: Something behaves wrongly and the problem should be filed without leaking secrets.
- Fix: Check for an existing report. Include peerhub --version, the OS, the exact command, the outcome or exit code, and any workaround. Use neutral examples and redact shared-store paths, stream names, labels and prompt or reply text. See [CONTRIBUTING.md#reporting-issues-and-requesting-features](../CONTRIBUTING.md#reporting-issues-and-requesting-features).
  - Something worth sharing (a surprise that cost an ask, a workaround, a measured choice): use the Experience report template. Accepted reports become lessons marked with their release, which peerhub explain lessons --since shows after an upgrade.
- Issue: 0.25.0 plan D5; #518

## Setup and onboarding: first steps, peer prerequisites and tool permissions (`setup`)

- Aliases: `onboarding`, `first-use`, `peer-permissions`
- Updated: 0.30.5
- Keywords: onboarding, first, start, setup, install, installation, prerequisites, requirements, needs, missing, executable, not, found, tool, cli, claude, codex, agy, ant, sign-in, signed, login, PATH, version, OPENAI_API_KEY, GEMINI_API_KEY, key, official, page, link, permissions, permission, allow, deny, sandbox, network, trustedWorkspaces, settings, since, upgrade
- Symptom: An AI starts with PeerHub in a workspace, or an ask ends failed_not_started with 'claude executable not found' (or codex, agy, ant), 'set OPENAI_API_KEY' or 'set GEMINI_API_KEY'.
- Fix: Start with peerhub guide, then run peerhub diag permissions ([docs/permissions.md](permissions.md)). Run peerhub diag --plan once a store exists. Run peerhub explain collaboration before delegating; a lead session also runs peerhub explain orchestrator-check once. After upgrading, run peerhub explain lessons --since <old version>.
  - For prerequisites and a first ask, see [README.md#install](../README.md#install). Keep keys off the command line.
- Issue: #385, #518

## Store selection, upgrade and restore hazards (`store-and-upgrade`)

- Updated: 0.47.21
- Keywords: store, upgrade, backup, core.db, schema, restore, dev-builds, fenced
- Symptom: Which database an ask uses, what to do before a PeerHub upgrade or restore, and why an old version cannot open a new store.
- Fix: Run `peerhub update --plan` for a manual upgrade. Wait if it reports a live lease in the selected store or a potentially running local ask. Back up the store before upgrading and reopen clients after restoring. After upgrading, follow the plan's last steps: peerhub diag permissions --json (apply each fix to your settings source, then the live file, then rerun the peer's check) and peerhub explain lessons --since <old version>. After an upgrade the lane sandbox write roots can change, so probe one write from a lane before the next wave. A release can retire a profile: run `peerhub profile show PROFILE` for each one your scripts name. See [docs/windows.md#upgrade](windows.md#upgrade) and [docs/config-hierarchy.md#store](config-hierarchy.md#store). Old store copies: the backup command that `peerhub update --plan` prints writes a full copy of the store database beside it (`.pre-update-<UTC time>.bak`). PeerHub does not delete these copies, so they add up across upgrades. Delete old ones after the new version has been used cleanly.
  - The release flow counts and skips lease-active asks verified to belong to another installation. It defers on host asks, unknown ownership, unreadable processes, incomplete lease reports or failed process scans. Use the flow's blocker report as the upgrade gate. See [docs/release-workflow.md](release-workflow.md).
- Issue: 0.25.0 plan D5; #123; #518; #520; #1272; downstream lessons 2026-11-30

## store_missing database selection (`store-missing`)

- Keywords: store_missing
- Symptom: The selected database does not exist.
- Fix: Use --db PATH or PEERHUB_DB to name the intended store, or run from the main checkout. To initialize a new store, use peerhub --db PATH peer register --peer local --name local. See [docs/config-hierarchy.md#store](config-hierarchy.md#store).
- Issue: none (lesson added in 0.24.0)

## Reply withheld: the provider CLI emitted unknown event types (`unknown-event-types`)

- Updated: unreleased
- Keywords: unknown_event_types, reply_complete, withheld, event, drift, version_drift
- Symptom: An ask ended delivered with reply_complete=false and unknown_event_types names (item:NAME is an item type, phase:NAME is a reply phase) in the ask result JSON or `peerhub monitor open ID --json`.
- Fix: An unsupported event, item or phase can prevent PeerHub from verifying the reply. Codex `item:sub_agent_activity` does so only when the turn has no nonblank final reply. Check `peerhub profile check` for version drift. To capture the new event shape, use `python -m tools.event_shape_probe --yes --peer PEER`.
  When the original ask used --fresh, `peerhub ask PEER --stream STREAM --request-id REQUEST_ID --fresh --json` is a replay without re-execution in the original scope. Match the original execution options. The replay shows only diagnostics for an incomplete reply, and withheld text stays hidden.
- Issue: #1154

## Writes, uncertain results and secrets (`writes-and-uncertain`)

- Updated: 0.30.0
- Keywords: writes, uncertain, pending_earlier_record, secrets, blind-retry, partial, edits, claims
- Symptom: A result is uncertain, a pending_earlier_record blocks a retry, or it is unclear which peers enforce read-only and what PeerHub stores.
- Fix: Stop using the stream after a timeout, uncertain empty reply or pending_earlier_record. In the same store, check peerhub diag running and peerhub diag health --stream ID --peer PEER. Inspect the working tree for partial edits. Keep secrets out of stored prompts. See [docs/guidance-reference.md#ask_uncertain](guidance-reference.md#ask_uncertain) and [docs/adapters/peer-cli-reference.md#sandbox-and-event-limits](adapters/peer-cli-reference.md#sandbox-and-event-limits).
  - Settled reply: Run `peerhub result ID --full` with its prompt or reply ID. Reuse the same request ID only when the recovery guidance permits replay.
  - Stranded ask: When health offers an abandon preview, run `peerhub monitor abandon --stream ID --ask PROMPT_ID`. Confirm process cleanup and inspect the preview before applying closure.
  - Stopped stream: If health offers a downstream stream, use `peerhub ask PEER "new prompt" --downstream-of OLD --stream OLD~N --fresh --request-id NEW_ID` with the suggested child ID and a revised brief based on inspected effects.
- Issue: 0.25.0 plan D5; #140, #325
