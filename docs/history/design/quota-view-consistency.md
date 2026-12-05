# Quota observation and view consistency

> Historical decision. The [diagnostics reference](../../commands.md#diagnostics-and-observation) describes current quota and action fields.

Provider pollers normalize usage to a remaining fraction. The observation
store keeps that fraction at full precision. Observation JSON exposes the
stored fraction, and `diag --plan --json` converts it to percentage points.

`observation refresh`, plan text and the Monitor LEFT column display up to two
decimal places and show a tiny positive reserve as `<0.01%`. Plan text and
Monitor show effective quota when a scoped parent caps a child. Plan JSON
keeps the child's measured `left_pct` and reports the effective quota in
`effective_left_pct` and the limiting pool in `limited_by`.

The default Monitor snapshot can read a store after its first successful quota
refresh. Session, execution and coverage results stay empty until the bridge
records activity. Missing required tables in an initialized bridge produce
a read error.

Validate fractional, tiny positive and zero reserves through refresh text,
SQLite, plan JSON and Monitor. Check the scoped parent cap, stale readings and
reset expiry with provider-free tests. When changing layout, compare compact
and expanded output in rich and plain views at narrow and wide widths.
See the [requirements and pinning tests](../../requirements.md).
