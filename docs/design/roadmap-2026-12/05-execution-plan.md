# Phase C execution plan · 6 December 2026

**Historical schedule.** Phase C/D work is completed as recorded below. The [8 December plan](04-plan.md#current-delivery-order--8-december-2026) owns current remaining work. Provider quotas, seat assignments and timing/cost observations in this document are dated evidence; refresh actual admission before any new dispatch.

Build the 18 funded packages and the B09i follow-up in six rolling batches. Plan U is the active schedule. Q figures are retained for comparison. **Reserve cc for blockers and independent safety reviews.** Start with cx, resume each package on its own stream, and admit native Gemini work only as its short window permits. The two buffered forecasts below are **78.5 working hours with a qualified ag writer and 83 under Plan U**, conditional on measured quota admission. A depleted window can extend either date.

## Operating agreement

- The lead refreshes origin/main, verifies it contains a2641ecd and creates a separate branch/worktree per package from that base. The lead alone stages, commits, rebases, pushes and merges. Writers receive only their own writable checkout. B16 is an evidence read. Characterization retains its four existing PRs under one writer.
- Use one lead-owned train branch. Before each dependent starts, incorporate the accepted prerequisite. At a2641ecd, ci.yml automatically checks PRs targeting main. For an intermediate PR, the lead materializes its cumulative merge tree on a candidate branch, runs `gh workflow run ci.yml --ref BRANCH -f full_matrix=true`, and checks the run ID, SHA/tree and ci-pass. Recheck a changed candidate. Promote the tested train through a protected PR to main.
- Keep a unique PEERHUB_OWNER and readable PEERHUB_LEAD, with PEERHUB_BATCH_ID and PEERHUB_BATCH_TASK per wave and package. Keep raw transcripts and account identifiers out of receipts.
- **Test first.** Record the parent’s wrong result at the entry point or seam in [the design](03-design.md). Exercise the failing assertion, implement, rerun the focused and adjacent pins, then clean up. Characterization starts with the four shipped controls and one strict xfail. B16 fixes its sample predicate before reading history. A design conflict stops dependents before code changes.
- **V executor — lead, local Windows host, no model pool.** The lead launches one local job at a time in a separate checkout pinned to the candidate, captures its exit and logs, and records the verification receipt. Pytest can run unattended while the lead merges another package. Schedule hands-on setup and receipt checks around merge appointments. Across 18 verified packages there are 21 local receipts (four draft heads, one each for 17 other packages). V consumes zero peer asks. B16 has no local run.
- V checks platform-sensitive cases on Python 3.14 and 3.15. Grant qualification runs on the actual grant. Independent review goes to a fresh, different family for safety, release and data-loss paths. A changed candidate needs fresh evidence. [PR gates](../../../CONTRIBUTING.md#releasing)
- One writer per file. The lead adds each required package-specific changelog fragment before cutting the head for verification and review. Preserve the B24 fragment in its draft. I00 alone changes the shared registry, help and app/ask CLI wiring. Keep unwired public checks pending until I00 tests the real parser; stack a draft that cannot pass independently. No partial B07 publication. [Receipt and fence contracts](05-contracts.md)

## Pool ledger and seat selection

The owner's 6 Dec 20:00 KST reading is the starting observation. The planning checkout’s 20:08 diagnostic could not open the configured observation database. **Exact reset timestamps were not supplied.** A weekday, nominal window length or a prior reset estimate cannot establish the vendor’s next reset. In particular an X reset credit can change its epoch.

| Window | Observed LEFT | Reset instant, KST | Maximum before reset | Admission after reset |
|---|---:|---|---|---|
| X-5H / C-5H | Not supplied | Read each short window’s own resets_at | Zero until fresh, then floor(short headroom / measured short debit) | Recheck together with its weekly gate |
| X-7D | 47% | Unknown, read bound X resets_at | floor(39 / dX7) asks, further limited by X-5H and pacing | floor((fresh LEFT − 8) / fresh dX7), also check short window |
| C-7D | 24% | Unknown, read bound C resets_at | floor(12 / dC7) approved exceptional asks; base booking zero | Re-read both C windows before any safety review or blocker |
| F-7D | 24% | Unknown, read F resets_at separately | Zero planned; Fable also consumes C-7D | Owner opt-in and both floors satisfied |
| G-5H | 0% | Refill expected within hours; exact instant unknown | **0**, including B16 and reviews | floor(headroom / dG5), also apply the two-review margin below |
| G-7D | Reset on 6 Dec; numeric LEFT unknown | Next instant unknown; read G weekly resets_at | Zero until measured, then floor(LEFT / dG7) | Use the new bound observation |
| 3P-7D / 3P-5H | Weekly exhausted per owner; reviewer reports short exhausted too | Both instants unknown | Both routes closed; zero ag Claude-via-agy starts | No 3P booking in either scenario |

**At kickoff and each reset**

- Run `peerhub diag --plan` and `peerhub diag quota --json` on the authorized store. Save each bound MEASURED row’s subject, timestamp, own and effective LEFT, and `window.resets_at`.
- Convert the Unix epoch with `datetime.fromtimestamp(epoch, ZoneInfo("Asia/Seoul")).isoformat()`. Check a missing instant against the account usage view.
- Unknown, stale, foreign, incomplete or pre-reset evidence admits zero. Refresh the ledger after reset. Start the schedule clock when X is admissible.

**Calibration and admission, in percentage points (pp).**

- **Sample.** Use the first two X asks (characterization) and first two G asks (B16, combined review). Record bound LEFT immediately before and after each, once meters advance. Save tokens, cache mix, model, class, grant, fresh/resumed status and duration.
- **Check the G mapping on B16.** The native profiles mark their pool mapping unverified. Reserve a quiet metering interval across accounts. Require a G-5H debit and stable X, C and 3P meters within the same epochs. If a meter is missing, stale, overlaps other usage or contradicts the mapping, hold further G starts until the lead reconciles the account evidence. Move other starts if needed and rebook any delay.
- **Price an ask.** Compute the median of two independent before-minus-after deltas separately for each window. Budget the larger observed debit until the class is calibrated. Bootstrap one planned sample with a comparable debit or explicitly bounded pilot. Meter rounding, lag and resets do not establish a zero cost.
- **Pace X and C.** With N remaining asks before the verified weekly reset, X may spend up to (LEFT − 8) / N per ask. Apply (LEFT − 12) / N for exceptional C starts. Both require short-window headroom. Defer asks that exceed the cap. Place a required C safety review after its reset when float permits. Fable also requires owner opt-in and F-7D headroom.
- **Pace G.** Require G-5H LEFT ≥ max(predicted ask debit, twice the review debit), with independent G-7D headroom. Before calibration use the bounded review estimate. Recheck each start.
- **Reprice.** For comparable turns calculate pp per million input alongside output and cache mix. Reserve the higher estimate for a larger turn. Refresh after an epoch, grant or model change. Unknown debit holds the affected start.
- **Route.** Execute U with X authors for every implementation package. The two live B01a probes are deferred to #686. Q assumed qualified G writers and is a comparison only. X authors still need a different family for safety review. Use reserved C only for a blocker or safety review with headroom.

The reservations are feasible at the snapshot's weekly X balance **if** a measured X debit is ≤0.975 pp in Q (40 X asks) or ≤0.929 pp in U (42 asks), even with no intervening refill. At 0.9 pp/ask the corresponding totals are 36.0 and 37.8 pp; at 1 pp move at least one Q ask or three U asks past reset. These are sensitivities, not measured rates. G had 20 asks in the Q comparison. U books up to 17 G starts including promotion; at most five are scheduled in any rolling five working hours. Example: at a conservative 2 pp/ask short-window cost and no other use, a five-start block needs at least 12 pp at entry to retain the two-review admission margin for its last start. Recheck at each actual start. If the per-window caps fail, the dates below move by the unabsorbed wait; wall-clock quota refill continues outside working hours.

**Profiles and expected token cost.**

- X uses cx.effort for code, including B06a’s permission text. Before parity, use local file reads and named tests; send sandboxed tmp_path/native cases to V. No network, installs or Git writes. B02’s copied cc rules are for a provisioned cc worktree. A cc.effort writer is an exception only after a documented failed control or repeated X parity stop.
- G uses ag.standard for B16 and ag.effort for bounded reviews and qualified edits. Give those seats files within their worktree grant. If the writable grant fails, X takes B30/B27/B03a. Both 3P routes stay closed.
- ag.neon and ag.deepthink review supplied content with no tools. The lead builds a sanitized packet from the pinned diff, role, design and evidence directly on disk, then passes its path to `peerhub ask --prompt-file`. PeerHub delivers the content to the reviewer. Cap each attachment at 40,000 UTF-8 bytes. For B07 include three labeled attachments (a1.1 tri-state, a1.2 receipt, a1.3 operator exit) in one review packet on the same head. If a section is too large, split at file or hunk boundaries and retain the cross-slice context. If transport cannot carry complete evidence, hold or rebook a capable independent reviewer.
- Use fresh cx.effort for an ag author’s independent review, fresh ag.effort/neon for an X author. cc.deepthink is a reserved different-family safety reviewer; cc.fable requires owner opt-in; cx.astra and ag.hydrogen require explicit escalation for consequential decisions or hard debugging. One fresh seat reviews the four draft test-only diffs together for replay/release effects at their four exact heads; V replays each module separately. A material change voids the corresponding review.
- Resume one stream per package. From [the measured cohorts](02-analysis.md#b00-executed-baseline), cx implement covered 29/30 (median 1.34M input / 7.94k output), cc 3/4 (0.82M / 6.46k), ag 2/2 (2.44M / 12.15k); ag review covered 4/4 (14.65k / 3.12k). Check current `peerhub profile stats --class implement` and `--class review` at kickoff. Budget X fresh at the owner's ~3M mostly cached input, resumed at 1.34M, output at 8k per ask. G writer budget is 2.44M/12.2k per turn until resume savings are observed, G evidence/review 0.04M/3.2k. Fresh X safety review budgets 0.51M/4.1k from the review cohort; C exception costs require a new budget. A pool switch incurs new orientation and different duration.

| Package | Primary / pool | Fallback | Independent reviewer Q (U if different) | Writer asks | Estimated writer input M / output k, Q |
|---|---|---|---|---:|---:|
| Characterization | cx.effort / X | cc.effort, blocker only | ag.effort | 2 | 4.34 / 16 |
| B01a | cx.effort / X | cc.effort, blocker only | — | 2 | 4.34 / 16 |
| B16 | ag.standard / G | cx.effort | — | 1 | 0.04 / 3.2 |
| B19a | cx.effort / X | cc.effort, blocker only | ag.effort | 2 | 4.34 / 16 |
| B02 | cx.effort / X | cc.effort, blocker only | ag.effort | 2 | 4.34 / 16 |
| B13 | cx.effort / X | cc.effort, blocker only | ag.neon | 3 | 5.68 / 24 |
| B07 | cx.effort / X | cc.effort, blocker only | ag.neon | 6 | 9.70 / 48 |
| B14 | cx.effort / X | cc.effort, blocker only | ag.neon | 2 | 4.34 / 16 |
| B20a/B20b | cx.effort / X | cc.effort, blocker only | ag.effort | 3 | 5.68 / 24 |
| B08 | cx.effort / X | cc.effort, blocker only | ag.effort | 2 | 4.34 / 16 |
| B18 | cx.effort / X | cc.effort, blocker only | ag.effort | 2 | 4.34 / 16 |
| B09 | cx.effort / X | cc.effort, blocker only | ag.neon | 3 | 5.68 / 24 |
| B09i (U) | cx.effort / X | — | Fresh independent safety review, ag preferred, cc when ag is out | 1 | 3 / 8 |
| B27 | ag.effort / G | cx.effort | cx.effort (U: ag.effort) | 2 | 4.88 / 24.4 |
| I00 | cx.effort / X | cc.effort, blocker only | ag.neon | 3 | 5.68 / 24 |
| B00/B31 | cx.effort / X | cc.effort, blocker only | — | 3 | 5.68 / 24 |
| B30 | ag.effort / G | cx.effort | — | 1 | 2.44 / 12.2 |
| B03a | ag.effort / G | cx.effort | cx.effort (U: ag.effort) | 1 | 2.44 / 12.2 |
| B06a | cx.effort / X | cc.effort, blocker only | ag.effort | 2 | 4.34 / 16 |

**Peer starts (Plan U).** 43 package asks + 15 package reviews + 1 promotion = **59 starts**. The prior 59-start U plan falls to 57 when the two live probes are removed; B09i adds one X ask and one independent review. Book 42 X and 17 G starts with an ag reviewer, or 42 X, 16 G and 1 C with a cc B09i reviewer. Local V uses no quota. In U use X fresh/resume estimates for B30/B27/B03a. Record strict token coverage, joined lead bytes per verified reply and merged result, first prompt to merge, handoff retries, occupied seat intervals and actual pool debit. Never count an unmarked delivery as acceptance.

## Schedule and resource proof

Start the forecast at 09:00 KST Monday 7 December, eight working hours per weekday. Use quarter-hour slots. Hours measure available engineering service, not uninterrupted vendor generation. An admissible kickoff reading opens G at hour 0 for the B16 mapping pilot. Otherwise the tables model admission at hour 4. Use the first isolated metering interval for that pilot. An earlier B16 closeout leaves the draft review gated on its four replays at hour 4.5. Keep the conservative bookings whenever isolation or headroom requires it. B13 and B14 have a date gate at hour 8 (8 December). The 17.25–31 lane-day funding envelope includes iteration; the table estimates a clean first pass and the buffer separately.

**Resource use**

- W occupies the writer’s pool through handback. Release it during local verification (V), independent review (R) and hosted CI. Resume the package stream for corrections.
- One metered stream per active pool, one local heavy job, and one lead merge (L) may progress at once. Local launch and closeout share the lead. Give merges their booked slot.
- Check projected free RAM against the 6 GB floor at each local launch. Increased concurrency requires fresh load and quota measurements.

**Duration basis (hours, Q/U).** Budget 0.75 h per X author cycle (including local handling), 0.5 h per G cycle. Check actual provider deadlines in the dry run. V includes parent reproduction, green rerun and grant/OS-specific evidence. B01a has zero probe appointments in U. Slot lengths cover service until handback. Quota wait, correction cycles and delayed first replies consume float or buffer. CI is 10–15 minutes per PR, budgeted at 0.25; L is 0.25 per PR/closeout. Char carries four CIs and four serialized merges. B16 has no CI. These service estimates are assumptions, not calibrated elapsed-time percentiles.

| Package | Predecessors, finish-to-start | Successors | W asks × hours | Probes | V | R | CI + L | Service total |
|---|---|---|---|---:|---:|---:|---|---:|
| Characterization | — | B02, B13, B07, B08 | 2 × 0.75 | 0 | 3 | 0.5 | 1 + 1 | 7 |
| B01a | — | B27, B30, B03a, B06a | 2 × 0.75 | 1/0 | 3 | 0 | 0.25 + 0.25 | 6/5 |
| B16 | — | finish | 1 × 0.5 | 0 | 0 | 0 | 0 + 0.25 | 0.75 |
| B19a | — | B18, I00 | 2 × 0.75 | 0 | 2 | 0.5 | 0.25 + 0.25 | 4.5 |
| B02 | Characterization | B07, I00 | 2 × 0.75 | 0 | 2 | 0.5 | 0.25 + 0.25 | 4.5 |
| B13 | Characterization | B14 | 3 × 0.75 | 0 | 3 | 1 | 0.25 + 0.25 | 6.75 |
| B07 | Characterization, B02 | I00, B09i (U) | 6 × 0.75 | 0 | 6 | 2 | 0.25 + 0.25 | 13 |
| B14 | B13 | B20a/B20b | 2 × 0.75 | 0 | 2 | 1 | 0.25 + 0.25 | 5 |
| B20a/B20b | B14 | I00 | 3 × 0.75 | 0 | 2 | 0.5 | 0.25 + 0.25 | 5.25 |
| B08 | Characterization | I00 | 2 × 0.75 | 0 | 2 | 0.5 | 0.25 + 0.25 | 4.5 |
| B18 | B19a | I00 | 2 × 0.75 | 0 | 2 | 0.5 | 0.25 + 0.25 | 4.5 |
| B09 | — | finish (Q), B09i (U) | 3 × 0.75 | 0 | 3 | 0.75 | 0.25 + 0.25 | 6.5 |
| B09i (U) | B07, B09 | finish | 1 × 0.75 | 0 | 1 | 0.5 | 0.25 + 0.25 | 2.75 |
| B27 | B01a | B03a | 2 × 0.5/0.75 | 0 | 3/5 | 0.5 | 0.25 + 0.25 | 5/7.5 |
| I00 | B02, B07, B08, B18, B19a, B20a/B20b | finish | 3 × 0.75 | 0 | 5 | 1 | 0.25 + 0.25 | 8.75 |
| B00/B31 | — | finish | 3 × 0.75 | 0 | 2 | 0 | 0.25 + 0.25 | 4.75 |
| B30 | B01a | finish | 1 × 0.5/0.75 | 0 | 1.5/2 | 0 | 0.25 + 0.25 | 2.5/3.25 |
| B03a | B27, B01a | B06a | 1 × 0.5/0.75 | 0 | 2/3 | 0.5 | 0.25 + 0.25 | 3.5/4.75 |
| B06a | B01a, B03a | finish | 2 × 0.75 | 0 | 2 | 0.5 | 0.25 + 0.25 | 4.5 |

**Calibrate V on the host at kickoff.** For each row time the existing controls in its verification card using the intended interpreter and grant. For example, time `tests/communication/package/test_release_flow.py` for B13 and `tests/communication/package/test_orphan_deadline.py` for B07. Time each draft on its own head. For proposed tests use the nearest existing control as a proxy and replace that estimate at the first red run. Save head, node list, interpreter, elapsed seconds and whether setup was cold. Launch calibration during setup or charge extra time to the buffer.

V hours = checkout/setup + 2 × timed run (parent and head) + additional native, grant, collection or evidence work. The following are initial hour allowances. Replace them with measurements and rerun the resource pass when the local total changes by more than 10% (4.55 h Q or 5 h U), or a change moves a zero-float appointment.

| Package | Timing basis | Setup | One run | Additional Q/U | Local hours recoverable via hosted CI |
|---|---|---:|---:|---:|---:|
| Characterization | four pinned draft replays | 1 | 0.75 | 0.5 | 0.5 |
| B01a | binding/grant controls | 0.5 | 0.5 | 1.5 | 0 |
| B16 | history only | 0 | 0 | 0 | 0 |
| B19a | store lookup and terminal markers | 0.5 | 0.5 | 0.5 | 0.25 |
| B02 | worktree facts and replay | 0.5 | 0.5 | 0.5 | 0.25 |
| B13 | release verifier fixtures | 0.5 | 0.75 | 1 | 0.5 |
| B07 | Windows job handles, fence and operator exit | 0.5 | 1 | 3.5 | 0.25 |
| B14 | ref cases, G3/G8 and seal | 0.5 | 0.5 | 0.5 | 0.25 |
| B20a/B20b | grammar and summary parser | 0.5 | 0.5 | 0.5 | 0.25 |
| B08 | cx capture and replay | 0.5 | 0.5 | 0.5 | 0.25 |
| B18 | receipt bytes and retrieval | 0.5 | 0.5 | 0.5 | 0.25 |
| B09 | bound and stale quota sources | 0.5 | 0.75 | 1 | 0.5 |
| B09i (U) | ask entry and compact-ask preflight | 0.5 | 0.25 | 0 | 0 |
| B27 | Windows isolation and collection | 0.5 | 0.5 | 1.5/3.5 | 0.25 |
| I00 | CLI, store and held-stream integration | 0.5 | 1 | 2.5 | 0.5 |
| B00/B31 | meter and join fixtures | 0.5 | 0.5 | 0.5 | 0.25 |
| B30 | freeze and import closure | 0.5 | 0.5 | 0/0.5 | 0.25 |
| B03a | scratch under actual grant | 0.5 | 0.25 | 1/2 | 0 |
| B06a | generated guidance and installed brief | 0.5 | 0.5 | 0.5 | 0.25 |

**Reading the schedule**

- Pairs are Q/U. ES/EF use the latest predecessor finish and phase release. LS/LF come from a backward pass from the 33.75 h dependency finish in both scenarios. Total dependency float (TF) is LS − ES.
- The bookings add edges between successive users of each seat, V and the lead. The resource backward pass uses 47.5 h in Q and 52 h in U to calculate resource float (RF), the allowable writer-start delay with those phase orders and the same finish. Downstream phases can move.
- Float across packages cannot be added. The project buffer is held separately.

| Package | ES | EF | LS | LF | TF | Booked W start–L finish (Q; U) | RF Q/U |
|---|---:|---:|---:|---:|---:|---|---:|
| Characterization | 0 | 7 | 0.5 | 7.5 | 0.5 | 0–7 | 0 |
| B01a | 0 | 8.5/5 | 14.75/12 | 20.75/17 | 14.75/12 | 5.25–24 | 1 |
| B16 | 4 | 4.75 | 33 | 33.75 | 29 | 4–4.75 | 0.75 |
| B19a | 0 | 5 | 16 | 20.5 | 16 | 3.75–10.5 | 1 |
| B02 | 7 | 11.5 | 7.5 | 12 | 0.5 | 10.75–17.5 | 2.25 |
| B13 | 8 | 14.75 | 8 | 14.75 | 0 | 8.5–16 | 0.75 |
| B07 | 11.5 | 24.5 | 12 | 25 | 0.5 | 17.5–32 | 1.5 |
| B14 | 14.75 | 19.75 | 14.75 | 19.75 | 0 | 16–22 | 1 |
| B20a/B20b | 19.75 | 25 | 19.75 | 25 | 0 | 22–35.5; 22–38.5 | 8.25/3.75 |
| B08 | 7 | 11.5 | 20.5 | 25 | 13.5 | 7–12.5 | 0.75 |
| B18 | 5 | 9.5 | 20.5 | 25 | 15.5 | 12.25–19.5 | 2.75 |
| B09 | 0 | 6.5 | 27.25/24.5 | 33.75/31 | 27.25/24.5 | 1.5–9 | 0.75 |
| B09i (U) | 24.5 | 27.25 | 31 | 33.75 | 6.5 | —; 32–36.5 | 1.75 |
| B27 | 8.5/5 | 13.5/12.5 | 20.75/17 | 25.75/24.5 | 12.25/12 | 24–33.5; 24.25–35.5 | 4.5/3.75 |
| I00 | 25 | 33.75 | 25 | 33.75 | 0 | 35.5–44.5; 38.5–49 | 0.25/1.75 |
| B00/B31 | 0 | 4.75 | 29 | 33.75 | 29 | 38.25–47.5; 40.75–52 | 1/3 |
| B30 | 8.5/5 | 11/8.25 | 31.25/30.5 | 33.75 | 22.75/25.5 | 25–38.5; 25.75–43 | 5.75/7.25 |
| B03a | 13.5/12.5 | 17/17.25 | 25.75/24.5 | 29.25 | 12.25/12 | 33.5–38.75; 35.5–41.5 | 0.5/1.25 |
| B06a | 17/17.25 | 21.5/21.75 | 29.25 | 33.75 | 12.25/12 | 40.5–46; 43–50.5 | 1/3 |

The dependency-critical chain in both scenarios is the **8 December release gate → B13 → B14 → B20b → I00** (8 + 6.75 + 5 + 5.25 + 8.75 = 33.75 h, B20a/b delivered together). Characterization also feeds B13. I00 takes the X seat before B00/B31 in both cases; the scorer uses it during I00 verification. Public integration and native B07 remain the largest uncertainty.

**Resource witness.** For Plan U use the U intervals in the table, then run W → V → R → CI → L. Use the reservations below to resolve ties. Entries give start hours; durations come from the service table. CI begins immediately after R (or V when no review); serialize lead closeouts at booked finish minus L. B16 goes straight from its read to closeout. Q intervals are the unselected comparison. In U the B09i review uses the 35.5 slot on G or the reserved C seat.

```text
Q X  0 Char  →  1.5 B09  →  3.75 B19a  →  5.25 B01a  →  7 B08  →  8.5 B13
     10.75 B02  →  12.25 B18  →  16 B14  →  17.5 B07  →  22 B20  →  32.5 B27/R
     35.5 I00  →  37.75 B03a/R  →  38.25 B00/B31  →  40.5 B06a
Q G  4 B16  →  4.5 Char/R  →  7.75 B09/R  →  9.5 B19a/R  →  11.5 B08/R
     14.5 B13/R  →  16.5 B02/R  →  18.5 B18/R  →  20.5 B14/R  →  24 B27  →  25 B30
     29.5 B07/R  →  33.5 B03a  →  34.5 B20/R  →  43 I00/R  →  45 B06a/R
Q V  1.5 Char  →  4.5 B09  →  7.5 B19a  →  9.5 B08  →  11.5 B13  →  14.5 B02
     16.5 B18  →  18.5 B14  →  20.5 B01a  →  23.5 B07  →  29.5 B27  →  32.5 B20
     34.5 B03a  →  36.5 B30  →  38 I00  →  43 B06a  →  45 B00/B31
U X  0 Char  →  1.5 B09  →  3.75 B19a  →  5.25 B01a  →  7 B08  →  8.5 B13
     10.75 B02  →  12.25 B18  →  16 B14  →  17.5 B07  →  22 B20  →  24.25 B27
     25.75 B30  →  32 B09i  →  35.5 B03a  →  38.5 I00  →  40.75 B00/B31  →  43 B06a
U G  4 B16  →  4.5 Char/R  →  7.75 B09/R  →  9.5 B19a/R  →  11.5 B08/R
     14.5 B13/R  →  16.5 B02/R  →  18.5 B18/R  →  20.5 B14/R  →  29.5 B07/R  →  34.5 B27/R
     35.5 B09i/R  →  37.5 B20/R  →  40.5 B03a/R  →  47.5 I00/R  →  49.5 B06a/R
U V  1.5 Char  →  4.5 B09  →  7.5 B19a  →  9.5 B08  →  11.5 B13  →  14.5 B02
     16.5 B18  →  18.5 B14  →  20.5 B01a  →  23.5 B07  →  29.5 B27  →  34.5 B09i  →  35.5 B20
     37.5 B03a  →  40.5 B30  →  42.5 I00  →  47.5 B06a  →  49.5 B00/B31
```

**Makespan and contingency.** At the assumed admissions, V has 45.5 h of work in Q and 50 h in U. The first eligible fixture arrives at hour 1.5. The final verified package needs at least 0.25 CI + 0.25 merge. Continuous V bookings attain those lower bounds: **47.5 h Q, 52 h U** before buffer. The binding chain is the continuous V sequence above, 13.75 h Q / 18.25 h U beyond the dependency-only finish. That gap measures contention across the train.

**Shortening the binding chain**

- Dispatch the existing full-matrix workflow on the exact candidate and credit platform-neutral nodes only when the stamped JUnit names and passes each required case. Retain local native, grant and Windows-version-specific checks. The timing table estimates 4.75 h recoverable: local V falls to 40.75/45.25 h. The resulting V-based lower bounds are **42.75 h Q / 47.25 h U** (1.5 + remaining V + 0.5). Rebook queues, CI and reviews before using either as a delivery date.
- A writer’s exact-head green receipt can cover an eligible sandbox node when grant, interpreter and command match. Keep parent-red proof, required hosted CI and independent review. Count each avoided rerun only once.
- If a zero-RF fixture is ready, give it the next V slot. If it is blocked, move a ready disjoint check into the gap only if it clears before the critical fixture needs V. Recompute RF with the new order.

Reserve **30.25 working hours before promotion** in both cases: the prior B07 40 h allowance minus its 13 h clean path, plus the prior I00 12 h allowance minus 8.75 h. That is more than the 20% minimum (9.5/10.4 h) without claiming measured variance. Hold the promotion slot until the exact assembled head has a green CI and a fresh independent safety review. In Q book two fresh 0.5 h reviews in parallel on the same final SHA. ag.effort covers X-authored interactions; cx.effort covers ag-authored B27/B03a fixture and B30 freeze interactions, including their X consumers. Both receipts must cover their side of mixed-family changes. In U all implementation is X-authored and fresh ag.effort covers the train. In both cases CI takes 0.25 h alongside review, then the lead merges in 0.25 h. If either review queues, charge the delay before promotion. **Buffered Q: 78.5 h, Fri 18 Dec 15:30 KST. Buffered U: 83 h, Mon 21 Dec 12:00 KST.** These dates assume the stated working calendar and rates. If a gate becomes ready later, move the affected phase to the first verified window, rerun the forward pass with resource order, and consume available RF and then buffer before promising a date. For example, delaying the last V start by 8 h with no downstream slack costs 8 h of buffer. With no verified refill the affected finish is unbooked.

## Dispatch briefs and ownership

The **exact brief** is the following envelope with the row’s ID, scope, write list and expanded checks substituted verbatim. Use role file docs/roles/implementer.md and the named heading in 03-design.md. B16 uses docs/roles/reviewer.md in its evidence-only role. The “new” label marks a proposed path absent from a2641ecd. Commands give the literal path to use. The four draft modules are present on their recorded branches. Package tests below are work products unless identified as existing run-only checks.

> Role: writable implementer (B16: evidence reader). Package: {ID}. Read only your role, the package heading in 03-design.md, the cited contract and necessary source. Scope and expected output: {scope}. Own only {files} and the package test targets. First capture the failing assertion or existing control, then deliver the smallest green change. For a host-only failure, ask V to reproduce it on the parent before implementing. Verify: {checks}. Ask V for restricted tests, with the exact node and reason. Do no Git writes. Return a receipt within 600 UTF-8 bytes (2,000 only for a blocker): STATUS; changed paths; red/green command, rc and counts; NOT RUN and reason; evidence path, pin changes, blocker and next action. Keep full logs in the lane. Use an evidence reference for output that exceeds the cap. Stop on a design conflict.

**Local verification job card** (executed by the lead on V, zero peer starts): “Verify {head} for {ID} using {checks} on the named OS/Python/grant. Reproduce the parent failure if requested. Return rc, counts, unrun reasons and log reference within 1,000 UTF-8 bytes. Report unexpected writes; make no source or Git edits.”

**Independent review brief** (fresh family, docs/roles/reviewer.md): “Review {ID} at {head} against {design heading}. Inspect the attached scoped diff, red/green evidence and {safety, release or data-loss boundary named in the card}. Check the failure path and existing contracts. Return the repository’s scored-review frame within 2,000 UTF-8 bytes, with actionable SAFETY findings and file/node references. Make no edits.” For tool-free seats the lead supplies the complete sanitized packet by prompt file; port a review to another family only when it can inspect all necessary evidence. For promotion, the ID is the train and the scope is cross-package interactions on its exact final head.

For each pytest command use the project interpreter. A test node present in the design but absent from the base is a proposed red test. In existing test modules select eligible nodes on restricted seats and send the full module to V. V repeats affected cases on supported runners; run `python -m pyright` for code changes and required hosted CI on the proposed head. Dispatch only the row and envelope, never the entire schedule. The following batches are release windows, **not global barriers**. A lane starts at its booked time once its listed predecessors are green. Overlapping batches have disjoint active writers.

**Lead context allowance.** Per package reserve 600 bytes per writer turn, 1,000 bytes per V report (four for characterization, zero for B16), 2,000 bytes per independent review and 3,000 bytes for closeout. Include a 7,000-byte Q / 5,000-byte U promotion allowance. The six-batch ceilings total 135,400 bytes Q / 138,800 U. The U total removes two 600-byte probe receipts from the prior 133,400 bytes and adds 6,600 bytes for B09i (600 writer, 1,000 V, 2,000 review and 3,000 closeout). Review attachments go from disk to the peer without entering lead context. Record paths, hashes and byte counts in closeout and charge packet bytes to reviewer input. These byte ceilings exclude tool transcripts and do not convert directly to context tokens. Check the actual context meter at each exit.

### Batch 1 · Calibrate and establish controls

**Entry.** Confirm main contains the baseline and pin all four draft heads. Start the two X samples first. B16 and the combined draft review wait for measured G-5H headroom.

**Quota and context.** Q/U allocation: X ≤ 9 asks (8.1 pp at the illustrative 0.9 pp rate), G ≤ 4 asks in U, at most five per rolling five hours across all batches. Apply the measured per-ask weekly cap and short-window margin at every start. C/F/3P planned spend is zero. Lead allowance 35.2 kB Q / 34.0 kB U.

**[Characterization](03-design.md#characterization)** · cx.effort. Replay each captured module before touching expectations. Compare ordered effects, bytes, argv and claim state. Preserve the test pinning false release when the Job Object is missing. Report each PR separately. V replays each draft on its own head. Send one combined independent review with four head-to-file mappings after G-5H opens.

- Own draft `tests/communication/package/test_ask_refactor_contract.py`, draft `tests/communication/adapters/test_native_delivery_characterization.py`, draft `tests/communication/package/test_release_flow_characterization.py`, draft `tests/communication/bridge/test_orphan_settlement_characterization.py`, `changelog.d/b24.md`.
- Verify: `python -m pytest tests/communication/package/test_ask_refactor_contract.py tests/communication/adapters/test_native_delivery_characterization.py tests/communication/package/test_release_flow_characterization.py tests/communication/bridge/test_orphan_settlement_characterization.py -q -p no:cacheprovider` On each individual draft run that same command with only its owned module. Run the four-path form on the assembled candidate.

**[B09](03-design.md#b09-quota-source)** · cx.effort · Plan U (X-authored, offline fixtures only). Seed stale zero, incomplete rows and foreign account before touching capture. Deliver bound capture, the shared freshness verdict, the quota gate, diag and peer-selected G3. Observe one fake G3 start on stale zero. Exercise explicit scope and pools at the quota gate and preserve compatibility with the existing ask call. B09i owns normal-entry integration after B07 and B09 close.

- Own `peerhub/extensions/quota_capture.py`, `peerhub/extensions/quota_read_model.py`, `peerhub/extensions/quota_refusal.py`, `peerhub/extensions/diag_quota.py`, `peerhub/extensions/quota_probes/claude.py`, `peerhub/extensions/quota_probes/agy.py`, `tools/quota_report.py`, `tools/live_gate.py`, new `tests/communication/observation/test_bound_quota_capture.py`.
- Verify: `python -m pytest tests/communication/observation/test_bound_quota_capture.py -q -p no:cacheprovider`

**[B19a](03-design.md#b19-wait)** · cx.effort. Pin foreign/missing-store show and commit-fault marker suppression first. Deliver scoped full lookup, one human terminal marker and the background batch recipe.

- Own `peerhub/cli/guide.py`, new `peerhub/cli/job_views.py`, new `peerhub/cli/terminal_marker.py`, `peerhub/cli/batch_cmd.py`, new `tests/communication/e2e/test_wait_job_views.py`.
- Verify: `python -m pytest tests/communication/e2e/test_wait_job_views.py -q -p no:cacheprovider`

**[B16](03-design.md#b16-hosted-budget)** · ag.standard. Check the supplied last ten post-sharding PR and ten main runs against the 900 s rule. Give eligible numerator/denominator, queue-to-completion seconds per run and unknowns in the #571 handoff. Lead supplies `gh run list --workflow ci.yml --event pull_request --limit 10` and `gh run list --workflow ci.yml --event push --branch main --limit 10`, then `gh run view RUN_ID --json jobs,headSha,event,createdAt` per actual ID. Record gaps in the eligible sample.

- Own the B16 evidence section of the existing #571 lane handoff only (no repository file).
- Verify: Use the lead-supplied CI run and job JSON. Independently recompute queue-to-completion from createdAt to last completedAt; check event, branch, SHA and release-sized job coverage for every row. Report count/20 and all over-900-second runs.

**[B01a](03-design.md#b01-tool-contract)** · cx.effort. Reject skipped and denied operations first. Deliver the shared validator and binding/grant matrix. Record the seven control results separately from available evidence. Live qualification for both ag grants is deferred to #686 under Plan U.

- Own new `tools/tool_probe_evidence.py`, planned `docs/adapters/evidence/tool-probe/<binding>-<grant>.json`, new `tests/tools/test_tool_probe_evidence.py`.
- Verify: `python -m pytest tests/tools/test_tool_probe_evidence.py -q -p no:cacheprovider` Report the evidence against the seven installed-grant controls in 05-contracts.md and publish unattempted cells.

**Lead closeout order.** B16 → Characterization → B09 → B19a → B01a. Use the booked finish hours for ordering across batches.

**Exit.** Report the first verified output, capture replays, marked quota samples and grant evidence.

**Rollback.** Hold the affected capture or grant and its dependents. Preserve the false-release characterization and retain the original four heads.

### Batch 2 · Replay, permission facts and provenance

**Entry.** Use the accepted characterization for B02, B08 and B13. B13 also needs the 8 December gate. B18 needs B19a’s scoped lookup.

**Quota and context.** Q/U allocation: X ≤ 9 asks (8.1 pp at the illustrative 0.9 pp rate), G ≤ 4 asks, at most five per rolling five hours across all batches. Apply the measured per-ask weekly cap and short-window margin at every start. C/F/3P planned spend is zero. Lead allowance 29.4 kB.

**[B08](03-design.md#b08-capture)** · cx.effort. Replay the long cx fixture and the retired-ID boundary. Deliver a same-stream report-only hint on incomplete capture. Assert one total start on successful replay.

- Own new `peerhub/cli/ask_capture_hint.py`, `tests/communication/test_reply_past_cap.py`, new `tests/communication/adapters/test_tool_output_capture.py`.
- Verify: `python -m pytest tests/communication/adapters/test_tool_output_capture.py -q -p no:cacheprovider` Also run `python -m pytest tests/communication/test_reply_past_cap.py -q -p no:cacheprovider`.

**[B13](03-design.md#b13-release-provenance)** · cx.effort. Make planless direct/local verification and a mismatched second suite fail before publish. Verify protected topology, effective merge and every suite on both routes.

- Own `tools/release_ci.py`, `tools/release_flow.py`, `tests/communication/package/test_release_publish.py`, new `tests/communication/package/test_release_provenance_routes.py`.
- Verify: `python -m pytest tests/communication/package/test_release_provenance_routes.py -q -p no:cacheprovider` Also run `python -m pytest tests/communication/package/test_release_publish.py tests/communication/package/test_release_flow_characterization.py -q -p no:cacheprovider`.

**[B02](03-design.md#b02-cc-rules)** · cx.effort. Pin missing, present, inaccessible, same-checkout and replay cases. Deliver the worker-local fact and copy recipe on evidenced denial. Test full batch-row propagation. Hand compact fields to I00. Send replay, starts and permission-copy effects to a fresh ag.effort reviewer before handing ask.py to B07.

- Own `peerhub/extensions/ask.py`, `peerhub/extensions/adapters/cc.py`, `peerhub/extensions/batch.py`, `docs/adapters/cc.md`, new `tests/communication/adapters/test_cc_rules.py`.
- Verify: `python -m pytest tests/communication/adapters/test_cc_rules.py -q -p no:cacheprovider`

**[B18](03-design.md#b18-receipt-budget)** · cx.effort. Pin the three UTF-8 goldens and overflow recovery before changing the writer. Deliver the bounded single-result receipt, evidence locator, peer-routing sentence and 2,000-byte hand-back template.

- Own new `peerhub/cli/ask_receipts.py`, `docs/roles/implementer.md`, `docs/collaboration.md`, new `tests/communication/package/test_receipt_budget.py`, new `tests/communication/package/test_ask_machine_output.py`.
- Verify: `python -m pytest tests/communication/package/test_receipt_budget.py tests/communication/package/test_ask_machine_output.py -q -p no:cacheprovider`

**Lead closeout order.** B08 → B13 → B02 → B18. Use the booked finish hours for ordering across batches.

**Exit.** Report release-proof, permission-copy and receipt reviews, plus the replay start count. Hand ask.py to B07 and the release file to B14.

**Rollback.** Hold the affected producer and dependent slots; the lead can revert its isolated train change after checking consumers.

### Batch 3 · Release refs and orphan safety

**Entry.** Require B13 and the December release gate for B14. Require B02 and the false-release characterization for B07. Book native V and independent reviews.

**Quota and context.** Q/U allocation: X ≤ 8/9 asks (7.2/8.1 pp at the illustrative 0.9 pp rate), G ≤ 2/3 asks, at most five per rolling five hours across all batches. Apply the measured per-ask weekly cap and short-window margin at every start. An approved C review can substitute for the B09i G review; F/3P planned spend is zero. Lead allowance 16.8 kB Q / 23.4 kB U.

**[B14](03-design.md#b14-release-resume)** · cx.effort. Make the G8 ancestry/evidence and blocking cases red on the shipped validator. Replace the empty-lease push with POST and exact ref/SHA verification on HTTP 422. Preserve both G3 diagnostics and regenerate the seal.

- Own `tools/release_flow.py`, `docs/m1_spec/tools/validate_package.py`, `docs/m1_spec/MANIFEST.json`, `docs/m1_spec/SHA256SUMS.txt`, `docs/m1_spec/PACKAGE_VALIDATION.txt`, `tests/communication/package/test_release_flow.py`, `tests/communication/package/test_rel_validator_evidence.py`, new `tests/communication/package/test_candidate_ref_lifecycle.py`.
- Verify: `python -m pytest tests/communication/package/test_candidate_ref_lifecycle.py -q -p no:cacheprovider` Run `python docs/m1_spec/tools/seal_package.py` after the validator edit, then `python -m pytest tests/communication/package/test_release_flow.py tests/communication/package/test_rel_validator_evidence.py tests/communication/package/test_release_flow_characterization.py -q -p no:cacheprovider`.

**[B07](03-design.md#b07-orphan-proof)** · cx.effort. Reproduce false release, then flip the characterization test to require a durable hold. Deliver a1.1 tri-state and same-handle zero proof, a1.2 receipt, a1.3 fenced preview/apply and one health count. Supply native gate and loss-of-handle evidence.

- Own `peerhub/extensions/bridge_ledger.py`, `peerhub/extensions/liveness.py`, `peerhub/extensions/bridge_recovery.py`, `peerhub/extensions/ask.py`, `peerhub/extensions/win_job.py`, new `peerhub/cli/ask_hold.py`, `peerhub/cli/monitor.py`, `peerhub/cli/diag_cmd.py`, draft `tests/communication/bridge/test_orphan_settlement_characterization.py`, `tests/communication/package/test_orphan_deadline.py`, new `tests/communication/package/test_orphan_operator_exit.py`.
- Verify: `python -m pytest tests/communication/package/test_orphan_deadline.py tests/communication/package/test_orphan_operator_exit.py -q -p no:cacheprovider` Also rerun `python -m pytest tests/communication/bridge/test_orphan_settlement_characterization.py -q -p no:cacheprovider`. V runs the native last-handle, still-open gate, restore and concurrent sweep/override cases on capable Windows.

**[B09i](03-design.md#b09-quota-source)** · cx.effort · Plan U. Dispatch after B07 and B09 close. Reproduce the red case offline through `main ask` with a registered Claude runtime override. At the quota gate the call supplies `cc`, `[]` and no account scope, so the matched, complete, current zero cannot be evaluated. The red fixture intercepts the gate call and fails on the empty pool list. Pass resolved scope and a separate gate-only pool list to `refuse_blocked_pool`. Preserve the refusal recording inputs and apply the omitted-scope rule if resolution fails. V runs the three B09i entry regressions in the design. Request a fresh independent safety review from any available family, with ag preferred and cc when ag is out.

- Own `peerhub/extensions/ask.py`, the three B09i tests (`test_confirmed_zero_through_ask_entry`, `test_override_refusal_not_recorded`, `test_unresolved_scope_through_ask_entry`) in `tests/communication/observation/test_bound_quota_capture.py`, and the one-line `**_` signature addition to the `block` fake in `tests/communication/package/test_compact_ask.py`. Keep the fresh plan exhaustion pin unchanged.
- Verify: `python -m pytest tests/communication/observation/test_bound_quota_capture.py tests/communication/package/test_compact_ask.py -q -p no:cacheprovider`

**Lead closeout order.** B14 → B07 → B09i. Use the booked finish hours for ordering across batches.

**Exit.** Report G3/G8 evidence, HTTP-422 behavior, the seal and native fence/override receipts.

**Rollback.** Stop promotion on any ref mismatch or uncertain process settlement. Keep the hold and prior release path until the corrected head passes. Preserve durable operator evidence and leave remote refs intact during rollback.

### Batch 4 · Release summaries and isolated test roots

**Entry.** Take release_flow.py after B14. Use the U reservations for B27 and B30.

**Quota and context.** Q/U allocation: X ≤ 4/6 asks (3.6/5.4 pp at the illustrative 0.9 pp rate), G ≤ 4/2 asks, at most five per rolling five hours across all batches. Apply the measured per-ask weekly cap and short-window margin at every start. C/F/3P planned spend is zero. Lead allowance 19.6 kB.

**[B20a/B20b](03-design.md#b20-lead-output)** · cx.effort. Pin two-file summary order and no partial output first. Ship review grammar, SAFETY writer handoff and the six pure parse_tool_summary cases. Give I00 the review entry contract. B20a owns the review entry contract consumed by I00. B20b delivers the pure parser in release_flow.py after B14; call it directly in all six tests. The caller-side local runner stays parked.

- Own new `peerhub/cli/review.py`, `docs/roles/reviewer.md`, `docs/release-workflow.md`, `tools/release_flow.py`, new `tests/communication/package/test_lead_output_contract.py`.
- Verify: `python -m pytest tests/communication/package/test_lead_output_contract.py -q -p no:cacheprovider`

**[B27](03-design.md#b27-test-isolation)** · ag.effort (U: cx.effort). Force base-directory allocation to fail on the named pure pilot. Remove the three unconditional fixture edges, preserve real isolated roots for disk users and compare collection and outcomes. Have V run `python -m pytest tests/communication/package/test_test_environment_isolation.py::test_user_config_poisoned -q -p no:cacheprovider` on Windows, including with HOME unset and a poisoned user-config sentinel. Repeat with HOME unset and USERPROFILE and APPDATA pointing at isolated sentinel paths using the same node with `-n 2 --dist=each` so both xdist workers execute it. Require sentinel_reads=0 on each worker. The fresh reviewer checks this data-loss boundary (cx.effort for ag authorship, ag.effort for cx authorship).

- Own `tests/conftest.py`, new `tests/communication/package/test_test_environment_isolation.py`.
- Verify: `python -m pytest tests/communication/package/test_test_environment_isolation.py -q -p no:cacheprovider` Also run `python -m pytest tests/communication/diag/test_diag_plan_load.py::test_failed_cpu_reads_stay_unknown_when_no_core_count_is_available -q -p no:cacheprovider`; compare `python -m pytest tests --collect-only -q -p no:cacheprovider` before and after on V.

**[B30](03-design.md#b30-library-freeze)** · ag.effort (U: cx.effort). Compare the documented frozen set to the four-root import closure, then record its 26 modules and reopening rule. Preserve imports.

- Own `docs/STATUS.md`, new `tests/continuity/test_library_freeze_docs.py`.
- Verify: `python -m pytest tests/continuity/test_library_freeze_docs.py -q -p no:cacheprovider` Also run `python -m pytest tests/continuity/test_m2_m3_exit_gates.py -q -p no:cacheprovider`.

**Lead closeout order.** B27 → B20a/B20b → B30. Use the booked finish hours for ordering across batches.

**Exit.** Report both B20 slice results, the user-config sentinel, frozen-set coverage and the conftest.py handoff.

**Rollback.** Keep B03a blocked on a failed isolation check. Hold the B20a integration slot if its grammar fails.

### Batch 5 · Scratch qualification and public integration

**Entry.** Start B03a after B27 and B01a. I00 requires all producers listed in the schedule. Start I00 before giving X to the scorer.

**Quota and context.** Q/U allocation: X ≤ 4 asks (3.6 pp at the illustrative 0.9 pp rate), G ≤ 2 asks, at most five per rolling five hours across all batches. Apply the measured per-ask weekly cap and short-window margin at every start. C/F/3P planned spend is zero. Lead allowance 14.4 kB.

**[B03a](03-design.md#b03-cx-scratch)** · ag.effort (U: cx.effort). Pin repo/reparse rejection and stale/unset parent fallback. Use plain mkdir only under an already-granted external parent. Qualify the actual writable cx grant by real tmp_path and fresh-child nonce reopen, or report it unqualified.

- Own `tests/conftest.py`, new `tests/communication/package/test_cx_scratch.py`.
- Verify: `python -m pytest tests/communication/package/test_cx_scratch.py -q -p no:cacheprovider`

**[I00](03-design.md#i00-public-integration)** · cx.effort. Start with the help-manifest negative case. Wire B19a show/markers, B08 hint, B18 receipt, B20a review, B07 hold/override and B02 fields through real parser and store selection. Exercise missing-store behavior and freeze the approved inventory and pins. For the B20a slot, exercise the review entry through the real parser. The B20b parser has no public CLI slot.

- Own `peerhub/cli/app.py`, `peerhub/cli/ask_cmd.py`, `docs/implementation/command_inventory.json`, `tests/golden/cli/help/`, `tests/communication/architecture/test_arch_extension_graph.py`, `tests/continuity/test_m2_m3_exit_gates.py`, `docs/requirements.md`, new `tests/communication/package/test_integration_manifest.py`.
- Verify: `python -m pytest tests/communication/package/test_integration_manifest.py -q -p no:cacheprovider` Run `python -m pytest tests/communication/architecture/test_arch_extension_graph.py tests/continuity/test_m2_m3_exit_gates.py -q -p no:cacheprovider` and the normal-entry nodes listed under I00 in 03-design.md, including the held receipt and missing-store override.

**Lead closeout order.** B03a → I00. Use the booked finish hours for ordering across batches.

**Exit.** Report the normal-entry matrix and the real-grant scratch result. Retain each unrun slot or pending grant explicitly.

**Rollback.** Keep the previously qualified fixture and withhold the public integration candidate if an entry point or help pin regresses.

### Batch 6 · Permission guidance, measurement and promotion

**Entry.** B06a consumes B01a and the B03a result. B00/B31 can use X once I00 releases the writer. Book promotion separately after all required receipts.

**Quota and context.** Q/U allocation: X ≤ 6/5 asks (5.4/4.5 pp at the illustrative 0.9 pp rate), G ≤ 2 asks, at most five per rolling five hours across all batches. Apply the measured per-ask weekly cap and short-window margin at every start. C/F/3P planned spend is zero. Lead allowance 20.0/18.0 kB.

**[B00/B31](03-design.md#b00-collaboration-scorer)** · cx.effort. Start with unmarked, ambiguous-join, reset and restore fixtures. Deliver a read-only scorer with coverage, joined bytes per dispatch/verified reply and strict token deltas per uniquely merged task stream.

- Own new `tools/collaboration_score.py`, `peerhub/extensions/ask_budgets.py`, new `tests/tools/test_collaboration_score.py`, new `tests/communication/unit/test_meter_delta.py`.
- Verify: `python -m pytest tests/tools/test_collaboration_score.py tests/communication/unit/test_meter_delta.py -q -p no:cacheprovider`

**[B06a](03-design.md#b06-tool-routing)** · cx.effort. Pin shipped ag wording first. Deliver the cx literal and card, adjust temp guidance only on B03a evidence, and defer the static ag text to the qualification results in #686. Regenerate affected guidance and compare installed ask and batch briefs.

- Own `AGENTS.md`, `peerhub/config_data/model-defaults.toml`, `peerhub/config_data/lessons.toml`, `peerhub/extensions/adapters/ag.py`, `peerhub/extensions/adapters/cx.py`, `docs/model-profiles/`, `docs/lessons.md`, `docs/adapters/cli-options.md`, new `tests/communication/package/test_tool_routing.py`.
- Verify: `python -m pytest tests/communication/package/test_tool_routing.py -q -p no:cacheprovider` Use `python -m tools.render_model_profiles` and the render command in docs/lessons.md, then `python -m tools.render_model_profiles --check` and `python -m pytest tests/communication/e2e/test_cli_lessons.py::test_lessons_generation_drift -q -p no:cacheprovider`.

**Lead closeout order.** B06a → B00/B31. Use the booked finish hours for ordering across batches.

**Exit.** Report actual joined bytes and token coverage, pool debit, elapsed time, review/merge heads, open holds and buffer consumed. Promote only the assembled, green and reviewed head.

**Rollback.** Retain prior qualified guidance and train head. A failed promotion review returns the affected slice to its owner; keep main at the last accepted head.

## Four open draft PRs

Use the owner's PR numbers and the locally retained branch tips below. At kickoff the lead checks current base, draft state and head before updating any branch. Keep the four PR histories. One peer owns the characterization worktree and verifies one branch at a time; the lead alone switches clean branch snapshots and assembles the combined candidate. The other packages get independent worktrees from origin/main. Rebase each draft's delta onto the current base, preserve its original capture SHA in the PR, and keep its test file as a separate changeset. Do not regenerate expectations from the new output.

| Draft | Decision and evidence to retain |
|---|---|
| #677 B24 · 2b562e50 | Keep and rebase the native tape and its existing changelog.d/b24.md. Recheck argv, drains, terminal proof and process-call order. |
| #678 B25 · 68d81e67 | Keep and rebase the release tape. Compare state bytes and ordered remote effects; select_ci is stubbed in its publish trace. B14 changes the separate real dispatch pin. |
| #679 B29 · fef6153b | Keep and rebase the ledger tape. Require the passing test pinning false release on the parent when the Job Object is missing. B07 owns its reviewed transition to requiring a durable hold. |
| #680 B23 · 2ce38fc3 | Keep and rebase the ask tape. Assert replay, output bytes and start counts against normal entry before B02 edits ask.py. |

Merge drafts in the listed order after checks on their actual heads. A changed upstream observation requires a red replay and a named semantic difference reviewed with the owning feature. Redo only the case whose fixture is proven obsolete. Do not silently bless the new bytes.

## Admission, stop rules and lead handoff

1. **Local load.** Use one heavy V job on the 12-CPU host. Before another local process starts, check measured CPU and projected available RAM after its peak allocation. Pause at 80% CPU, unknown load or ≤6 GB projected free RAM. If RSS is unknown, start one process and measure again. Cloud writers release their seat during V and review. Use hosted CI for full matrices.
2. **Stall or lost reply.** At twice the median settled ask duration for the same profile/class (use the latest ten comparable observations), inspect scoped status once. With no comparable median, inspect once at the recorded dispatch deadline. Check the terminal response, diff and V receipt before requesting more output. Replay a settled request under its original identity. For a stopped stream with incomplete output, use one new request ID on that stream for a report-only handback. An uncertain invocation stays fenced.
3. **Quota refusal.** If quota_blocked arrives mid-ask, establish terminal settlement and inspect partial effects first. Never replace an uncertain writer. Once settled, refresh both affected windows and their reset instants. Resume the same stream after admission, or hand verified state to the named eligible fallback. Hold dependents while the change is unsettled; rebook any review to preserve family independence.
4. **CI or design failure.** Classify the first red on the exact SHA. Retry a transient infrastructure failure once on that SHA; retain both run IDs. Send repeated failures to V with a minimal reproduction. For an unexpected safety effect or design conflict, freeze dependents, capture the failing case and revise and review the design before resuming test-first implementation. No automatic timeouts or broader permission grants.
5. **Overrun.** When elapsed working time since writer start exceeds 1.3 × the package’s booked start-to-close interval, freeze new dependent starts, recompute resource bookings, quota and buffer, and report to the owner. Report a safety hold or missed critical appointment immediately.
6. **V outage.** Fence the local run on reboot, a run exceeding twice its booked V time, or a mid-run breach of the RAM floor. Partial output and stale-head results cannot close a package. For a lost receipt check the scoped process, exact SHA and terminal log once under rule 2. After settlement, recover a complete matching receipt or rerun the same head on a healthy host. Rebook if the candidate has changed. Debit recovery time to buffer. Below 8 h of buffer, notify the owner and move eligible platform-neutral checks to hosted CI. Keep grant/native-dependent merges on hold until their exact checks pass.
7. **Lead handoff.** At each batch exit report actual versus forecast asks, cost, V and review evidence, elapsed time, remaining float and next action. At 100–115k context save a checkpoint and clear at the nearest safe batch boundary before 130k, even mid-batch if needed. Save base and head per PR/worktree, lead and task identity, stream/request IDs, observed effects, red/green and NOT RUN receipts, review and CI heads, active fences, merge order and next action. Include dated KST reset instants, sample timestamps, LEFT, calibrated pp/ask by class/window, load, resource bookings and remaining buffer. Keep raw logs by reference. The incoming lead reconciles pending work against the store, worktrees and hosted heads before dispatch.

## Phase D execution plan

**Completion status (2026-12-07).** Phase D is complete and shipped in v0.32.0 (PR #735): D1 (#727), D2 (#732), D3 (#729), D4 (#728), D5→D8 (#730, #705 closed), D7 (workspace-env #46), D9a (#733), D10 (#734), D11 (#731), and #726 (#736); ledger rows 110–115 recorded. The schedule, cost and score tables below are the pre-kickoff r13 baseline.

This plan schedules the [Phase D packages](03-design.md#phase-d-packages). The Phase C operating agreement and [stop rules](#admission-stop-rules-and-lead-handoff) still apply, with these later owner rules:

- **Row 96.** Reviews are CI only, except one independent review each for D1 and D10.
- **Row 104.** The lead only manages.
- **Row 105.** Dispatch every ready package, within load.
- **Row 106.** Auto-merge.
- **Row 107.** The other workspace has quota priority.
- **Row 109.** Holds defer execution only.

**What M1 gates.** M1 is 09:00 KST on 8 December. It gates execution of #605 (D9a) and of #620 and #629 (D10), nothing else. B13 and B14 shipped in v0.31.0.

**Kickoff observations** (`peerhub diag --plan` and `diag quota --json`, 7 Dec, balance date **7 Dec 2026 13:42 KST**).

| Pool | LEFT | Reset (KST) |
|---|---:|---|
| X-7D | 41% (fast) | 10 Dec 17:47 |
| G-5H | 100% (fast) | 7 Dec 18:00 (refilled) |
| G-7D | 50% (fast) | 13 Dec 11:13 |
| C-7D | 17% (hold) | 8 Dec 22:00 |
| 3P-7D | 0% | 10 Dec 09:23 |

**Free RAM samples** against the 6 GB floor and the **≥ 8 GB per start** admission check:

| Time (KST) | Free RAM | Source |
|---|---:|---|
| 10:44 | 2.3 GB | `diag --plan` |
| 10:49 | 0.9 GB | Round 1 review |
| 11:10 | 6.0 GB | Round 2 review |
| 11:15 | 6.6 GB | `diag --plan`, r6 |
| 12:05 | 4.4 GB | Round 6 review |
| 13:18 | 9.1 GB | `diag` (Band B) |
| 13:26 | 7.9 GB | `diag --plan` (Band C, < 8 GB; 8 min after 13:18) |
| 13:42 | 13.8 GB | `diag` (r11 review; single Band A sample, X 41%, C 17%, 3P 0%) |

Another workspace's job held the memory under the New World RAM pact (expected to end with its "done" notice around 14:00–15:00 today, 7 Dec). Band A requires two samples ≥ 10 minutes apart at ≥ 12 GB, and every new peer start requires ≥ 8 GB free (no 7.5 GB exception); 13:42 (13.8 GB) is one Band A reading, and 13:18 (9.1 GB) + 13:42 (13.8 GB) are two ≥ 8 GB readings ≥ 10 minutes apart.

### Memory-hold degraded mode

Every local process counts against the floor: writers, qualification asks, ag probes and reviewers, and local V runs. D9a writes nothing outside the workspace. Each is assumed to peak at 1.5 GB. This figure is unmeasured; read it from `diag --plan` load on the first start and recompute the bands.

| Band | Free RAM | Admitted at once | V |
|---|---|---|---|
| A | ≥ 12 GB | Three peer processes plus one V (6 + 4 × 1.5) | Focused local V |
| B | 8–12 GB | One peer process (≥ 8 GB free required for every start) | Exact-SHA CI only |
| C | < 8 GB | No peer starts. The lead continues D0, D8 and review-packet preparation. | Exact-SHA CI on PRs already open |

**Current expectation: Band B/A pending the second ≥ 12 GB sample and the New World pact "done" notice.**

- **Changing bands.** Move up a band after two samples at least 10 minutes apart, taken at lead action boundaries with no polling loop. Move down at once.
- **Waiting.** No end time is known for the other job. Ask its lead at the next pact contact (row 107). If the band is still C after one working hour, report to the owner with the Band B forecast.

### Dependency pass

Service hours are **09:00–18:00 KST** (9 h/day) from the actual kickoff **K = merge of PR #719, assumed Mon 7 Dec 15:00 KST**. Peer asks run unattended and are allowed to complete outside service hours (the actual finish is taken from the receipt); the lead merges in service hours (09:00–18:00 KST). If K moves, M1 (Tue 8 Dec 09:00 KST) and quota resets stay fixed; only pre-M1 work shifts, so at K = Mon 7 Dec 15:00 KST, M1 falls at **m = 3.0** service hours (Mon 15:00–18:00). Owner direction: finish all funded work before the quota resets, **X-7D first** (resets Thu 10 Dec 17:47 KST).

Every edge is a code or file dependency:

- **D1 → D10:** `tools/release_ci.py`, `test_release_ci.py` and `docs/requirements.md`.
- **D4 → D10:** D10's ref deletion changes the ordered effects pinned at `test_release_flow_characterization.py:331`.
- **D5 → D8:** the decision record needs the verdict.

`release_flow.py` never calls `find_candidate_run`, so D1 does not precede D4. D11 (#720) has no edge: it touches only monitor files and needs no registry row.

**Schedule constraints.** At most three concurrent peer processes once the New World RAM pact ends (1 peer while the pact is active, until its "done" notice ~14:00–15:00 today; then 3), free RAM ≥ 8 GB per start, one local verification slot (`V ≤ 1`), one lead slot (`L ≤ 1`), owner holds on `#605`/`#620`/`#629` until M1 (Tue 8 Dec 09:00 KST, `m = 3.0`), and contiguous wall-clock booking of every single live ask (including D3's qualification ask). The hypothetical on-time/slipped/boundary kickoff regimes and their witnesses were removed in r12 after the r11 review and the passing of the `m = 3.5` (13:30 Mon) cutoff.

The dependency columns use `m = 3.0`. The leveled columns are derived from a forward pass and a resource-constrained backward pass on the single K = Mon 7 Dec 15:00 KST schedule (Band A), measured in service hours (with overnight unattended peer work completing before Tue 09:00 = 3.0 h).

| WU | Scope | Seat | o / m / p | Predecessors | ES | EF | Leveled ES–EF | Leveled LF (TF) |
|---|---|---|---|---|---:|---:|---|---|
| D0 | Close 22 close-candidates | lead | 0.5 / 1 / 2 | — | 0 | 1.0 | 0–1.0 | 2.5 (1.5) |
| D1 | #716, #695 (W 1.5, V 0.5, R 0.5, CI + L 0.5) | X1, G review | 2 / 3 / 6 | — | 0 | 3.0 | 0–3.5 | 3.5 (0) |
| D4 | #689 (W 1.5, V 0.5, CI + L 0.5) | X3 | 1.5 / 2.5 / 5 | — | 0 | 2.5 | 0–3.0 | 3.0 (0) |
| D3 | #714 plus contiguous grant qualification ask (W 1.5, V 0.5, qual 1.0, CI + L 0.5) | X2 | 2 / 3.5 / 8 | — | 0 | 3.5 | 0–4.5 | 4.5 (0) |
| D11 | #720 monitor dashboard (W 3 × 0.75, V 0.75, CI + L 0.5; see [the estimate](02-analysis.md#720-data-sources)) | X1 | 2.5 / 3.5 / 8 | — | 0 | 3.5 | 1.5–5.0 | 5.0 (0) |
| D5 | #705 evaluation, read-only | X3 | 0.75 / 1 / 2 | — | 0 | 1.0 | 1.5–2.5 | 2.5 (0) |
| D2 | #694 (W 0.5, V 0.5, CI + L 0.5) | X3 | 1 / 1.5 / 3 | — | 0 | 1.5 | 2.5–4.0 | 4.0 (0) |
| D8 | Record the D5 decision | lead | 0.75 / 1 / 2 | D5 | 1.0 | 2.0 | 5.25–6.25 | 6.25 (0) |
| D7 | WE-#42 (W 1.5, V 0.5, CI + L 0.25) | X2 | 1.5 / 2.25 / 4.5 | — | 0 | 2.25 | 3.0*–5.25 | 5.25 (0) |
| D10 | #620 items 1 and 5, #629 item 3 (W 1.5, V 0.5, R 0.5, CI + L 0.5) | X3, G review | 2 / 3 / 6 | M1, D1, D4 | 3.5 | 6.5 | 3.5–6.75 | 6.75 (0) |
| D9a | #605: three G probes (read-only quote, 3 × 0.5), X W 1.5, V 0.25, CI + L 0.5 | G, then X1 | 2.5 / 3.75 / 7 | M1 | 3.0 | 6.75 | 3.0–7.25 | 7.25 (0) |
| D9b (closed out) | #686: G 2 × 0.5 (PR #721, 2 G starts; 3P parked E4) | G | — | — | — | — | done | done |

*\* `D11 W` (Mon 16:30–18:45), `D3 qual` (Mon 18:00–19:00) and `D7 W` (Mon 19:00–20:30) complete unattended outside service hours before `Tue 09:00` (`3.0` service h).*

**X→G routing re-evaluation (r11).** No existing X-authored Phase D package moves to G: D1/D10/D2/D3/D4/D5/D7 are release, safety, cx-only, cc-only or cross-repo, and moving D11 or D9a write to G would contend with G's critical-path slots while X-7D (41%) needs only ~16% of headroom. Ex-D12 (`ag.standard`) moved to `#723` and ex-D13 (`cc`) moved to `#722` (`05-contracts.md:23` prohibits transferring qualification to `ag.effort`).

**Single actual schedule (K = Mon 7 Dec 15:00 KST, M1 = Tue 8 Dec 09:00 KST = 3.0 service h).**
- **Critical chain (resource-constrained):** `D1 W → D1 V → D4 V → D4 L → D1 L → D2 L → D3 L → D11 L → D7 L → D8 → D10 L → D9a L` (with `D5 → D2 W` feeding `D2 L`, `D3 qual → D7 W → D7 V` feeding `D7 L`, `D10 W → D10 V → D10 R` feeding `D10 L`, and `D9a probes → D9a W → D9a V` feeding `D9a L`), finishing at **`K + 7.25` service h = Tue 8 Dec 13:15 KST** (well before the X-7D reset Thu 10 Dec 17:47 KST).
- **Float (resource backward pass):** **D0 has 1.5 h float** (`Lead` idle `1.0–2.5` while `D1/D4/D3` run W and V). Every other funded package has **0 h** resource-constrained float because `V` (`1.5–3.0`, `3.0–4.75`, `5.0–5.5`, `6.0–6.25`) and `Lead` (`2.5–7.25`) form a continuous chain to `7.25 h`.

```text
K = Mon 7 Dec 15:00 KST (service 09:00–18:00; M1 = Tue 09:00 = 3.0 h; peers <= 3, V <= 1, L <= 1)
X1    Mon 15:00–16:30 D1 W -> Mon 16:30–18:45 D11 W (3x0.75, unattended) -> Tue 10:30–12:00 D9a W
X2    Mon 15:00–16:30 D3 W -> Mon 18:00–19:00 D3 qual (contiguous, unattended) -> Mon 19:00–20:30 D7 W (unattended)
X3    Mon 15:00–16:30 D4 W -> Mon 16:30–17:30 D5 -> Mon 17:30–18:00 D2 W -> Tue 09:30–11:00 D10 W
G     Mon 17:00–17:30 D1 R -> Tue 09:00–09:30 D9a p1 -> Tue 09:30–10:00 D9a p2 -> Tue 10:00–10:30 D9a p3 -> Tue 11:30–12:00 D10 R
V     Mon 16:30–17:00 D1 V -> Mon 17:00–17:30 D4 V -> Mon 17:30–18:00 D3 V -> Tue 09:00–09:30 D2 V -> Tue 09:30–10:15 D11 V -> Tue 10:15–10:45 D7 V -> Tue 11:00–11:30 D10 V -> Tue 12:00–12:15 D9a V
Lead  Mon 15:00–16:00 D0 -> Mon 17:30–18:00 D4 L -> Tue 09:00–09:30 D1 L -> Tue 09:30–10:00 D2 L -> Tue 10:00–10:30 D3 L -> Tue 10:30–11:00 D11 L -> Tue 11:00–11:15 D7 L -> Tue 11:15–12:15 D8 -> Tue 12:15–12:45 D10 L -> Tue 12:45–13:15 D9a L
```

### Schedule estimate

PERT is computed per governing path on the actual schedule (`K = Mon 7 Dec 15:00 KST`, `m = 3.0 h` fixed). Each per-path P85 ignores the merge bias of the other path and resource-wait variance, so it is a provisional lower bound; a joint two-path Monte Carlo or schedule simulation including shared peer/V/L waits replaces this bound.

| Path / mode | Optimistic | Likely | Pessimistic | PERT mean (σ); P85 | Calendar (K = Mon 15:00, 09:00–18:00) |
|---|---:|---:|---:|---|---|
| **Band A, D1 → D10 leveled path** (`D1 + D10` + `0.75/1.25/2.5` leveled serialization) | 4.75 h | 7.25 h | 14.5 h | 8.04 (1.63); **9.7 h** (provisional) | Likely **Tue 8 Dec 13:15** · P85 **Tue 8 Dec 15:42** · Pess **Wed 9 Dec 11:30** |
| **Band A, M1 → D9a leveled path** (`m = 3.0` fixed + `0.25/0.5/1.5` leveled wait + `D9a 2.5/3.75/7.0`) | 5.75 h | 7.25 h | 11.5 h | 7.71 (0.96); **8.7 h** (provisional) | Likely **Tue 8 Dec 13:15** · P85 **Tue 8 Dec 14:42** · Pess **Tue 8 Dec 17:30** |
| **Band B serialized** (1 peer, Exact-SHA CI only; `D1/D4` CI+L overlap, `0.5 h` tail CI+L) | 10.75 h | **16.75 h** (likely) | 34.5 h | 18.71 (3.96); **22.8 h (P85)** | Likely **Wed 9 Dec 13:45** · P85 **Thu 10 Dec 10:48** |
| Approved work (11 packages, service h / lane-days) | 17.0 / 2.13 | 26.0 / 3.25 | 53.5 / 6.69 | 29.1 / 3.64 | — |

- **Project buffer.** **7.25 h** on Band A (`14.5 - 7.25` on the worst-case D1 → D10 leveled path).
- **Band C.** Time in Band C adds one-for-one before the first peer start.
- **D9b.** Closed out in PR #721 (2 G starts incurred). Ex-D12 moved to `#723` and ex-D13 moved to `#722`.

### Cost estimate

**Observed debit.** These figures come from store asks against pool readings over the same span. They are upper bounds, because each account is shared.

- **X.** From 00:00 on 6 Dec to 10:44 on 7 Dec, X-7D fell 63% → 41% over 177 cx asks: about 0.12 pp per ask.
- **G** (round 3 review figures).
  - Since the G-7D restart at 11:04 on 6 Dec: 94 ag asks against a 49.9 pp fall, about 0.53 pp of G-7D per ask.
  - Heaviest window (16:16–17:05 on 6 Dec, 14 asks): 5.7 pp of G-5H and 1.4 pp of G-7D per ask.

Book X at 0.25 pp per ask and G at the heavy-window rates.

| Pool | Starts by unit | Tokens (Phase C cohort rates) | Debit booked | Fit |
|---|---|---|---|---|
| X | **18** funded: D1 2, D2 1, D3 3, D4 2, D5 1, D7 2, D9a 2, D10 2, D11 3. **4 incurred**: `cx.astra` roadmap reviews r8, r9, r10 and r11 (7 Dec 2026; balance date **7 Dec 2026 13:42 KST**, X-7D 41%). | 10 fresh × 3M + 8 resumed × 1.34M = 40.7M input, 144k output | 4.5 pp; 5.4 pp with a 20% allowance | About 16% of the 33 pp headroom; at least 27 pp stay for the pact |
| G | **5** funded (D9a 3, D1 review 1, D10 review 1). **7 incurred**: **2** `ag.standard` for D9b in PR #721 (7 Dec 2026) + **5** `ag.effort` writer rounds r8–r12 (7 Dec 2026; balance date **7 Dec 2026 13:42 KST**). | Writers/probes 2.44M / 12.2k each; reviews 0.04M / 3.2k | G-5H 5 × 5.7 = 28.5 pp. G-7D 5 × 1.4 = 7.0 pp. | Fits 100% G-5H and 50% G-7D (14% of G-7D headroom). Admit a start only if G-5H LEFT ≥ 5.7 pp, or twice that before a review. |
| C / F | **5 incurred**: `cc.fable` roadmap rounds 1–3, 5 and 6 on 7 Dec. **0 funded** (ex-D13 moved to `#722`). Contingent: 1 `cc.deepthink` reviewer fallback after the 8 Dec 22:00 reset. | Review about 0.51M / 4.1k each | Unmeasured (0 funded; contingent fallback only) | C-7D at 17% (balance date **7 Dec 2026 13:42 KST**), on hold until the 8 Dec 22:00 reset |
| Local V | 8 focused runs, Band A only | No pool | — | — |

### Plan score

This set had no plan-scoring rubric before Phase D. Each criterion scores 0–5 against a fixed threshold, minus 1 per listed gap. Parallelism is not scored (round 21).

| Criterion | 5 means | Phase D | Score |
|---|---|---|---:|
| Critical-path length | P85 ≤ 1 working day (≤ 8 h; 4 if ≤ 16 h; 3 if > 16 h) | Band A per-path P85 is 8.7 h on M1 → D9a / 9.7 h on D1 → D10 (≤ 16 h → 4, **provisional lower bound**; replaced by joint two-path + resource-wait simulation). Band B (if RAM drops below 12 GB) P85 is 22.8 h (likely 16.75 h; > 16 h → 3). | 4 (Band A, provisional) / 3 (Band B) |
| Risk coverage | Failing-first tests for every build, a review for every release path, and no unpinned safety assumption | Three gaps: the 1.5 GB process peak is assumed; the D7 envsync order is procedural; D11 fixture JSONs are regenerated once (now guarded by pinned additions, byte-identical unrelated rows and a negative `POOLS` test). | 2 |
| Review load | At most one independent review per release, safety or data-loss package | D1 and D10, one independent review each (2 reviews, matching Row 96) | 5 |
| Quota fit | Booked ≤ 50% of headroom on measured debits | X ~16% and G-7D 14%, both measured; G-5H refills within the run; 0 `cc` starts funded (contingent `cc.deepthink` fallback is unmeasured). | 5 |
| Kickoff feasibility | All gates met | Three Band A gaps at r13 (resolved: #719 merged and Phase D completed 2026-12-07): Band A needed a second ≥ 12 GB reading ≥ 10 min after 13:42 (13.8 GB), the New World pact "done" notice had not yet arrived, and #719 was not yet merged. | 2 (Band A) / 3 (Band B) |
| Owner gates | No open gate touches planned work | D9b (#686 G) closed out in PR #721; PR #724 closed #722 `cc` cells; 3P parked E4; ex-D13 moved to `#722` and ex-D12 moved to `#723`. | 5 |
| **Total** | | | **23 / 30 (77, provisional) Band A · 23 / 30 (77) Band B** |
