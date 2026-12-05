# Numeric precision in read models (2026-12-01)

> Historical precision decision. See [monitor LEFT and its executable examples](../../monitor.md#pools) and the [diagnostics reference](../../commands.md#diagnostics-and-observation) for current behavior.

## Decision

Provider and database measurements are authoritative. Keep native numeric types and the precision of the observed values in AI-facing JSON. Perform only necessary unit conversions and computations in read models. Do not apply formatting round trips before ordering, gating, comparison or serialization. A source that reports whole percentages remains whole; no invented precision.

- `monitor --json`: unrounded peer and minimum reserve percentages, with the original remaining fraction retained in evidence; rank using unrounded values.
- `diag --plan --json`: retain all projected numeric fields (reserve, pace, budget, reset/exhaustion/margin, gaps, load) rather than recursively rounding floats.
- `diag quota --json`: preserve measurements, used fraction and effective child reserve. `diag readiness --json` and `diag --json` already expose measurements without display rounding.
- Activity/running/alert durations retain the precision of their source timestamps; resource facts retain the converted RAM value. CPU, profile rates, token counts, coverage counts and medians retain their existing source/derived precision.
- Validated context: expose the ratio computed from exact token/window counts; keep the persisted receipt v3 integer context contract and validate it before deriving the public value. Live lead ratios retain their existing 100% cap. Unknown evidence stays unknown.
- Text: the monitor retains one decimal on exact tenths and adds a second when useful. AI plan/readiness/diagnostic text uses up to two decimals, omitting unnecessary zeros. A positive reserve below 0.01% displays as <0.01%. Detailed diagnostic fraction text uses compact significant digits; formatting does not feed calculations. Existing compact token/duration/context/resource displays remain presentation only.
- Preserve integer counts, microsecond timestamp conversion, existing floating-point tolerance for pace bands, source time resolution, freshness/reset semantics, and dependency/dispatch rules. No migration, API polling changes or dependencies.

## Regression checks

Exercise sub-percent and tiny positive values, minimum-pool ordering across display ties, mapped and unmapped peer summaries, parent/child cap precision, all plan JSON fields, near-threshold RAM, context ratios, and width-aware text. Keep unknown, stale, reset and true zero distinct.

Full CI is required before merging. This change does not perform a release or modify the main branch.
