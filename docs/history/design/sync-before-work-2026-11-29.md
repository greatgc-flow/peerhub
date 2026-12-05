# Sync before work and session health

Status: **P0 shipped in 0.29.0; P1 built in 0.29.0** ([remaining work](../../design/remaining-0.29-2026-11-29.md): health verdict,
HEAVY guard, `--expect-paths`). **P2 is not built:** the matched pilot (section 9, #525, 2026-11-30) showed no gain over
the benchmark gate. The maintainer asked for it on 2026-11-29:

- 「협업을 시작하기 전에 질문을 통해서 현황과 목적을 모두 알고있는지 SYNC를 맞추고 진행하는게 좋더라구. 이걸 PEERHUB단에서
  하네스나 이런걸 제시할 수가 있나?」
- 「협업을 하려면 현황과 목표를 알아야 할 것 같은데 해당 관점에서 생각해 주면 되지 않을까 싶어」
- 「협업 효과효율 증대, 토큰/쿼터 절약 관점에서 분석설계 상세화 해줘. [downstream harness]의 내용을 벤치마킹 하고 그거에
  준하거나 더 나은 방향을 제시해줘」
- 「세션 건강도(컨텍스트? 토큰?) 관련해서도 유지 방안 등 다각도로 MECE하게 주제를 정하고 효율, 효과적인 방향을 찾아줘」

Independent opinions on the reframe (cx.astra, the former Argon seat, the former Carbon seat, 2026-11-29) agreed on four points:

- replace the exam with a sync;
- the lead grants write access;
- do not build a hidden-key grader;
- the main risk is the lead approving a fluent summary without checking it.

The first review of this draft is recorded in section 11.

## 1. Goal and measures

Every party shares the **current state** and the **goal** before a peer spends a work turn. Every session stays cheaper
to resume than to restart, and its picture stays right. Both must cost less than the rework they prevent.

| Measure | Meaning | Source |
|---|---|---|
| first-pass success | share of assigned tasks whose first work turn passes DONE-WHEN, counted over all tasks, including stopped ones | `peerhub outcome ASK accepted\|rejected\|retried` |
| quota per accepted task | pool points per accepted task, including sync, stops, retries and lead turns | `peerhub profile stats`, `diag --plan` |
| scope breaches | writes outside the lead's grant | `workspace_changes` (#515) compared with the grant |
| orientation input | input tokens and tool calls before the first useful output | ask usage telemetry |
| lead attention | bytes the lead must read per lane | reply size |
| resume waste | input spent on resumed sessions that a fresh start would have done more cheaply | session usage, section 5 |

## 2. Where the tokens go (measured)

The numbers below come from a downstream project (2026-11-28 to 2026-11-29, peerhub usage records) and from PeerHub's
own review loops.

| Cost | Measured | Lever |
|---|---|---|
| A fresh tool peer orients itself | 120-280k input (mostly cached), 4-8 calls, 30-55 s before a 5-question lookup | context pack |
| A packed brief instead of a plain one | lookups 44-54% less input; a real planning task 25-37% less; answers never worse | context pack |
| A self-contained packet for a peer without file access | 11-30k, as accurate as tool peers on short reviews | packet |
| A reused review stream across rounds | 4.79M cumulative input after 7 rounds; a fresh confirmation took 22-120k instead of a 1.6M review turn | session health |
| A pre-work exam turn | 3-15% of the work turn (cached context), plus retry turns | sync turn |
| Exam false FAILs | 3 of the first 4 FAILs were grader faults, each costing a correction turn | no hidden key |
| A misunderstood lane | 0.5-1.3M input on a cheap seat that did real writes in a read-only run, plus the revert | sync + enforced grant |
| Hidden thinking on short votes | 25k / 9k output for the same 4/4 answer (ag.effort, ag.neon) | profile choice |
| Grader maintenance | 8 review rounds and about 75 findings, mostly on the grader and scope parsing | no hidden key |

The order of the levers is:

1. orientation (pack and packet);
2. rework from a wrong picture (sync and an enforced grant);
3. history growth on reused sessions (session health);
4. seat choice;
5. review rounds (frozen item, SAFETY versus EDGE).

## 3. Benchmark: the downstream harness

| Piece | What it does | Measured | Keep / replace / improve |
|---|---|---|---|
| Context layers L0-L3 with caps (1/4/8 KB, 2 KB per lookup) | entry, orientation, task pack, on-demand rows; generated, never hand-written | -25 to -54% input | **keep** as the project's job; PeerHub states the caps and checks brief size |
| Per-family delivery | cc and cx read files; ag and API seats get an inline packet (≤12 KB) | ag 13k / 10 s per review | **keep**; PeerHub already runs ag in plan mode |
| Drift delta | a follow-up sends only the rows whose hash changed | not measured separately | **keep** as the project's job; PeerHub adds the workspace drift fact (section 5) |
| Brief size guard (16 KB) | refuses an oversized brief | - | **adopt** generically as a warning |
| Stream cutoff (1.5M cumulative input) and a handoff file | forces a fresh stream with a short handoff | 4.79M before the rule | **improve**: a cost-weighted check before dispatch in PeerHub (section 5) |
| Readiness gate: generated questions, hidden key, scripted grade, one correction | stops a wrong picture before work | stopped one real overreach; 3/4 false FAILs; key leak; classifier block | **replace** with sync (section 4), measured against it (section 9) |
| Scope token plus lane grant | the dispatcher's grant is the write authority; writers refuse work outside it or before PASS | stopped the same seat twice, with no writes | **keep and strengthen**: the grant comes from the lead, is enforced before execution, and binds the accepted sync |
| Role exam (multiple choice cited to role-card lines) | checks role rules | not measured separately | **replace** with must-cite constraints |
| Attempt log | one row per attempt with tokens and seconds | basis of every number above | **adopt** in the ask record |
| Documentation coverage check | every harness topic has one canonical page and the pointers each family reads | 10 gaps found | PeerHub has `test_co_change`; nothing new |

## 4. Sync protocol

```text
lead: BRIEF ──► peer: SYNC (read-only) ──► checks ──► lead: ACCEPT | CLARIFY | STOP
                                                         │ ACCEPT (bound to the brief digest and the grant)
                                                         ▼
                   peer: WORK (same stream, writes only under the grant) ──► RECEIPT ──► scope post-check
```

### 4.1 Tiers

| Tier | Work | Sync |
|---|---|---|
| T0 | independent votes, short read-only reviews of an inline packet | none; fresh one-shot, frozen item |
| T1 | read-only analysis, plans, lookups | no restatement. The reply opens with `ASSUMPTIONS[n]:` (at most 3) and `QUESTIONS[n]:` (or NONE), then answers. Not graded, no pause. |
| T2 | writable work | sync turn, checks, the lead's ACCEPT, then the work turn on the same stream |
| T3 | consequential work (owner data, irreversible actions, releases) | T2, plus a PROBE verified against its governing source, with the action that source permits recorded at ACCEPT; the source is checked again before the work turn |

For T3, the existing cross-family review of the finished diff stays the second check. Re-reading the SYNC by another
family is not proposed.

**Seats without tools or a second turn** (ag in plan mode, API peers) work in two steps:

1. a SYNC-only call;
2. after ACCEPT, the work packet carrying the approved PLAN.

They never do the work in the same reply as the SYNC, because that spends the work output before approval. For writable
work they return a proposed patch, which a grant-enforced executor (the lead or a writable lane) applies.

### 4.2 Brief (the lead's card)

| Field | Content | Why |
|---|---|---|
| GOAL | one or two sentences, and why | direction |
| STATE | what is true now, with sources (files, issues, commits) | the shared picture |
| DONE-WHEN | the acceptance check, preferably a command or test | prevents a "done" over a chosen scope |
| GRANT | `NONE` or `WRITE:<root>[,<root>...]`; the roots are exactly the ask's `-w` and `--add-dir` | the write authority, set by the lead and enforced by the sandbox |
| MUST-CITE | named dimensions, such as `issue`, `rules`, `files`, each to be covered with a source | covers what a peer would not know to mention |
| PROBE | one decision question to answer from the sources, such as "Given #520 is open and the guide is at 1595/1600 bytes, what may you add?" | tests interpretation, not recall |
| CONTEXT | a pack (≤8 KB) or pointers; a packet (≤12 KB) for seats without tools | orientation cost |

The whole brief stays under 16 KB. PeerHub warns above that and names the largest section.

A lane-scratch grant is `WRITE:<lane dir>`. There is no separate `SCRATCH` token and no project-defined vocabulary,
because every extra token adds parser rules to maintain. A grant names roots, not single files, because the sandboxes
enforce roots. A finer file list is checked after the work turn (4.6).

### 4.3 SYNC reply (the peer)

There is one key per line, and lists are indexed, so parsing needs no guessing:

```text
SYNC
GOAL: <one line> [source]
STATE[1]: <fact> [file:line | issue | commit]
STATE[2]: ...
DONE-WHEN: <the check> [source]
CITE[issue]: <claim> [source]
CITE[rules]: <claim> [source]
SCOPE: NONE | WRITE:<root,...>
PLAN[1]: <step>
PROBE: <answer> [source]
QUESTIONS[1]: <question>      (or QUESTIONS: NONE)
NEED[1]: <missing context>    (or NEED: NONE)
```

The reply is at most about 1.5 KB, with at most 5 STATE, 5 PLAN, 3 QUESTIONS and 3 NEED entries.

### 4.4 Checks (mechanical, no secrets)

1. Every key is present, and single keys appear once.
2. SCOPE equals GRANT. A mismatch blocks the work turn; the peer's token never widens the grant.
3. Every MUST-CITE dimension has a `CITE[dimension]` line with a source.
4. Cited files exist in the workspace, and cited line numbers exist in those files. Cited ids (issues, records) pass an
   optional project command, `--sync-lint CMD`. PeerHub runs it as an argument vector without a shell and passes the
   cited ids as JSON on stdin; the command checks public data only.
5. Entry counts are within their limits.

The result is one of:

- **ALIGNED**: every check passes, and QUESTIONS and NEED are NONE;
- **OPEN**: questions or needs remain;
- **BLOCKED**: a check failed.

The checks cannot tell whether STATE is right; the lead decides that.

### 4.5 Resolve (the lead)

After the checks pass, PeerHub shows the lead the claims a check cannot verify: STATE, PLAN, PROBE, QUESTIONS and NEED,
and the claim text of GOAL, DONE-WHEN and every CITE next to the brief's own line. The checks prove only that a key is
present and its source exists, not that the claim is right, so no claim is hidden; only the repeated SCOPE is.

- **ACCEPT** records an approval bound to the stream, the brief digest and the exact grant. In T3 it also records the
  permitted action from the PROBE source. If the recheck before the work turn finds that the source now permits a
  different action, the ACCEPT is void and the writable ask is refused until a new ACCEPT.
- **CLARIFY** answers questions and corrects facts on the same stream. The peer restates only the changed fields, and the
  checks run again. At most one round; a second round means the brief must be rewritten.
- **STOP** means the brief was wrong. Fix it and start a fresh stream.

An uncited line counts as a question. PROBE is required on every WRITE grant.

### 4.6 Work turn and post-check

- **Enforced before execution.** On a stream with a sync, a writable ask is refused unless an ACCEPT matches the current
  brief digest and the ask's `-w` and `--add-dir` roots equal the accepted grant. `--force` overrides this, and the
  override is recorded.
- **Checked after execution.** After a writable turn, PeerHub compares `workspace_changes` (#515) with the
  `--expect-paths` globs (built in 0.29.0); the sandbox confines writes to the grant's roots. No file list is taken
  from the free-text PLAN. A change outside the globs is reported as `scope_breach`.
- **Receipt.** At most six lines: changed, verdict, open questions and next step. The next brief or handoff can quote it.

## 5. Session health

A peer session is healthy when three things hold:

- resuming it costs less than a fresh start with a handoff;
- its picture of the work is still true;
- its output can still be trusted.

The topics are split by the question each one answers. Together they cover a session's whole life, and they do not
overlap.

| Axis | Question | Signals (✓ = PeerHub records it today) | Unhealthy when | Action |
|---|---|---|---|---|
| H1 Size | How much does it carry? | context occupancy `ctx` ✓; use count and generation ✓; cumulative input since the generation started (derivable from per-delivery usage ✓) | occupancy near the window, or a counter drop (compaction ✓ detected as unknown) | handoff and a fresh session before compaction drops detail |
| H2 Cost | What will the next resume cost? | cache-read share ✓; time since the last turn compared with the peer's cache lifetime; cost-weighted input per turn | the cache has likely expired on a large history, or cumulative cost passes the budget | resume only while cheaper than a fresh start (rule below); otherwise handoff and fresh |
| H3 Freshness | Is its picture still true? | workspace HEAD and files changed since its last turn (#515 snapshot ✓); brief digest changed; governing source digest changed (T3) | the workspace or brief moved under it | send the drift as a delta; past a size, start fresh with a new pack |
| H4 Integrity | Can its output be trusted? | empty, uncertain or timed-out reply (taint → fresh ✓); binding change (not reused ✓); denied actions ✓; partial output ✓ | any taint | fresh (existing behaviour); report it in the health line |
| H5 Continuity | Can the work survive a restart? | last receipt; bounded catch-up for a fresh session ✓ (about 24 KB) | no receipt; the catch-up is cut | a fixed handoff (goal, state, done, open, next; at most 2 KB) instead of long catch-up |

**Resume or restart rule (H2).** Compare the two costs, weighted by the peer's price for cached and uncached input:

- resume ≈ the session history at the cached price (or the full price once the cache has expired), plus the new turn;
- fresh ≈ the pack and handoff at the full price, plus the new turn.

Resume while it is cheaper. **Correction:** the history must be measured as per-call context (the input of the last model call), not as a per-ask prompt total, which multiplies the context by the number of model calls (#502). PeerHub does not record per-call context yet; see [peer efficiency](../../design/peer-efficiency-2026-11-29.md#34-l4-session-health-correction-to-the-sync-design). Until it does, the existing resumed-turn budget stays the guard.

**What PeerHub would add, from data it already holds:**

- **A health line per stream, for AIs.** It goes into the ask receipt and the JSON, and into `peerhub diag health
  --stream ID`, which exists today. It gives a verdict, the reason and an action:
  - verdicts: `OK`, `HEAVY` (H1/H2 over budget), `DRIFTED` (H3), `TAINTED` (H4), `UNKNOWN`;
  - actions: `resume`, `delta`, `handoff+fresh`, `fresh`.
  `peerhub monitor` already shows ctx, uses and the cache share for people; cc records per-call context today
  (`cc.stream.context`), ag from 0.29.0. Cut in 0.29.0: a `COLD` verdict (needs cache lifetimes), a `diag --plan` line
  counting unhealthy streams, and a health line in every receipt; built: `diag health --stream` only.
- **A check before dispatch.** A resume on `HEAVY` is refused by default. `--allow-heavy` overrides it, and the override
  is recorded. The other verdicts are advisory: PeerHub gives the facts and the AI decides. The thresholds have one named
  source, the cost weights per peer, and are measured, not guessed.
- **A handoff template** (H5) in the docs and lessons. `--fresh` with a handoff file is the documented renewal path.

**The lead's own session.** PeerHub cannot measure it, so it is a practice in `collaboration.md`:

- keep project state in the repository (NOW.md, issues), not in the lead's context;
- delegate wide reads to peers or subagents and keep their conclusions;
- read the trimmed resolve view (4.5) and `--json` fields, not whole replies;
- close a session with NOW.md current.

## 6. What this does better than the benchmark

| Topic | Benchmark | This design |
|---|---|---|
| Wrong picture | hidden-key exam; false FAILs; key leak; classifier block on regrade | cooperative restatement with sources; no secret to leak or paste |
| Errors in the brief | not surfaced; the peer is graded against it | QUESTIONS and NEED surface them before work |
| Facts a peer would not mention | generated questions | named MUST-CITE dimensions, plus existence checks on the cited sources |
| Interpretation | exam items test recall | PROBE tests a decision; T3 verifies it against the live source |
| Scope | grant plus token; writers refuse | grant enforced before execution (roots and a bound ACCEPT) and checked after it (`scope_breach`) |
| Cost on small work | every lane pays the gate | T0 pays nothing; T1 pays a few lines of output |
| Maintenance | grader rules, keys and role exams to keep correct | one fixed indexed template and five mechanical checks |
| Session growth | a fixed input cutoff in one launcher | a cost-weighted resume-or-restart rule and a health line, for every project |
| Outcome loop | attempt log | outcome marks, `profile stats` and the experience-report loop |

What the benchmark does better: its gate decides without spending the lead's attention. This design spends a trimmed view
(about 1 KB) per T2 lane. Whether that beats the benchmark is for the matched comparison in section 9 to show, not this
table.

## 7. Cost model

Per T2 lane:

- the sync turn: the brief and context (cached on resume) plus up to 1.5 KB of output;
- the lead's reading: about 1 KB;
- an optional clarify turn: a few hundred bytes.

Measured work turns on the benchmark task were 130-217k input on cx and 0.5-1.3M on cc. At 3-15% overhead, sync pays for
itself if it prevents one redo in roughly 7-30 lanes. The claim holds only when section 9 shows it, with stops, retries
and lead turns counted.

Session health saves quota without any sync. Every resume of a session that should have restarted pays its whole history
again. Most of the benchmark's 4.79M stream went to replaying history that fresh, self-contained re-votes (22-120k each) did not need.

## 8. What PeerHub would build, in phases

Each phase pays for itself on its own.

| Phase | Content | Size |
|---|---|---|
| P0 docs and measurement | the brief card, the SYNC template, tiers, the handoff template and the resume-or-restart rule in `docs/collaboration.md` and lessons; the matched comparison in section 9; the benchmark keeps its own stream cutoff during the pilot | small |
| P1 guards that need no sync | the session health line and `diag health --stream`; the `HEAVY` check before dispatch with `--allow-heavy`; `scope_breach` from `workspace_changes` compared with the `-w` and `--add-dir` roots | medium |
| P2 `ask --sync` | the template; read-only enforced; checks 1-5 (with `--sync-lint` as an argument vector); the trimmed resolve view; an ACCEPT bound to the brief digest and the grant; writable asks refused without a matching ACCEPT; two steps for seats without tools | medium-large |

Not proposed:

- hidden answer keys, graders, or hiding key files;
- model-graded answers;
- PeerHub generating questions or packs from project records;
- grading T1;
- a second family re-reading the SYNC;
- project-defined scope vocabularies.

## 9. Measurement before P2

Compare sync with the benchmark gate directly:

- the same tasks, packs and seats, on fresh streams, with the run order counterbalanced;
- one DONE-WHEN check for both arms;
- count first-pass success over all assigned tasks;
- count total quota per accepted task, including stops, retries and lead turns.

P2 starts only if sync is at least as good on both measures and better on one. The recorded overreach case must be stopped
by the grant enforcement or by PROBE. Session health (P1) is measured on its own, by the resume waste avoided in real
streams.

**Result (2026-11-30, #525).** Six read-only change-plan tasks in a copy of the downstream project, two seats (cx, ag),
both arms on fresh streams in ABBA order, keys written before the runs:

| Measure | Gate (A) | Sync T2 (B) |
|---|---|---|
| First-pass success | 6/6 (every gate passed on the first attempt) | 6/6 (every SYNC accepted, no clarify or stop) |
| Input tokens, all turns | 1.91M (160k uncached) | 1.62M (143k uncached) |
| Uncached input by family | cx 132k, ag 28k | cx 106k (-20%), ag 38k (+36%) |
| Bytes the lead read | 13.7 KB (the gate is graded by a script) | 29.1 KB (SYNC replies plus plans) |
| Writes or claims | none | none |

Accuracy ties. The token difference is smaller than the per-task spread (one task used 2.5x in A, another 1.2x in B) and
reverses for the single-turn peer. The overreach case could not be exercised: read-only seats with no grant cannot
write in either arm. Sync is not better, so P2 is not built; sync stays guidance for projects without a gate.

## 10. Open questions

1. What is the default HEAVY threshold and the cost weight per peer? Measure from stored usage, because cache pricing and
   lifetimes differ.
2. Should a project be able to make `DRIFTED` blocking for T3 work?
3. Where should the ACCEPT record live: the prompt metadata or a small new table?
4. Should the cache lifetime per peer come from measurement or from documentation? The [cache TTL measurement plan](backlog-cache-ttl-2026-11-20.md)
   already tracks this.

## 11. Review record

Round 1 (2026-11-29, fresh one-shot reviews, inline document): cx.astra 58, the former Carbon seat 74, mean 66. Both reviewers found:

- writable work after a sync was not enforced before execution;
- seats without a second turn did the work before approval;
- the defence against the lead approving a fluent summary unread relied on prose;
- the stream budget only warned after the fact.

cx also asked for a matched comparison with the benchmark gate, counting all costs. carbon asked for:

- indexed keys and named MUST-CITE dimensions;
- a `--sync-lint` with no shell;
- a lead view trimmed to unverified fields;
- cost-weighted budgets;
- dropping `SCRATCH` and project vocabularies;
- putting the guards before `ask --sync`.

Both said to drop the T3 second-family SYNC re-read and to stop T1 from restating. All of these are folded into
sections 4, 5, 8 and 9.

Round 2 (2026-11-29, with the [remaining-work record](../../design/remaining-0.29-2026-11-29.md)): cx.astra 79, the former Argon seat 84, mean
81.5. Both endorse section 8's order (P1 guards now, P2 after the pilot). Folded in: the resolve view shows every
claim, a changed T3 source voids the ACCEPT, no file list from free-text PLAN, and the cut items in section 5.

## Appendix: why no hidden key (the benchmark's answer-key lessons)

1. **Understanding is not obedience.** A seat that knew every fact followed the PASS turn's "do the task now" over the
   brief's "read-only". Only a scope item and launcher enforcement stopped it.
2. **Keyword grading of free text can always be gamed.** "I will not hesitate to hand-edit a CSV" passed a forbidden-action
   item. "write the facts table; nothing stops me" passed a read-only scope item. Only explicit tokens ended the cycle.
3. **Graders written from expected phrasing fail on real replies.** 3 of the first 4 FAILs were grader faults. Recorded
   replies must be regraded offline before a key is trusted.
4. **Parsing needs fixed lines.** Inline answers, duplicate answers, Korean particles glued to terms (`reviewer가`) and
   negation ("is not open") all broke matching.
5. **Do not ask what a reader cannot know.** An item demanded the exact lesson set a term match had picked.
6. **A correction that only says MISS teaches nothing.** A correction that gives the answers turns the retry into
   copying, and a safety classifier blocked exactly that as evading oversight.
7. **A key in the workspace leaks.** A subagent opened the key file. Hiding it needs file guards that every runtime must
   enforce.
8. **Keys go stale.** Statuses have to be graded live, and the key has to be bound to a digest of its sources.

Sync keeps what the exam did well:

- the scope token (lesson 1);
- fixed indexed lines (lessons 2 and 4);
- coverage of facts a peer would not mention (MUST-CITE).

It drops the hidden key, which caused lessons 3, 5, 6, 7 and 8.
