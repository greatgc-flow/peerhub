# Peer efficiency: audit and design to the edge of TDD

Status: **ACTIVE**. Slices A-C ship in 0.29.0; what was left is decided in [0.29.0 remaining work](remaining-0.29-2026-11-29.md). The maintainer asked on 2026-11-29:

> 「현재 우리 작업환경도 점검하고 관련해서 peerhub를 설치해서 사용하는 ai가 피어들과 토큰/쿼터를 효율적으로 사용하면서
> 최대의 효과를 낼 수 있는 방안 (스크립트/지침? 등) 에 대해서 현황점검과 함께 개선안 도출. 잔여작업과 함께 TDD직전까지
> 분석설계 상세화 해줘」

This record carries the audit, the improvement plan, the release slices with their requirement rows and pinning tests,
and the remaining work. The sync protocol and session health are designed in
[sync before work](sync-before-work-2026-11-29.md). This record corrects that document's session cost signal (section
3.4) and orders all the work.

## 1. Audit method

- **Store.** The shared store, read-only: 3,145 deliveries with usage from 2026-11-15 to 2026-11-29, across every
  project that uses it. Script: a read-only query over `bridge_deliveries.result_json`. Another project's stream names
  are not reproduced here.
- **Measurements.** `peerhub profile stats`, `peerhub diag --plan`, `peerhub profile list`.
- **Guidance read at start.** The workspace and repository rule files, `peerhub guide` and `peerhub explain lessons`.
- **The lead's own workflow** in this session: three multi-peer consultations, counted by tool calls.
- **A downstream project's measured harness**, as described in the sync design.

Normalization: cx reports cached input as part of `input_tokens`; ag reports it separately (prompt = input + cached); cc
adds its cache read and write counters.

## 2. Findings

### F1. Cost sits in a few very large asks

| Peer | Asks | Prompt tokens | Cached | Median per ask | p90 per ask | Asks ≥1M | Their share of prompt tokens |
|---|---|---|---|---|---|---|---|
| ag | 1,183 | 477M | 88% | 18k | 923k | 114 | 88% |
| cx | 1,462 | 14,980M | 97% | 1.69M | 11.8M | 847 | 99% |

A peer CLI's per-ask prompt total sums every model call of the turn (#502). A large ask is therefore a long tool loop:
the peer explores, and every call resends the context. The cheap asks are inline packets and short votes (the ag median
is 18k). **The lever is fewer tool calls per turn**, through packets, packs and narrower tasks, not fewer turns.

### F2. Profiles differ by more than ten times; one card contradicts its measurement

From `profile stats` (the mix of tasks differs between profiles, so this is not yet a fair comparison):

| Profile | Input per ask | Output per ask | p50 wall |
|---|---|---|---|
| cx.deepthink | 6M | 27k | 14m34s |
| cx.effort | 3M | 15k | 7m39s |
| cx.astra | 1M | 6k | 2m39s |
| cx.standard | 118k | 1k | 11s |
| ag.effort | 964k | 25k | 2m28s |
| former Argon seat | 183k | 3k | 23s |
| ag.standard | 26k | 0.7k | 11s |

The downstream benchmark ran the same tasks on several profiles:

- cx.astra and cx.effort used the same input (123k and 124k) with equal accuracy.
- Neon Medium and the former Neon High seat spent 25k and 9k of hidden output on short votes for no gain.

The ag.effort card still says "cheap drafts and cross-reviews, content inlined". It is the most used ag profile (1,385
asks) and averages 964k input and 25k output per ask.

### F3. Almost every session is one turn

Of 2,829 sessions, 2,683 (95%) had one turn. Resumed turns are 11% of cx asks and 3% of ag asks. One session reached 35
turns. History growth matters on a few long streams. **The common cost is the orientation inside a single fresh turn.**

### F4. The effect side of measurement is empty

| Signal | Rows | Consequence |
|---|---|---|
| `bridge_ask_outcomes` (accepted, rejected, retried) | 3 | first-pass success cannot be measured |
| `bridge_ask_pool_deltas` (quota per ask) | 0 | pool cost per accepted ask cannot be measured; concurrent asks on one pool always overlap, so no interval qualifies |
| cc token coverage (`TOK%`) | 11-15% | cc cost unknown (cc peers are not dispatched here) |

The ask receipt does not show how to mark an outcome, so nobody does.

### F5. Per-call context is not recorded

0 of 3,338 deliveries carry `last_input_tokens` or `context_pct`. Session size (H1 in the sync design) therefore has no
signal today. The existing stream budget counts resumed turns (default 12) and deliberately ignores per-ask prompt
totals (#502, R-stream-budget-turns).

### F6. The lead pays for its own orchestration

One consultation took six tool calls:

1. read the plan;
2. write the packet;
3. write the manifest;
4. dry run;
5. run in the background;
6. read the replies.

This session did it three times. The cost is small per consultation (about 1-2k lead tokens). It repeats in every
session, and each time the lead has to remember the manifest format.

### F7. The start-up guidance is small; the routing advice is scattered

| What the lead reads at start | Size |
|---|---|
| workspace AGENTS.md | 5.2 KB |
| repository AGENTS.md | 3.1 KB |
| NOW.md | 1.6 KB |
| `peerhub guide` | 1.6 KB |
| lessons index | 1.5 KB |

About 13 KB in all, which is fine. But "which tier, seat, delivery and stream policy for this kind of task" is spread over
`parallel-quota`, `collaboration`, `ask-basics`, the profile cards and the workspace rules. No single table answers it.

### F8. Quota at audit time

Every cx and ag pool is at rest (forecast exhaustion before reset). cc is on hold and not dispatched here. Any plan must
work with pools that are often at rest. That favours cheap T0 and T1 forms and measurement that costs no quota.

## 3. Improvement plan

The levers are split by where the cost or the loss arises. They do not overlap.

| Lever | Finding | Improvement | Form |
|---|---|---|---|
| L1 Orientation | F1, F3 | brief card and pack caps; inline packets for T0 reviews; a tool-call hint in the brief | guidance |
| L2 Seat choice | F2 | a task-class routing table; the ag.effort card corrected; stats per task class | guidance, small code |
| L3 Rework | F4 | the sync protocol (tiers T0-T3); `--expect-paths` scope check | guidance, code |
| L4 Session health | F3, F5 | per-call context capture; a health line; keep the resumed-turn budget until context is measured | code |
| L5 Effect measurement | F4 | an outcome hint in the receipt; outcomes recorded by the lead for T2 and T3; pool cost estimated in aggregate | small code, guidance |
| L6 Lead orchestration | F6 | a one-command consultation, `batch run --prompt-file F --to PEER[:PROFILE]...` | small code |
| L7 Guidance | F7 | one efficiency table in the `collaboration` lesson and `docs/collaboration.md`, no new top-level topic | guidance |

### 3.1 L1 Orientation

- The brief card (GOAL, STATE, DONE-WHEN, GRANT, MUST-CITE, PROBE, CONTEXT) from the sync design, with these caps:
  pack ≤8 KB, packet ≤12 KB, brief ≤16 KB.
- T0 reviews go inline. A read-only review gets the diff or the full file in the prompt and "READ-ONLY. No tools; answer
  in chat." The measured cost is 11-30k, against 1M+ for an exploring review.
- A tool-call hint: "Answer from the context below; open at most N files; say UNVERIFIABLE where it is not enough." The
  CLIs have no hard limit on tool calls, so this is guidance and its effect is measured (section 6).

### 3.2 L2 Seat choice

The routing table goes into the `collaboration` lesson and the docs:

| Task class | Tier | Seat (first choice → when unavailable) | Delivery | Stream |
|---|---|---|---|---|
| vote, short review | T0 | ag.standard, cx.standard | inline packet | fresh one-shot |
| hard review, design opinion | T0 | cx.effort, ag.deepthink | inline packet or repository | fresh one-shot |
| lookup, plan, analysis | T1 | cx.astra → cx.standard (mechanical) | pack, tool-call hint | one stream per task |
| implement | T2 | cx.astra → cx.effort | brief card, pack, worktree | one stream per task, resume follow-ups |
| release, owner data | T3 | T2, plus a cross-family review of the diff | brief card | as T2 |

- cx.deepthink and ag.effort are not first choices for any class until a per-class measurement shows a gain.
- The ag.effort card changes to "long drafts; not for short votes (measured 25k hidden output)". The card limits are
  `avoid_for` ≤80 characters and up to three traits of ≤40 characters each.
- `--class` records the task class on ask and batch rows, so `profile stats --class C` compares profiles on the same
  kind of work. This removes the task-mix confound in F2.

### 3.3 L3 Rework

- The sync protocol and its tiers come from the sync design. P0 is guidance. `ask --sync` (P2) waits for the matched
  comparison.
- **`--expect-paths GLOB` (repeatable) on writable asks.** After the turn, files in `workspace_changes` that match no
  glob are reported as `scope_breach` (JSON, plus one stderr line).
  - The sandbox already confines writes to the `-w` and `--add-dir` roots, so this check covers the finer, per-task file
    scope.
  - It needs no sync and works today for every writable ask.

### 3.4 L4 Session health (correction to the sync design)

The sync design's resume-or-restart rule compared prompt totals. That repeats the #502 mistake: a resumed turn's prompt
total is the context multiplied by the number of model calls, so it measures how much the peer explored, not how much
the session carries. The corrected signals are:

| Axis | Signal to use | Status |
|---|---|---|
| H1 Size | **per-call context**: the input of the last model call of the turn (`last_input_tokens`) and the model's window | not recorded (F5); capture is P1a |
| H2 Cost | carried context compared with a fresh start's first-call context; whether the cache has likely expired | needs H1 |
| H3 Freshness | HEAD and files changed since the session's last turn | needs the HEAD stored at the end of each turn |
| H4 Integrity | taint, binding change, denials, partial output | recorded |
| H5 Continuity | the last receipt, bounded catch-up | recorded |

Rule once H1 exists: resume while the carried context is less than about three times a fresh start's first-call context
for that peer and profile, measured from the store. Otherwise hand off and start fresh. Until H1 exists, the resumed-turn
budget (12) stays the guard.

### 3.5 L5 Effect measurement

- The receipt and the `--json` output gain the outcome command: `outcome: peerhub outcome <id> accepted|rejected|retried`.
- The lead marks every T2 and T3 work turn: one command, after DONE-WHEN.
- Pool cost per ask stays unknown while asks overlap. Instead, `profile stats` can estimate pool points per million
  prompt tokens per profile, from days on which that pool's burn and token counts are both known. It is labelled as an
  estimate. This is a later slice (E2), after the outcome data exists.

### 3.6 L6 One-command consultation

```text
peerhub batch run --prompt-file review.md --to cx:cx.effort --to ag:ag.deepthink --batch-id ID --responses
```

This builds the manifest in memory: one fresh, read-only task per `--to`, each with a private empty workspace unless
`--workspace` is given. It removes the manifest and dry-run steps, so a consultation takes three tool calls instead of
six. A manifest file stays the way to send different prompts or writable tasks.

### 3.7 L7 Guidance

- One efficiency table: the routing table in 3.2, the tiers and the stream rule. It goes into the `collaboration` lesson
  (cap: the lesson `fix` limits) and into `docs/collaboration.md` (full).
- `peerhub guide` stays within 1600 bytes. Its existing pointer to `collaboration` is enough; no new topic.
- The workspace AGENTS.md (this environment) gains two lines:
  - mark outcomes for T2 and T3;
  - use the one-command consultation.

## 4. Release slices, requirements and pinning tests

Each slice is one PR and one release. The requirement rows below are drafts for `docs/requirements.md`. The test names
are the tests to write first.

### Slice A: guidance (no code), next release

| Row | Requirement | Pinning test (to write first) |
|---|---|---|
| R-efficiency-table | The `collaboration` lesson names a tier, seat, delivery and stream policy for each task class (vote, review, lookup, implement, release) and stays within the lesson limits. | `tests/communication/e2e/test_cli_lessons.py::test_collaboration_lesson_routes_every_task_class` |
| R-sync-template-doc | `docs/collaboration.md` carries the brief card, the SYNC template (T1 inline form and T2 form), the handoff template and the tier table. | `tests/communication/package/test_collaboration_doc.py::test_collaboration_doc_has_brief_sync_handoff_and_tiers` |
| R-ag-effort-card | The ag.effort card names long drafts and avoids short votes, within the card limits. | `tests/communication/unit/test_profile_cards.py::test_ag_effort_card_avoids_short_votes` |

Co-change: the CHANGELOG, `docs/requirements.md`, the lessons `updated` field, and NOW.md.

### Slice B: measurement

| Row | Requirement | Pinning test |
|---|---|---|
| R-ask-class | `ask --class C` and the batch row field `class` accept vote, review, lookup, plan, implement or other, record `task_class` in the prompt metadata, and reject other values before spawning. | `tests/communication/e2e/test_ask_class.py::test_class_is_recorded_and_unknown_class_fails_before_spawn` |
| R-stats-class | `profile stats --class C` counts only asks with that class; JSON carries `class`. | `tests/communication/e2e/test_ask_metrics.py::test_profile_stats_filters_by_task_class` |
| R-outcome-hint | The text receipt and `ask --json` carry the outcome command for the ask's record id. | `tests/communication/e2e/test_ask_metrics.py::test_receipt_and_json_carry_the_outcome_command` |
| R-call-context | When a provider reports per-call usage, the delivery records the last call's input as `last_input_tokens` (and `context_window` when known); otherwise both stay null, never a prompt total. | `tests/communication/unit/test_session_telemetry.py::test_last_call_input_is_recorded_and_prompt_totals_are_not` |

B4 (R-call-context) starts with a spike. Before the test is written, record from real cx and ag JSON events whether a
per-call or last-call usage figure exists.

### Slice C: guards

| Row | Requirement | Pinning test |
|---|---|---|
| R-expect-paths | `ask --writable --expect-paths GLOB...` reports each changed file matching no glob as `scope_breach` in JSON and one stderr line; without the option nothing changes; a replay reports `unavailable`. | `tests/communication/e2e/test_expect_paths.py::test_changes_outside_expected_paths_are_reported_as_scope_breach` |
| R-stream-health | `diag health --stream ID --json` gives a `health` verdict (`OK`, `HEAVY`, `DRIFTED`, `TAINTED`, `UNKNOWN`) with reasons and an action; HEAVY uses resumed turns until per-call context exists; DRIFTED compares the current HEAD with the HEAD stored after the last turn. | `tests/communication/e2e/test_stream_health.py::test_health_verdicts_from_turns_taint_and_head_drift` |
| R-batch-to | `batch run --prompt-file F --to PEER[:PROFILE]` (repeatable) runs one fresh read-only task per target in its own empty workspace; it cannot be combined with a manifest; `--dry-run` shows the generated tasks. | `tests/communication/e2e/test_batch_to.py::test_prompt_file_and_targets_build_read_only_fresh_tasks` |

Co-change for every new option:

- regenerate the CLI inventory and add effect proofs (`cli_extension_effects`);
- update `docs/commands.md`, `docs/batch.md` and the guide if it is touched;
- update the architecture gate registrations for any new module.

### Slice D: sync (after the pilot)

`ask --sync` as specified in the sync design, section 8 P2. It starts only if the matched comparison passes. Its rows
will be drafted from that result.

### Slice E: analytics (after Slice B data exists)

- E1: per-class profile comparison in docs, refreshed from the stats.
- E2: an aggregate pool-cost estimate per profile, labelled as an estimate.

## 5. Order and why

1. **A (guidance).** It costs no quota and acts on the largest cost (F1, F3) through routing and packets. Its effect can
   be measured once B exists.
2. **B (measurement).** Without outcomes, classes and per-call context, no later change can show an effect. B1-B3 are
   small; B4 waits for its spike.
3. **C (guards).** C1 and C3 pay for themselves now. C2 is useful with turns and drift today, and becomes complete when
   B4 lands.
4. **D (sync).** Only after the pilot passes.
5. **E (analytics).** After two weeks of B data.

## 6. Measurement plan

| Question | How | Quota |
|---|---|---|
| Do packets and the tool-call hint cut orientation? | compare the input per ask of T0 and T1 asks before and after Slice A, using `--class` | none (store) |
| Which seat per class? | `profile stats --class` over two weeks | none |
| Does sync beat the downstream gate? | the matched pilot in the sync design, section 9 | about 1-3 points per pool, after reset |
| How much does session health save? | after B4: resumed turns whose carried context passed the rule, and the input they spent | none |
| Is the lead's orchestration cheaper? | tool calls per consultation before and after C3 | none |

## 7. Risks

- **Routing advice goes stale as models change.** Each table row cites a stats query, and `profile check` already flags
  measurements older than 30 days.
- **Guidance is ignored.** The checks that matter (`--expect-paths`, health verdicts, outcome hints) are in the tool,
  not only in prose.
- **Per-call context may not be exposed by every CLI.** B4 records null rather than a wrong number, and HEAVY keeps
  using turns.
- **Shared-store numbers mix projects.** The audit reports totals only, and per-class stats start clean with B1.

## 8. Remaining work, in one queue

| Item | State | Next step |
|---|---|---|
| Sync design round-2 review | round 1: cx.astra 58, the former Carbon seat 74, fixes folded in | review again with this record after the pools reset; release bar mean ≥80 |
| Slice A | designed here | implement when approved; it needs no peer quota beyond the review |
| Downstream pilot (sync against the gate) | planned | after reset; the downstream project runs it, this repository supplies the templates |
| Session health retro | blocked on per-call context (F5) | B4 spike |
| #504 agy refusal field | waiting for a real refusal sample | keep open |
| #515 stage 2 (per-peer change attribution) | deferred | after C1, which reuses the same data |
| #516 denied-command display and command probe | deferred | after Slice C |
| #506 activity export | draft branch | until the receiving side exists |
| Downstream project upgrade to 0.28.5 and its permission files | handed over | that project's own session |

## 9. Roles and rules (cross-checked)

The maintainer asked on 2026-11-29: 「각 롤 별로 알아야 되는 내용이 다를 수 있을것 같고 사용자 요청사항들 중 공통, 롤별
적용해야할 사항이 다른것 같은데 이부분에 대해서도 MECE하게 교차검토 해줘」.

The lead drafted the split below. cx.astra and the former Carbon seat cross-checked it independently (fresh one-shot asks, inline
packet), and their corrections are folded in.

### 9.1 Axes

- **Role**, defined by write authority. The three roles do not overlap for one assignment, and an assignment selects
  exactly one:
  - **Lead**: orchestrates, talks to the owner, is the only Git writer, merges and releases.
  - **Implementer**: edits and tests in its own worktree.
  - **Reviewer**: read-only. It covers review, vote, design consult, and fact-finding or verification by command.
- **Scope**: common (every AI), role, family (tool limits of cx or ag), and domain (one repository's invariants).
- **Place**: where each role actually reads its rules, given that cx auto-reads its repository's AGENTS.md files and ag
  reads only the files a brief names.

### 9.2 Matrix

| Scope | Rules |
|---|---|
| Common | English in files, issues, prompts, peer replies and reports (Korean only in the lead's replies to the owner); no secrets, owner email, personal data or other projects' names in files or replies; literal paths, never `rm -rf` with globs or `$(...)`; report permission or classifier denials, never work around them; peers make no Git writes; work only inside the given workspace; do only the task and propose extras in the report |
| Lead | Korean replies to the owner; dispatch and quota (no cc peers, `diag --plan`, pace, balance, background runs); value against cost, "prefer not building"; brief = role + task, facts from command output, scope decided before dispatch, the role file named (ag: every file listed); release bar (mean ≥80), batch releases, every CLI output eyeballed; owner words recorded as requirement rows (owner rows frozen without approval); session close |
| Implementer | worktree only; no commit, push or NOW.md; a fix ships with its regression test; a durable behaviour adds a requirement row and its pinning test; never change an owner row (propose instead); one CHANGELOG line; report: files, tests and results, pinned tests edited, tests NOT RUN |
| Reviewer | read-only; a frozen item; gates: AGREE or OBJECT with one negative test, SAFETY versus EDGE, one round; scoring: deductions tied to concrete defects, materiality; design consult: the requested output format; fact-finding: cite command output |
| Family | cx: read-only shell commands and targeted pytest, no Git writes, no network, `tmp_path` tests reported NOT RUN; ag: file reader under `-w` only, pytest as the only shell command, plan mode when read-only |
| Domain (this repository) | monitor compact equals expand, no hardcoding (one named source), facts not decisions; `diag --plan` is the AI view; the owner rows in `owner_requirements.json` |

Corrections taken from the cross-check:

- English also covers peer replies and gate answers, which is the downstream E40 failure.
- The monitor rule is a domain rule, not a role rule.
- Implementers also need "do only the task", as a guard against gold-plating.
- Fact-finding runs belong to the Reviewer role; no fourth role is added.
- The lane obligations (worktree, CHANGELOG, report format, NOW.md) are listed explicitly.

### 9.3 Gaps and decisions

| Gap | Decision | Why |
|---|---|---|
| G2 lead-only rules in the workspace AGENTS.md, which a peer reads when run with `-w` at the workspace | **fix first**: move them to the workspace CLAUDE.md (read only by the lead); AGENTS.md keeps routing and the common rules | an observed failure mode (E40) |
| G3 the repository lane rules lack the common rules | **fix first**: a self-contained common section at the top of the repository AGENTS.md | public-file leaks and denial handling must not depend on the entry path |
| G1 no reviewer role file; the protocol is retyped in every brief | **fix**: `docs/roles/reviewer.md` (gate, scoring, consult, fact-finding sections) and `docs/roles/implementer.md`; the repository AGENTS.md keeps an index | fewer brief tokens and no protocol drift; cx does not auto-read role files, so a reviewer does not load implementer duties |
| G4 family rules in two files (lead capabilities and peer limits) | **do not merge** | different readers; merging adds tokens for both |
| G5 role-file templates shipped by PeerHub | **defer** until a second repository uses the layout | avoids template drift |

Risk (both reviewers): a brief that names a stale role path, or omits the file list for ag, silently drops the contract. A
test checks that every path in the role index exists. The brief names the role file, and for ag the common section too.

### 9.4 Added to Slice A

| Row | Requirement | Pinning test |
|---|---|---|
| R-role-files | The repository AGENTS.md has a common section and an index of role files; every indexed file exists and stays under 3 KB; the reviewer file has gate, scoring, consult and fact-finding sections. | `tests/communication/package/test_role_files.py::test_role_index_paths_exist_and_reviewer_sections_are_present` |

The workspace split (G2) changes the owner's workspace files, not a repository. It is done with a dated backup and
reported, after approval.
