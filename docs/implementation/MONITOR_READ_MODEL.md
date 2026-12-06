# Monitor implementation

`peerhub/extensions/monitor_read_model.py` owns the read transaction and assembles
the snapshot. `monitor_queries.py` contains the bounded SQL. `monitor_activity.py`,
`monitor_quota.py`, and `monitor_sessions.py` project the rows, and
`monitor_alerts.py` synthesizes alerts from the snapshot evidence.

`peerhub/cli/monitor_view.py` prepares the human view and selects the layout.
`monitor_compact.py` builds the shared priority sections. `monitor_expanded.py`
adds the detail sections from `monitor_sections.py`. `monitor_activity_view.py`
assembles activity sections from `monitor_running_view.py`, `monitor_recent_view.py`,
and `monitor_leads_view.py`. `monitor_alert_view.py` and `monitor_quota_view.py`
render alerts and quota. They use `monitor_format.py` for quota tables, `monitor_layout.py` for
terminal text fitting, and `monitor_links.py` for OSC 8 hyperlinks.

The dashboard and `diag --plan` use `peerhub/extensions/diag_read_model.py`
to project stored snapshots and `peerhub/cli/view.py` to render text. The plan
and grouped monitor use `peerhub/extensions/quota_read_model.py` for quota rows
and scoped parent health. Window identity and parent rules live in
`peerhub/extensions/quota_windows.py`. Both views use `peerhub/cli/quota_format.py`
for bars, durations, and percentages. Terminal drawing and VT handling live in
`peerhub/_console.py`.

See the [monitor guide](../monitor.md) for refresh, redraw and quota display behavior.
