# Quota observation and view consistency

The provider poller normalizes usage to a remaining fraction. The observation
store keeps that fraction, and JSON observations expose the stored precision.
`diag --plan --json` converts the same fraction to percentage points.

`observation refresh` text and `diag --plan` text display up to two decimals.
The Monitor LEFT column keeps at least one decimal. All three preserve tiny
positive values as `<0.01%`. The Monitor and plan text show effective quota
when a scoped parent limits the child. Plan JSON keeps the child's measured
`left_pct` and identifies the limiting pool in `limited_by`.

The first successful quota observation is sufficient for an ordinary Monitor
snapshot. It shows empty session and execution sections until the bridge has
recorded activity. An incomplete initialized bridge reports a read error.

Validate one fractional observation through refresh text, SQLite, plan JSON and
normal Monitor rendering. Exercise exact zero, a tiny positive reserve, parent
limits, stale evidence, and reset expiry. Keep the automated path provider-free.
For layout changes, compare compact and expanded output in rich and plain modes
at narrow and wide widths. [Requirements and pinning tests](../requirements.md)
own the acceptance criteria.
