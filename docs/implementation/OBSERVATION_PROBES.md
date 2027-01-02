# Observation probes: what each peer probe consumes

Explicit collection uses `peerhub observation refresh`. Automatic collection uses the same probe layer. See [diagnostics](../commands.md#diagnostics-and-observation) and the [monitor guide](../monitor.md) for when each command calls it.

| Peer | Probe | Consumes model quota? |
|------|-------|-----------------------|
| cc | `claude --setting-sources= --no-session-persistence /usage` (printed text) | No model turn |
| cx | Codex app-server JSON-RPC `initialize` + `account/rateLimits/read` | No model turn; the same response also carries `rateLimitResetCredits` (see below) |
| ag | `agy -p /usage` for quota and `agy -p /credits` for account status, both with `--output-format json --print-timeout Ns` from the workspace root | No model turn when agy recognises the slash command |

Claude quota refresh uses an empty temporary working directory outside project settings discovery.
It runs `claude --setting-sources= --no-session-persistence /usage` and, on a version-cache miss,
`claude --setting-sources= --version`. It tries `claude --setting-sources= auth status` first. If that command
explicitly rejects the flag, it retries `claude auth status` in the same isolated directory within the original
auth timeout. The launcher preserves the selected login and resolves relative overrides from the original probe workspace.
For an implicit default login, it rejects the sample if the default directory resolves to a different location before launch or after collection.
A rejected `/usage` flag fails quota collection. A failed version lookup leaves the version unknown.
Windows Job Object assignment failure prevents the probe from starting. The scratch directory stays in place until exit
is confirmed, including after launch or cancellation errors.
On POSIX, cleanup checks that the owned process group has exited before removing the scratch folder.
Descendants that leave that group are outside this check. Unconfirmed cleanup or abrupt parent exit can leave
a `peerhub-claude-probe-*` directory under the system temporary directory for system temporary-file cleanup.
If deletion fails after confirmed exit, refresh adds `claude_probe_scratch_cleanup_failed` to its warnings and retains
the probe result. The remaining files stay under the system temporary directory.

## agy slash-command guard

If agy misrecognises `/usage` as a prompt, it can consume a model turn. The probe applies these checks.

- refuses to spawn when the resolved cwd (parent of `_sys`) is not an existing directory or is the system temp directory (evidence_ref `agy_usage_cwd_refused`, nothing is started);
- evaluates the raw JSON envelope after the run, whatever the exit code: `usage.total_tokens > 0` or `num_turns > 0` -> ERROR `agy_usage_consumed_tokens`; non-numeric token fields -> ERROR `agy_usage_unverifiable_tokens`; `command.name != "usage"` -> ERROR `agy_usage_not_a_command`. The response text is never parsed as quota in these cases. Non-JSON usage output keeps the legacy statusline-log fallback. The account probe also checks for zero tokens, zero turns and the expected `credits` command.
- records `reason`, `consumed_tokens`, `num_turns` in the ERROR observation payload; `refresh_quota` returns them in a `warnings` list, printed to stderr by `observation refresh` and `monitor` (use `monitor` for repeated collection).

See [monitor watch behavior](../monitor.md#watch-and-refresh) for the response to a token-consumption event.

## agy windows without a running window

In the `/usage` JSON, a bucket with no running window reads as a full window that starts at the capture: agy reports `reset_time` 1970-01-01 for an unused pool, and agy 1.6.1 omits `reset_time` (or sends null) with `remaining_fraction: 1` once a used window has lapsed (#1201). The statusline fallback keeps requiring a reset. Any other bucket without a usable reset, including a lapsed-looking one whose fraction is not exactly 1, gives no reading and leaves the capture incomplete, so no pool is inferred ABSENT.

## Codex reset credits (kind `reset_credit`)

Subject `cx`, resource pool `credit:cx:reset` (kind ACCOUNT), written from the same app-server response as the rate limits.

- Payload when MEASURED: `available_count`, `credits` (sorted by `expires_at`: `id_ref`, `reset_type`, `status`, `granted_at`, `expires_at` as epoch seconds, `title`), `nearest_expires_at` (earliest expiry among credits with status `available`, else null). The free-text `description` is not stored.
- `rateLimitResetCredits` missing or null -> UNKNOWN (never "zero credits"); present with `availableCount: 0` -> MEASURED with count 0; any malformed value (wrong types, negative, NaN, `expiresAt` before `grantedAt`) -> ERROR with `payload.reason` only (no partial values).
- Freshness uses the default observation TTL like other quota evidence.
- Account-level flags (`planType`, `spendControlReached`, `rateLimitReachedType`, `ordinaryUsageAllowed`, `credits` balance) are not captured yet.

`diag quota` shows a `reset_credits` list (JSON) and a "reset credits" block (table, also in the `diag` dashboard): count, nearest expiry in ISO UTC, hours until expiry computed at read time, per-credit status, `WARN` when an available credit expires in strictly less than 72h. Credit ids are shown only as a 12-char sha256 prefix (`id_hash`).

The `reset_credit` kind extends the Observation kind list of the frozen M1 contract (docs/m1_spec is unchanged): owner decision pending.

## Claude Code quota probe failures

Claude `/usage` defaults to 120 seconds to allow for startup and the CLI's transcript scan. Each attempt uses a single
monotonic deadline through launch and response. Time in the launch gate, waiting for a companion's exit, and starting the
process reduces the response budget. Owned process cleanup still runs if startup uses the whole budget. At 80% CPU load
or higher, PeerHub doubles the probe timeout and uses `quota_probe_delayed_by_load` for a timeout.

Stored Claude failures use fixed reason codes and can carry `probe_failure` with the caller, phase, bounded elapsed and
budget milliseconds, and optional fixed detail or numeric OS codes. Load-delay classification retains this diagnostic.
A missing time zone database or unsupported zone gets a parse diagnostic when the capture yields zero quota rows.
When a session row is valid and a weekly reset zone cannot be parsed, the session remains measured and the missing
windows remain unknown.

Dispatch and automatic monitor refresh recheck the newest same-account capture across provider aliases under the
refresh lock. A failure waits 60 seconds after collection completes, then 120 after the next failure and 210 after
further failures. A successful alias capture clears the failure streak. A due retry can proceed while an earlier quota
reading or another provider's reading is still fresh. An attempt record under the same lock carries the cooldown when
the observation write fails. If the watch prevents a probe from starting or finds it still running when it begins
termination, the interrupted probe adds no observation or cooldown. Completed quota or account probes can still
publish their own readings, including failures that had already exited before termination began.

Ask dispatch and monitor rendering continue while an automatic probe runs. Explicit `peerhub observation refresh`
waits for the requested collection. The refresh lock is held by the collecting worker through publication and has
no time-based lease expiry.
