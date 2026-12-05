# 0.29.0 remaining work: inventory, decisions and detailed design

Status: **ACTIVE** for 0.29.0. It closes the queue left by [peer efficiency](peer-efficiency-2026-11-29.md) and
[sync before work](../history/design/sync-before-work-2026-11-29.md) for this release. Requirement rows go to `docs/requirements.md`
with their pinning tests, written first (TDD).

The maintainer asked on 2026-11-29: 「미완 사항들 다각도로 MECE하게 TDD직전까지 분석 설계 상세화 및 문서화 후 TDD진행 및
배포 완료」 and 「sync쪽도 권장안으로 진행해줘」. The recommended sync path is section 8 of the sync design: guards that
need no sync first (P1), `ask --sync` (P2) only after the matched pilot.

## 1. Inventory (MECE)

Every open item is classified by **what blocks it**. The four classes do not overlap, and together they cover every open
issue, open pull request, deferred design row and release-review finding as of 2026-11-29. An item that waits on
several things goes to its nearest blocker, in the order B1, B2, B3.

| Class | Meaning | Decision for 0.29.0 |
|---|---|---|
| B0 nothing | the facts and the code to build it exist in this repository | build now (section 2) |
| B1 evidence | a provider sample that does not exist yet | keep open; name the sample |
| B2 another party | a downstream project or another repository must act first | keep open; supply what this repository owes |
| B3 decision | deliberately deferred until a trigger | keep deferred; restate the trigger |

| Item | Source | Class | Decision |
|---|---|---|---|
| One-command consultation `batch run --prompt-file --to` | #523, L6 | B0 | D1 |
| Stream health verdict in `diag health --stream` | #522, sync P1, C2 | B0 | D2 |
| Refuse a resume of a HEAVY session before dispatch (`--allow-heavy`) | sync P1, round-1 review ("the budget only warned after the fact") | B0 | D3 |
| Per-call context for ag (`last_input_tokens`) | #524, F5 | B0 for ag: the agy stream reports per-step usage (fixtures `tests/communication/fixtures/telemetry/agy-stream-json-*.ndjson`) | D4 |
| Per-call context for cx | #524 | B1: codex `exec --json` reports turn totals only (`turn.completed`; stored usage has no per-call figure) | stays null; #524 stays open for cx |
| Release-review leftovers (cx.astra 72, the former Argon seat 91) | the 0.29.0 review | B0 | D5 |
| Sync design round-2 review | #525 item 2 | B0 (needs peer quota) | the review of this record covers it (section 6) |
| Sync matched pilot | #525 item 1, sync section 9 | done 2026-11-30 | no gain over the gate (sync section 9, Result) |
| `ask --sync` (P2) | #525 item 3 | closed by the pilot result | not built |
| Scope check against the grant roots (sync P1) | sync section 8 | none left: the sandbox confines writes to the `-w` and `--add-dir` roots, and `--expect-paths` checks files inside them | nothing to build |
| A health line in every ask receipt (sync section 5) | sync section 5 | cut (below) | `diag health --stream` only |
| agy refusal reason field | #504 | B1 (a versioned, redacted refusal sample) | keep open |
| Per-peer change attribution (#515 stage 2) | NOW item 2 | B1 (a pinned cx `exec --json` sample) | keep in NOW |
| Denied-command display, ag command probe (#516 follow-ups) | NOW item 2 | B1 (a redacted agy transcript sample) | keep in NOW |
| Activity export | #506 | B2 (the Engram receiver) | draft stays |
| cc telemetry `output_incomplete` rows | NOW item 4 | B3 (cc is not dispatched) | deferred |
| Monitor `--json` size and PARTIAL exit | #497 item 5 | B3 (a concrete consumer) | deferred |
| Watch keyboard controls | #488 item 4 | B3 (interactive TUI backlog) | deferred |
| Role-file templates shipped by PeerHub | G5 | B3 (a second repository uses the layout) | deferred |
| Analytics E1/E2 (per-class comparison, pool-cost estimate) | Slice E | B3 (two weeks of `--class` data) | deferred |
| Engram and VerySimpleGuide adopt NOW.md and lane rules | NOW item 6 | B3 (one accurate release) | deferred |

Cut, not deferred (they do not pay for themselves now):

- a `COLD` verdict: it needs per-peer cache lifetimes ([cache TTL backlog](../STATUS.md#deferred-backlog-start-triggers));
- a `diag --plan` line counting unhealthy streams: `diag --plan` is read every turn, and a scan of all streams costs
  more than the line saves; `diag health --stream` answers it for the stream at hand;
- the cost-weighted resume rule (H2): with per-call context only for ag, the turn budget stays the one guard;
- showing ag context on the monitor: the monitor keeps its one validated source (cc); the fact is in `diag health`;
- `--workspace` for `batch run --to`: a task that needs repository files uses a manifest;
- a health line in every ask receipt: it costs every caller every turn; the AI asks `diag health --stream` before a
  resume, and D3 refuses the one case that must not pass;
- a file list taken from the free-text PLAN of a SYNC: the post-check uses the grant roots and `--expect-paths`.

## 2. Detailed design (build now)

### D1. One-command consultation (#523)

```text
peerhub batch run --prompt-file review.md --to cx:cx.astra --to ag:ag.neon --batch-id ID --max-parallel n
                  [--class C] [--timeout-seconds S] [--dry-run] [--responses] [--json]
```

- The manifest argument becomes optional. Exactly one form is used: a manifest, or `--prompt-file` with at least one
  `--to`. Mixing them, `--to` without `--prompt-file`, or `--prompt-file` without `--to` fails before any call.
  `--class` and `--timeout-seconds` belong to the `--to` form; a manifest row carries its own.
- `--to PEER[:PROFILE]`: one task per target. The task ID is the profile when given, else the peer. A repeated task ID
  fails (one seat per target).
- The tasks go through the same row validation as a manifest (one validator): read-only, `class`, `timeout_s`,
  profile checks, API peers need a profile.
- Workspace: each task gets a private empty directory `<store dir>/work/batch/<batch-id>/<task-id>`, created when
  missing. Distinct directories pass the overlap check although ag counts as a writer. The resolved path must stay
  exactly the expected path inside the store (no `.`/`..`, no link on the way); an existing non-empty folder fails.
  Otherwise the batch fails before creating anything.
  A rerun of the same batch ID reuses the directories: its tasks replay by request ID, and a changed prompt or target
  conflicts with the stored request before any provider call. The tasks are read-only, so the directories stay empty.
- Prompt file: UTF-8, at most 1 MiB, relative to the current directory (the manifest rule, with the current directory
  as the base).

Edge cases: an unknown peer or profile fails like a manifest row; `--to cx:` (empty profile) fails; a batch ID outside
`[A-Za-z0-9._-]{1,64}` fails as today.

### D2. Stream health verdict (#522, sync P1)

`peerhub diag health --stream ID` (text and `--json`) gains a `health` object:

```json
{"verdict": "OK|HEAVY|DRIFTED|TAINTED|UNKNOWN", "reasons": ["..."], "action": "resume|delta|handoff+fresh|fresh|-",
 "facts": {"peer_id": "cx", "session_handle": "...", "generation": 2, "resumed_turns": 4, "turn_budget": 12,
           "context_tokens": null, "context_source": null, "head_at_last_turn": "...", "head_now": "..."}}
```

- The peer is `--peer P` when given, else the peer of the stream's latest delivery. Every fact comes from that peer's
  latest session generation on this stream, the one the ask's resume selector would consider: turns, taint, the HEAD
  and the context of that session's latest delivery (null when that delivery had no reading; an earlier reading is
  never shown as current). An API peer is stateless: `UNKNOWN`.
- `TAINTED`: the stream's latest session history row for that peer is `LOST` (the existing taint after an empty,
  uncertain or timed-out reply). Action `fresh`.
- `HEAVY`: `resumed_turns` (the session's `reuse_count`) is at or above the turn budget
  (`[stream_budget] resumed_turns`, default 12, read like `ask` reads it). Action `handoff+fresh`.
- `DRIFTED`: the workspace HEAD stored after the session's last turn differs from the workspace HEAD now. Action
  `delta` (send the change as a delta, or start fresh past a size the AI judges).
- `OK`: none of the above. Action `resume`.
- `UNKNOWN`: no session (no delivery, or an API peer, which is stateless). Action `-`.
- Verdict precedence: TAINTED, then HEAVY, then DRIFTED; `reasons` lists every condition that holds. The action is the
  strongest the reasons need: `handoff+fresh` when HEAVY holds (also when tainted), else `fresh` when tainted, else
  `delta` when drifted, else `resume`. The facts are given, the AI decides; only HEAVY is enforced (D3).
- HEAD capture: the prompt records where the ask ran (`ask_workspace`); after every CLI-peer turn whose workspace is
  inside a Git work tree, the delivery gets a `workspace_head` evidence row with the HEAD **after** the turn, so a lane
  that commits is not drifted by its own commit. HEAD is read from the repository files (loose ref, packed ref,
  worktree `gitdir`/`commondir`), so no process is started. The turn budget is read from `ask_workspace`, the same
  place the guard reads it. A missing HEAD on either side leaves `head_*` null and adds no reason.
- Text form: one line, `health: HEAVY (resumed 12/12) -> handoff+fresh`.

### D3. HEAVY guard before dispatch (sync P1)

- A non-fresh ask that would resume a session whose `reuse_count` is at or above the turn budget is refused before any
  provider call, with status `stream_heavy`, exit code of a refusal, and a hint that names the renewal path
  (`--fresh --stream NEW --query-file HANDOFF.md`) and the override.
- `--allow-heavy` overrides it once; the prompt metadata records `allow_heavy: true`. (Not `--resume-heavy`: a removed
  `--resume` option must stay absent from the help.)
- The warning after the turn that reaches the budget stays, so the lead learns before the next ask is refused.
- Unaffected: `--fresh`, batch tasks (always fresh), API peers (stateless), replays of a settled request.
- `--dry-run` reports the refusal the same way and spends nothing.
- Breaking for automation that resumes past the budget. It is called out in the CHANGELOG; the budget is configurable.

### D4. ag per-call context (#524)

- The agy stream's `step_update` events carry per-step `usage` on finished steps (the parser keeps only finished
  steps). The last finished `agent_response` step is the last model call of the turn; when it has no usage, there is
  no reading (an earlier step's figure is never used). Its context is `input_tokens + cache_read_tokens`: in the
  recorded streams `total_tokens = input_tokens + output_tokens` (2269 + 6 = 2275 with 7001 cache reads), so cache
  reads are not part of `input_tokens`. A missing counter counts as zero; both missing: no reading.
- The ag adapter adds that figure to its flattened result; the telemetry projection passes it as a `context` candidate
  with tokens only; the receipt stores `last_input_tokens`, `context_window: null`, `context_pct: null`,
  `source: "ag.stream.last_call"`. Values outside `0 < n <= 100,000,000` are dropped.
- cc keeps its validated source; cx stays null. A prompt total is never stored as context.
- `diag health` reports it as `context_tokens` and `context_source`. The monitor is unchanged.

### D5. Release-review leftovers

| Finding | Decision |
|---|---|
| rename source outside `--expect-paths` not reported (cx, SAFETY) | fixed: both ends of a rename are checked |
| backslash globs never match Git paths (cx, ag) | fixed: globs are normalised to `/` |
| pasted `mark:` hint runs `accepted` as a pipeline (cx) | fixed: `<accepted\|rejected\|retried>` |
| batch `"class": null` accepted (cx) | fixed: an explicit null fails |
| `--json` hides the breach line (cx) | docs fixed: the stderr line is text mode; JSON carries `scope_breach` |
| more than five breaching files lose the count (ag) | fixed: `+N` |
| the outcome hint ignores an explicit `--db` (cx) | fix: the hint names `--db PATH` when the ask was given one |
| replay test checks only the record ID (cx, ag) | fix: assert no second launch, and a `--class` replay |
| `runtime=` asks keep options without a binding (ag) | no change: `runtime` is the in-process test seam, not a CLI path |

## 3. Requirement rows (drafts) and pinning tests

| Row | Requirement | Pinning test |
|---|---|---|
| R-batch-to | `batch run --prompt-file F --to PEER[:PROFILE]` (repeatable) runs one fresh read-only task per target in its own empty directory under the store; it cannot be combined with a manifest; `--dry-run` shows the generated tasks; a repeated target fails. | `tests/communication/e2e/test_batch_to.py::test_prompt_file_and_targets_build_read_only_fresh_tasks` |
| R-stream-health | `diag health --stream ID --json` gives `health` with a verdict (`OK`, `HEAVY`, `DRIFTED`, `TAINTED`, `UNKNOWN`), reasons, an action and the facts; HEAVY uses resumed turns against the turn budget; DRIFTED compares the HEAD stored after the last turn with the HEAD now. | `tests/communication/e2e/test_stream_health.py::test_health_verdicts_from_turns_taint_and_head_drift` |
| R-heavy-guard | A resume of a session at or above the turn budget is refused before any provider call (`stream_heavy`), unless `--allow-heavy`, which is recorded; fresh, batch and API asks are unaffected. | `tests/communication/e2e/test_stream_health.py::test_heavy_session_resume_is_refused_before_spawn_unless_overridden` |
| R-call-context | When a provider reports per-call usage (ag), the delivery records the last call's input as `last_input_tokens` with source `ag.stream.last_call`; cx stays null; a prompt total is never recorded as context. | `tests/communication/unit/test_session_telemetry.py::test_last_call_input_is_recorded_and_prompt_totals_are_not` |
| R-outcome-hint (amended) | The receipt ends with `mark: peerhub outcome <id> <accepted\|rejected\|retried>`, naming `--db PATH` when the ask was given one, and `ask --json` carries the same `outcome_command`. | `tests/communication/e2e/test_ask_class.py::test_receipt_and_json_carry_the_outcome_command` |

Co-change for each: `docs/commands.md`, `docs/batch.md` (D1), the CLI inventory and effect proofs, the guidance entry
and outcome-code docs (D3), lessons (`collaboration`: the consultation command; the health line), CHANGELOG, NOW.md.

## 4. TDD order

1. D5 tests (small, isolated), then the fixes.
2. D4: adapter flattening and receipt tests from the existing agy fixtures.
3. D2: HEAD capture, then the verdict tests (turns, taint, drift, unknown).
4. D3: the guard test on the same fixtures as D2.
5. D1: dry-run and execution tests with a fake runner.
6. Full suite (`-n 6`), pyright, CLI eyeball (guide, explain, help, `diag --plan`, `diag health --stream`, monitor
   compact and expand, profile list), final review by cx and ag, release.

## 5. Risks

- **D3 blocks a lane mid-task.** The refusal happens before any spend, names the renewal and the override, and the
  warning one turn earlier gives notice.
- **HEAD capture cost.** One read-only Git call per CLI turn, bounded; skipped outside a work tree.
- **ag stream format change.** The figure is optional: a stream without step usage records nothing, as today.

## 6. Review record

Round 1 (2026-11-29, fresh one-shot reviews, inline documents, before TDD): cx.astra A 74 / sync 79, the former Argon seat A 88 /
sync 84; means 81 and 81.5. Folded in:

- inventory: the grant-root check and the receipt health line now have a disposition; nearest-blocker rule (cx, ag);
- D1: containment of the batch directory against `..`; replay identity on rerun (cx, ag);
- D2: one peer and one session generation for every fact; API peers `UNKNOWN`; the action follows the strongest
  reason; context never shown from an earlier delivery (cx, ag);
- D4: no reading when the last `agent_response` step lacks usage; the additivity evidence (cx, ag);
- sync design: the resolve view shows the claims of GOAL, DONE-WHEN and CITE too; a changed T3 source voids the
  ACCEPT; no file list from free-text PLAN; COLD, the `diag --plan` count and the receipt health line marked cut (cx, ag).

Not taken: cx asked to keep D3 a warning (turns are a weak proxy for cost). ag, both round-1 reviewers of the sync
design ("the budget only warned after the fact") and the sync design itself favour the refusal; it refuses before any
spend, has a recorded override, and the budget is configurable. cx's nit on the bracketed placeholder: the brackets
make a pasted hint a syntax error in bash and PowerShell, which is the intent; the store path is now quoted.

Final review (2026-11-29, fresh one-shot, inline diff and this record): cx.astra 71, the former Argon seat 94, mean 82.5. Fixed
before release: the HEAD is taken after the turn (cx, ag); the health budget comes from the ask's workspace (cx); the
batch folder must be exactly the expected real path and empty (cx, ag); the ag context no longer depends on the turn
totals (cx); the store path in the outcome hint is single-quoted, so `$` stays literal (cx); packed-ref parsing by
exact name (ag); tests for the threshold notice, a lane's own commit and a non-empty folder (cx).
