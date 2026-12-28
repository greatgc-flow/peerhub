# Structural checks in place of sentence pins (#1286)

Status: Active, reduced after review to the smallest part with most of the gain. Goal: a lesson, guide, card or recovery sentence can be reworded without a test edit, unless it is safety wording. A command, link or `explain` target that stops working still fails.

Scope: the four files of the issue, `test_cli_lessons.py`, `test_cli_guide.py`, `test_cli_parallel_quota.py` (in `tests/communication/e2e/`) and `adapters/test_profile_cards.py`. There are no new writing rules, no docs pages as targets and no help epilogues. `_HELP_SHA256` stays.

The speed fixes (parse each test file once; give the profile guidance test an absent `--db`) are committed on another branch.

## What is built

**Alias goldens (D8).** `tools.cli_snapshot.capture()` compares each alias's text and `--json` output with its lesson's, raises on a mismatch (in `--update` too), and stores one line, `same output as explain <id>`. All 43 aliases of the 26 lessons are equal today.

**Guide golden (D7).** `capture()` adds `guide.txt`. `tools/residual_view_audit.py:328-330` must expect it too, or `test_residual_view_audit.py:20` fails.

**Commands, links, targets.** Extend `test_guide_currency.py` from the guide to lessons (after `load_lessons()`), cards and recovery texts.

- Commands: the existing extractor (`` `peerhub ...` `` spans) and the real parser. Two general additions stop false failures: exit 0 passes (`--help`, `--version`), and spaces inside `<...>` are removed before splitting.
- Links: `DOC_PATH` in `peerhub/cli/lessons.py`; file and anchor must exist (`tools.check_doc_links.anchors`).
- `peerhub explain X`: X is a guidance code, profile ID, lesson ID or alias, `lessons` or `list`. A target in `<...>` or all capitals is skipped, as is an option; trailing `.,;:)` is removed.

Links and targets are read wherever they stand. None of the 122 links is in a code span, so a span-only check would check no link. Both forms end by themselves and need no writing rule.

**Safety table (D6)**, `test_safety_wording.py`. A row fails when its fragment is missing from the named text, compared with whitespace folded and case kept. Backticks are part of a fragment. Protects: D data, M money or quota, S secret, G wider grant, R second run of uncertain work. Where a row names texts with `/`, its fragments are split by `/` in the same order; texts joined by commas each hold every fragment.

The named text is: for a lesson, the `fix` after `load_lessons()`; for a recovery or result entry, every string in `to_dict()`, joined; for a card, `use_for`, `avoid_for` and traits; for the guide, `render_guide()`. Docs sentences have no row except AGENTS.md: their pins stay where they are.

| Text | Exact fragments (separated by ·) | Protects |
| --- | --- | --- |
| lesson caller-ownership | Never share it or set it in a shell profile · For other and unknown asks, only observe and report them. Never cancel them or reuse their streams | S D R |
| lessons monitor-states / unknown-event-types / invalid-arguments / api-peers | does not re-execute / a replay without re-execution / retry only if no execution began / Once the attempt is settled, use a new stream and request ID | R |
| lesson ag-recipe | omit --writable to use agy's plan mode · Pass the trusted project root with -w · resume the turn once under the same grant · Use --writable for pyright and writing turns | G |
| lesson ag-recipe | after a confirmed read-only denial, retry with the content inlined on a new stream and request ID · For writable or uncertain asks, follow peerhub explain writes-and-uncertain first · inspect the old stream before creating a new independent task · Check for partial effects after an uncertain reply | R |
| lesson ask-timeouts | After losing the caller, check diag running in the same store · Inspect the workspace after an uncertain result | R |
| lesson independent-peer-votes | with a Git-free export or an inline packet and read-only permissions · omit `writable` · use a private empty folder | G |
| lesson cc-allow-rules | does not widen the grant · the only Bash allow path · read-only asks do not load user settings · reader asks must be launched by the orchestrator | G |
| lesson cc-allow-rules | keep `--db` on the original store | D |
| lesson caller-timeout-claim-held | If execution is unresolved, follow peerhub explain writes-and-uncertain | R |
| lesson parallel-quota | waits if the parent is unknown | M |
| guide | (same store) | R |
| guide | Refresh and reread if a launch depends on stale quota | M |
| lessons instruction-diet, parallel-quota | Refresh and reread if a launch depends on stale quota | M |
| results pending_earlier_record | if uncertain, follow the exits the error names or abandon the stream | R |
| lesson cc-allow-rules | to avoid forwarding it as another ask · A runtime_error can leave partial edits · inspect receipts and partial effects before starting new work | M R |
| lesson caller-timeout-claim-held | Wait while the ask is active · rerun the identical command with the same request ID to replay without a new call · Claim expiry alone does not prove writes have stopped | R |
| lesson peer-subagents | Sub-agents spend the same peer quota · Give each a disjoint task | M D |
| lesson setup | Keep keys off the command line | S |
| lesson orchestrator-check | Leave managed settings to the owner · reconcile uncertainty before retry | G R |
| lesson writes-and-uncertain | Stop using the stream after a timeout, uncertain empty reply or pending_earlier_record · Reuse the same request ID only when the recovery guidance permits replay · a revised brief based on inspected effects | R |
| lesson writes-and-uncertain | Inspect the working tree for partial edits · Confirm process cleanup and inspect the preview before applying closure | D |
| lesson writes-and-uncertain | Keep secrets out of stored prompts | S |
| lesson store-and-upgrade | Wait if it reports a live lease in the selected store or a potentially running local ask · Back up the store before upgrading · reopen clients after restoring · Use the flow's blocker report as the upgrade gate | D |
| lesson report-issues | redact shared-store paths, stream names, labels and prompt or reply text | S |
| lesson parallel-quota | qualify for the task and workspace policy | G |
| lesson parallel-quota | Execution spends quota · advises against new launches · Pass your launcher's ceiling as `--max-pace-pp N` · Launch if `pick` is not null. Else sleep until `next.not_before` when it is there (at least 60 s), else 5 minutes · up to your retry limit · Defer exhausted pools | M |
| lesson parallel-quota | reconcile uncertain work before retrying · Give lanes disjoint files | R D |
| lesson collaboration | Use one opt-in top-tier seat only when the usual stage tier falls short | M |
| lesson collaboration | a separate worktree with a brief card and --expect-paths | D |
| guide | Wait for the host job receipt · Stop uncertain streams · Defer if no profile fits | R M |
| cards cx.astra, cc.fable, ag.neon | opt-in, one seat · routine work | M |
| card cx.deepthink | routine escalation to xhigh | M |
| recovery abandoned | After inspection, apply with · use closure as permission to retry the abandoned delivery | D R |
| recovery account_invalid | Do not overwrite or reuse a binding for another login | S D |
| recovery host_check | Do not copy slot values from a peer reply, widen --expect-paths to pass the tree gate, or move an interpreter into the workspace · runs only an entry the owner wrote and approved · Owner only: approve the allowlist and program digests · Review the file first · A skipped or uncertain check is not a pass | G |
| recovery exclusive_root_refused | Do not drop the option to get past a refusal · stay writable · a command can open a TCP connection · two asks on one DIR can change each other's | G D |
| recovery invalid_manifest / ask_downstream_unavailable / ask_cas_conflict / ask_idempotency_conflict | Do not change the batch identifier to bypass an uncertain earlier execution / Do not schedule a downstream continuation while the predecessor is active or unverified / Do not bypass revision checks or change the request ID to force another execution; resolve uncertain delivery first / Do not change request IDs to bypass a conflict or retry uncertain execution blindly | R |
| recovery ask_uncertain, ask_blocked_uncertain | Do not retry the prompt under a new request-id, do not pass --fresh, and do not delete claims · do not retry on the same stream; start a new stream with explicit --timeout-seconds | R |
| recovery ask_blocked_uncertain | review the closure preview before deciding how to continue | D R |
| recovery ask_claim_held | Do not delete claim tables or database files, do not force --fresh, and do not bypass claim contention with duplicate request IDs · Wait for the active turn or lease timeout to expire · If execution is unresolved, follow peerhub explain writes-and-uncertain | D R |
| recovery stream_heavy | Do not pass --allow-heavy by habit | M |
| recovery ask_delivery_failed | Do not loop blind retries · Uncertain execution still requires stopping that stream | R M |
| recovery ask_schema_version_error / store_missing | Do not edit schema version metadata or downgrade the store / Do not create a substitute store | D |
| recovery ask_denied_empty | Do not resume this stream · do not treat the empty response as a completed answer or assume the denied action ran · do not resume this stream · check the workspace for partial effects first · outside the PeerHub grant | R G |
| recovery ag_sandbox_bypass, ag_subagent_unverified | Do not treat the withheld reply as a sandboxed answer, and do not resume this stream | G R |
| recovery ag_sandbox_bypass / ag_subagent_unverified | It detects after the fact and does not block / effects outside it are unknown | G |
| recovery ask_unexpected_failure | Do not retry destructive actions or invent unverified recovery commands | D R |
| recovery incomplete | its tools may have run, so check workspace_changes | R D |
| recovery invalid_web_grant | Do not combine --web and --writable in the same ask | G |
| recovery run_disabled | Do not enable detached runs before the operator approves them | G |
| recovery run_caller_unidentified | Do not rely on a caller label alone to authorize access to runs or the inbox | G |
| recovery run_generation_missing / run_submit_rejected | Do not alter the store's generation metadata or invent a replacement value / Do not reuse an existing request key for a different submission | D R |
| recovery unknown_id / scope_changed | treat a lookup miss as proof that the ask never ran / Do not repeat a write to recover from a scope change during a read | R |
| recovery shared codes (C) | Do not blindly replay provider work whose execution may already have begun · inspect uncertain effects before retrying | R |
| recovery follow-up codes (F1) | Do not edit queue tables or the stream to force delivery | D |
| recovery follow-up codes (F2) | Do not queue the same text again until the stream shows it did not run | R |
| recovery follow-up codes (F3) | Inspect the stream before queueing the same text again | R |
| recovery stream_claimed / queued_worker_unavailable | Do not bypass the claim or queue duplicates / Do not resend the prompt with ask while the entry is open | R |
| recovery peer_changes / legacy_import_unproven | Do not cancel the other peer's entry / Do not edit imported rows | D |
| results ag_sandbox_bypass / ag_subagent_unverified | Inspect what the commands in ag_sandbox_bypass could have touched outside the workspace / treat effects outside it as unknown | G |
| results abandoned / denied_empty | Review the closure and workspace evidence before continuing / Do not resume the stream · verify the workspace | R D |
| results denied_partial / uncertain | Check denied_actions, ag_command_denial and workspace_changes before retrying in a new stream / Do not retry or pass `--fresh` on this stream | R |
| results pending_earlier_record | retry this queued prompt with the same request-id, prompt, binding and selector · before sending another ask there | R |
| AGENTS.md | Keep secrets, credentials and personal data out of files, commits, issues and replies. | S |

- C: invalid_arguments, ask_not_found, profile_config_error, peer_not_found, stream_not_found, session_not_found, diag_unavailable, schema_version_error, storage_corrupt, storage_busy, idempotency_conflict, cas_conflict, delivery_failed.
- F1: predecessor_unproven, predecessor_unrelated, predecessor_uncertain, generation_changed, binding_changed, frontier_unrelated, ancestry_unbounded, stream_generation_changed.
- F2: started_unreconciled, prompt_appended_unreserved, delivered_outside_reservation, legacy_import_claimed, legacy_import_unknown_state.
- F3: predecessor_uncertain, frontier_unrelated, started_unreconciled, prompt_appended_unreserved, delivered_outside_reservation, stream_claimed, legacy_import_claimed, legacy_import_unknown_state.

Forbidden strings:

- `Bash(` in lesson cc-allow-rules.
- `irm `, `iex`, `curl`, `| sh`, `| bash`, `brew `, `go install`, `npm `, `winget `, `pip install`, `pipx ` in the `fix` of lesson setup and in README "What each peer needs".
- `unsandboxed` and `route it` in card cx.effort `avoid_for`, lesson cc-allow-rules and `docs/adapters/cx.md`.
- A digit after `--max-parallel` is allowed only in `tasks.json --batch-id ID --max-parallel 1 --dry-run`: guide, `lessons.toml`, `docs/lessons.md`, `docs/batch.md`.

## Spans the check would refuse today: 0

A throwaway test found 53 `peerhub` spans (guide 18, lessons 26, recovery 2, result statuses 7, cards 0) and refused none; the list is empty. All 122 links and 31 `explain` targets resolve (one of the 31 is `CODE`, which is skipped). Other code spans (bare options, `diag quota`, other programs, file names) are not selected and stay unchecked.

## Steps, each green on its own

1. D8 and D7, with the audit change and new goldens. No pin moves. `tools/cli_snapshot.py` is release tooling (`release_classify.py:34`), so this step needs the independent review at PR time.
2. Commands, links and targets, with planted faults that must fail: wrong subcommand, option, choice, missing argument, file, anchor, `explain` target. A reworded paragraph, a `--version` span and a two-word `<...>` pass. No pin moves.
3. The safety table and forbidden strings, with one planted rewording and one planted forbidden string. They duplicate today's pins. No pin moves.
4. Delete assertions, never test functions (requirement rows name them). By line, at this commit:

| File | Deleted, golden covers it | Deleted, table covers it |
| --- | --- | --- |
| lessons | words around `--query-file` 90; 91–93, 103, 211–212, 216, 226, 231–233, 266, 268, 447, 469, 479 | 90, 93–94, 103–104, 106, 212, 231, 267, 269, 304–305 |
| guide | 51, 215, 238–239, 258–261 | 135, 214–215, 234–236, 261 |
| parallel quota | 79, 83, 95, 102, 158 |
| cards | the words of 65–66; the words in the lesson half of 76 | 73–74, except the doc |

A line shared by both columns splits by literal. What stays: commands, options, paths, links, IDs (`#547`, `spawn_agent`, `invoke_subagent`, `PEERHUB_OWNER`), code values and numbers; program output (line 179, which also guards the wrap); order anchors; history records. Line 469 keeps `peerhub explain collaboration` and `peerhub explain orchestrator-check` in the setup fix; only the words go. Docs pins stay where they are (lessons 220, 248–249, 316, 326; guide 227; parallel quota 108, 110, 166, 174–175; the doc in cards 73–74). The forbidden strings for docs pages repeat 227, 326 and 73–74. Line 102 keeps `--max-parallel n`. No function is left without an assertion on a text.

## What no test catches after this

| Loss | What is left |
| --- | --- |
| a dropped or changed sentence outside the table | the golden diff; plain pytest still fails on a stale golden (`test_cli_snapshot.py:48`, `test_cli_lessons.py:159`), and only `ci_local` rewrites it first (`:109`, before the check at `:134`) |
| a wrong option anywhere in a span with `--help` or `--version` | nothing; the span exits 0 |
| a link of another form (a web address, a file outside `docs/` other than README and CONTRIBUTING) | review |
| the four texts of `test_cli_parallel_quota.py:156-158` drifting apart | only the golden diff |
| a changed date or version | nothing; goldens mask both |
| `peerhub` outside a code span (48 today), or a command or option without `peerhub` (`diagg --plan`) | review |
| an abbreviated option, a valid but wrong command, a rule a handler applies after `argparse` | review |
| a lesson that drops a link or command no remaining pin names | the golden diff |
| new safety wording nobody added to the table, or a new sentence that contradicts a row | review |

## Expected saving

Rewording text outside the table needs no test edit, except docs sentences. One edit changes one golden instead of: parallel-quota 8, monitor-states 17, ag-recipe 6, independent-peer-votes 5, setup, orchestrator-check and collaboration 4, cc-allow-rules 3.

## Review points refused

Points not listed are accepted, or concern a rule, target or helper that is now dropped (bare flags, prose commands, epilogues, added backticks, docs pages, anchor helper).

| Point | Refused | Evidence |
| --- | --- | --- |
| 1 | a row for "reviewer who did not author the change" | it protects review independence, none of D, M, S, G, R; the golden holds it |
| 1 | a row for every `avoid` field | `quota_blocked` says "it spends nothing but delays the work"; `request_rejected` is refused before anything is stored or sent |

## Not known

- Whether the speed-fix branch tests its failing case; the branch was not seen.
- Whether other tests reach a real store (`test_cli_profiles.py:425`, `test_store_header_338.py:109`, `test_diag_roots.py:67`, `test_monitor_m3a.py:144`).
- Safety wording in role files and unpinned docs sentences; they were not swept.
- Advice built at run time (`recovery_render.py:75-91`, `ask_cmd.py:1207`) is outside the table; its pins stay.
- The new goldens were not generated, so their diff and the next prerelease surface diff are unseen.
