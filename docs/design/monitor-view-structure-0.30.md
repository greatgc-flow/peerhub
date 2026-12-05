# Monitor view structure (0.30.0, draft)

Status: **DRAFT, for review after 0.29.2.** The maintainer asked, 2026-11-30:

- 「monitoring(AI/인간용) 목적은 비용 대비 효율을 극대로 하기위한 오케스트레이션이야.」
- 「monitor는 변경이 자주 발생 할 수 있으니 아예 view쪽 구조를 유연하게 따로 정리를 해도 좋을것 같아.」

## 1. Why now (measured)

- View code: 4,523 lines in 17 modules (`peerhub/cli/monitor_*.py`, `view.py`, `quota_format.py`); one function,
  `monitor_sections.group_lines`, renders every expand section in about 400 lines.
- Monitor tests: 14,624 lines in 43 files, about three lines of test per line of view code.
- Cost of one small visual change: 0.29.2 changed two things (one-decimal LEFT, a longer bar with an eighth-block edge).
  That broke 332 tests: 79 golden cases (refreshed by one command) and 253 assertions in about 70 tests that pin
  rendered strings by hand.
- Layout logic is spread: `pool_table` budgets columns for POOLS and QUOTA, RECENT, RUNNING and LEADS each fit their
  own cells, and glyphs and colours live in three places (`BAR_GLYPHS`, `RICH_GLYPHS`, `RICH_SGR`) plus per-cell painters.

## 2. Goal

Both views serve one purpose: orchestration at the best cost per useful result. The human monitor and `diag --plan`
show the facts that decide where the next ask goes (quota pace, reliability and cost per usable reply, what is running).
A change of how a fact looks (precision, glyph, column order, width) should be a change in one declaration plus a golden
refresh, not edits across many tests.

## 3. Proposal

1. **View model.** Each section builds typed rows from the read model: cells carry a kind (`percent`, `pace`, `duration`,
   `tokens`, `bar`, `state`, `text`, `link`) and a value, not a string. Builders hold the facts; they do not format.
2. **Column specs.** Each table declares its columns once: name, priority, minimum and maximum width, alignment, formatter
   and colour role. One layout engine fits any table to the width: drop by priority, grow the elastic column (the bar)
   up to its stages. POOLS, QUOTA, RECENT, RUNNING and LEADS use the same engine; compact and expand differ by spec
   (row limits, which columns), not by code path.
3. **Formatters.** One registry, with named precision constants (`LEFT_DECIMALS`, pace places, token units), shared by
   the monitor and `diag --plan` (each view picks its precision by name).
4. **Theme.** One table per view style (rich, plain) for glyphs and colour roles; painters take a role, never an SGR code.
5. **Sections.** A registry maps each section to its builder and its compact and expand specs; `group_lines` becomes a
   loop over the registry.
6. **Tests.**
   - View-model tests assert facts (values, order, which rows), never rendered strings.
   - Layout-engine property tests: every line fits the width, numbers are never cut, priority order holds, the bar grows
     monotonically with width, colour and links do not change visible width.
   - A small golden set per style and width, refreshed by `regenerate_plain_sections --all` and reviewed as a diff.
   - Rule for new tests: no hand-pinned rendered strings outside goldens.

## 4. Migration (no visible change per step)

1. Formatters and theme tables (move only; goldens identical).
2. POOLS and QUOTA on the column-spec engine (the most frequent changes).
3. RECENT, RUNNING and LEADS on the engine.
4. Expand sections into the registry; retire `group_lines`.
5. Replace string-pinning tests by fact and property tests as each section moves; keep the goldens.

Each step lands with the goldens unchanged, so a refactor cannot hide a visual change.

## 5. Open questions for review

- A rendering library (for example `rich`) would provide tables and themes but adds a runtime dependency and changes
  width handling for East-Asian terminals; the default answer is no new dependency.
- How much of `diag --plan` should share the engine (it is AI-facing and byte-budgeted).
- Target test size after migration (estimate: under half of today's 14,624 lines with the same coverage).

## 6. One adaptive view instead of compact and expand (decided direction)

The maintainer, 2026-11-30: 「compact/expand 구분을 없애는건 어떤가 싶어?」. Discussion (lead and cx.astra, ag pools on
rest that day) agreed:

- **One renderer, one section registry, one pool table** (AGE added when the width allows; the second QUOTA table goes).
- **Height is claimed by decision value**: exhausted, low or stale pools and running asks first (ask IDs visible); then
  the usable line and recent outcomes (where the next ask should go); then actionable execution or account problems;
  then peers, accounts, sessions, usage and context detail; legends last. Evicted rows always leave `+N hidden`.
- **The flagless interactive view is adaptive** (fills the terminal by that priority); piped output stays
  deterministic and complete. `--compact` and `--expand` stay as detail preferences over the same renderer (short and
  full), not separate code paths.
- **Risks**: rows jumping between redraws and details disappearing silently; tests pin stable ordering, visible ask IDs,
  hidden counts and the width and height limits.
- **Order**: build the shared renderer inside the 0.30 restructure with today's output pinned by the goldens; switch the
  default to the adaptive view in a separate change, so the routing experience is reviewed on its own.

## 7. Pending efficiency work

Carry the shipped context meter and `monitor inspect-efficiency` through the
shared renderer. Keep stable alert IDs and open-by-ID, one refresh hint and
the current LEFT examples. Preserve the default JSON schema 2.0 and its
existing `all` membership. Review an opt-in efficiency JSON surface with
the #557 schema work.

Keep the receipt sample time, session last-seen time, binding model and
last-used model distinct. Compare recorded resumes with the effective
workspace resume limit when both are known. Per-ask token cost requires
a known fresh baseline or a supported cumulative delta on a resumed call.
Keep unknown evidence visible. Codex per-call context still depends on #524.

The renderer and schema work also track duplicate pool tables, ag family
nesting, compact RECENT input and failure links, anonymous CONTEXT summaries,
model labels and JSON size. The owner scoped efficiency work to occupancy,
growth, turns, per-ask usage and their quota impact. Any future attribution
depends on explicit task adjudication linked to its attempts. Unresolved
shared costs stay unallocated. Price and TTL forecasts, remaining-call
estimates, strategy advice and the harness aggregate feed remain deferred.
See the [December 5 owner decisions](../history/design/monitor-efficiency-2026-12-03.md#owner-decisions-2026-12-05).
