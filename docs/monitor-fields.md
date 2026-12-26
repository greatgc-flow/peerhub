# Monitor field catalog

Every item `peerhub monitor` shows, as JSON and as terminal text. For what the items mean in depth, see
[Reading the monitor](monitor.md).

- JSON: `peerhub monitor --snapshot --no-probe --group all --json`. Without `--group all` you get the default groups.
  A watch wraps the same object as `snapshot`, with `cycle`, `phase` and `refresh`.
- Terminal: `peerhub monitor --snapshot --view plain`; add `--expand` for detail. Narrow terminals drop columns.
- AI agents: start with `peerhub diag --plan --json`, listed [last](#diag---plan---json).

How to read the tables:

- One table per terminal section, top to bottom. `-` means that side does not show the item.
- `[]` is a list item. `{}` is any key of a map (a group, peer, pool or field name).
- `(when present: ...)` marks an item that appears only under that condition.
- Times ending in `_at` are Unix seconds, unless the row says otherwise. Ages and durations are seconds.
- In the terminal, a duration under a minute is whole seconds (`20s`); longer ones read like `1m` or `1h59m`.
- Compact token and byte counts use decimal `K`, `M`, `G` and `T` with up to three significant digits and one
  decimal place. Rounding uses ties to even. A rounded `1000K` becomes `1M`. JSON keeps the underlying numbers.
- `null` means unknown. The terminal shows `?`, `-` or `n/a`.

## ALERTS

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Alert list | `ATTN details`, `alerts` | `alerts` | All alerts, most severe first; empty when none. |
| Alert code | - | `alerts[].code` | `a1` to `a8`, see [ALERTS](monitor.md#alerts). |
| Alert kind | - | `alerts[].kind` | What happened, for example `pool_out`. |
| Alert subject | - | `alerts[].subject` | The ask, pool or account the alert is about. |
| Alert age | `age` | `alerts[].age_s` | Seconds since the event; null when it has no time. |
| Alert severity | - | `alerts[].severity` | `high` or `low`. |
| Alert ID | - | `alerts[].id` | Stable ID for `peerhub monitor open`. |
| Alert ask | - | `alerts[].ask` (when present: the alert names a stored ask) | Ask ID. |
| Reply spike facts | - | `alerts[].peer`, `alerts[].incomplete`, `alerts[].total`, `alerts[].window_s`, `alerts[].top_reason` (when present: alert `a8`) | Peer family, incomplete and total asks, window length, most common reason. |
| Version drift | - | `alerts[].drift`, `alerts[].installed`, `alerts[].tested` (when present: alert `a6` or `a8` with a changed CLI version) | Installed and tested CLI versions. |
| Source state | - | `alert_sources.activity`, `alert_sources.capacity`, `alert_sources.accounts`, `alert_sources.facts`, `alert_sources.spikes` | Whether each alert source was read (`read`, `truncated`, `error`, `not_selected`, ...). |
| Source reasons | - | `alert_sources.reasons{}` (when present: a source was not read completely) | Why. |

## SYSTEM

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Section | `SYSTEM` | - | One line of host and run facts. |
| PeerHub version | - | `groups.system.data.version` | Version of the reading process. |
| CPU | `CPU` | `groups.system.data.cpu_busy_pct` | Percent busy. Terminal rounds to a whole percent. |
| RAM | `RAM`, `free` | `groups.system.data.ram_free_gb`, `groups.system.data.ram_total_gb` | Free and total, in GiB despite the names. Terminal shows one decimal. |
| Disk | `DISK` | `groups.system.data.disk_free_gb`, `groups.system.data.disk_total_gb` | Free and total on the store volume, GiB, one decimal. `--expand` only. |
| Running by peer | `RUN` | `groups.activity.data.counts.by_peer{}` | Running asks per peer. |
| Running total | `RUN` | `groups.activity.data.counts.running` | Running asks in this store. |
| Running for the session | `mine` (when present: the status line knows its session) | `groups.activity.data.counts.mine` (when present: activity was read for a session) | Running asks attributed to the Claude session on stdin. A normal monitor snapshot has no session input. |
| Overdue total | - | `groups.activity.data.counts.overdue` | Asks whose lease ran out. |
| GPU unavailable | `GPU n/a` (when present: no GPU is read) | - | Shown instead of the GPU fields. |
| GPU status | - | `groups.system.data.gpu_status`, `groups.system.data.gpu_reason` | `ok`, `partial` or `unavailable`, and why. |
| GPU sample time | - | `groups.system.data.gpu_observed_at` | When the GPU was read. |
| GPU list | - | `groups.system.data.gpus` | One entry per NVIDIA GPU, ordered by index. Empty when unavailable. |
| GPU | `GPU` | `groups.system.data.gpus[].index`, `groups.system.data.gpus[].utilization_pct` | Index and percent busy, whole percent. |
| GPU name | - | `groups.system.data.gpus[].name` | Device name. |
| GPU memory | `GPU` | `groups.system.data.gpus[].vram_used_mib`, `groups.system.data.gpus[].vram_total_mib` | Nearest MiB. Used VRAM excludes driver reservations. Terminal shows GiB with one decimal. |
| GPU refresh | - | `groups.system.data.gpu_refreshing`, `groups.system.data.gpu_age_seconds` (when present: a live watch is re-reading the GPU) | The shown GPU values are older. |

## DECIDE

Monitor JSON has no decision board. `diag --plan --json` has it under `decision.families`.

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Section | `DECIDE` | - | Value pick per CLI family. |
| Profile and effort | `profile@effort` | - | `*` marks the value pick. |
| Benchmark score | `score` | - | Percent, one decimal, rounded down. |
| Task cost | `cost/task` | - | Benchmark cost in USD or credits (`cr`). |
| Task time | `time` | - | Benchmark wall time. |
| Pool | `pool` | - | The pool that limits the profile. |
| Pool left | `left` | - | Same rounding as POOLS `LEFT`. |
| Pool pace | `pace` | - | Percentage points from even burn, two decimals. |
| Verdict | `now` | - | Why the profile can or cannot be picked. |
| Host | `HOST` | - | CPU and free RAM, with a hold-new-lanes hint under load. |
| Lead context | `LEAD` | - | Latest lead context in compact token units. |
| Next pick | `NEXT` | - | The profile the plan picks. |

## POOLS

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Section | `POOLS` | - | Quota pools, one row each. The number counts them. |
| Order note | `use first` | - | The top rows are the most under-used. |
| Pool | - | `decision.pools[].ref` | `quota:<peer>:<pool>`; the terminal shows peer and pool. |
| Parent pool | - | `decision.pools[].parent` | Ref of the parent; the terminal indents the child. |
| State | `STATE` | `decision.pools[].state` | See [state words](monitor.md#state-words). |
| Left | `LEFT` | `decision.pools[].left_pct` | Percent, limited by the parent. Terminal shows up to two decimals, `<0.01%` below that. |
| Pace | `PACE(pp)` | `decision.pools[].pace_pp` | Percentage points ahead (+) or behind (-) even burn. Terminal shows two decimals; `!` marks the rest band. After a refill inside the window the even line starts at the refill, not at the window start. |
| Refill baseline | `paced from` (when present: a refill inside the window) | `decision.pools[].pace_since` (when present: a refill inside the window) | Present only after a refill: `at` (epoch seconds) and `remaining_fraction` of the reading the even line of the shown pace starts at. `diag --plan` prints `paced from MM-DD HH:MMZ refill (N% left)` under the row. |
| Own left | `limited by`, `own` | `decision.pools[].own_left_pct` | Percent before the parent limit. |
| Own pace | `own` | `decision.pools[].own_pace_pp` | Pace before the parent limit. |
| Margin | `MARGIN` | - | Forecast exhaustion minus reset; negative means exhaustion first. |
| Forecast and reset | `EXH/RESET` | - | Time until forecast exhaustion and until reset. |
| Reset time | `reset` | `decision.pools[].resets_at`, `decision.pools[].resets_in_s` | Reset moment and seconds until it. |
| Reading age | `age` | `decision.pools[].age_s` | Seconds since the reading. |
| Action | - | `decision.pools[].action` | `use`, `ok`, `rest`, `wait` or `refresh`. `diag --plan --json --monitor summary` rows take the [plan row's action](commands.md#quota-words) unless this one is `refresh`. |
| Reason | - | `decision.pools[].reason` | For example `parent_limit`; null when none applies. |
| Family and profiles | `FAMILY` | - | Model family and the profiles that use the pool. Wide terminals. |
| Pools left out of JSON | - | `decision.pools_omitted` | Count over the list cap. |
| Windows not in the plan | - | `decision.plan_absent` | Count of `n/a` pools. |
| Pool list | - | `decision.pools` | The rows above; empty when no pool has a reading. |
| Oldest reading | `oldest quota age` | - | Age of the oldest quota reading. |
| Lowest weekly pool | `min quota` | `min_quota.pool`, `min_quota.left_pct`, `min_quota.state`, `min_quota.aged` | Lowest 7-day pool; `aged` is true for a stale reading. |
| Weekly pool summary | - | `min_quota` | Null when no 7-day pool has a reading. |
| Refresh command | `next` | - | Command that refreshes old readings. |
| Weekly gap | `gap vs` | - | Weekly pools compared with `X-7D`, in percentage points. |

## RUNNING

The fields of `groups.activity.data.asks[]` also serve RECENT. Terminal labels below are in `--expand`.

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Section | `RUNNING` | - | Asks that have not ended. |
| State | `state` | `groups.activity.data.asks[].state` | `run`, `overdue`, `ok`, `error`, ... |
| Ask ID | `ID` | `groups.activity.data.asks[].ask` | ID for `peerhub monitor open`; only on asks with a stored prompt record. |
| Liveness | `flag` | `groups.activity.data.asks[].alive`, `groups.activity.data.asks[].alive_reason` | Whether the caller process is alive; reason when unknown. |
| Elapsed | `elapsed` | `groups.activity.data.asks[].elapsed_s` | Seconds the ask has run. |
| Start | `started` | `groups.activity.data.asks[].started_at` | Start time. |
| Lease left | `lease left`, `lease confirmed` | `groups.activity.data.asks[].lease_left_s` | Seconds until the lease expires. |
| Profile | `profile` | `groups.activity.data.asks[].profile` | Profile asked. |
| Peer | `peer` | `groups.activity.data.asks[].peer` | Peer asked. |
| Model | `model` | `groups.activity.data.asks[].model` | Model of the binding. |
| Effort | `effort` | `groups.activity.data.asks[].effort` | Reasoning effort. |
| Lead | `lead` | `groups.activity.data.asks[].lead.label`, `groups.activity.data.asks[].lead.tool`, `groups.activity.data.asks[].lead.id` | Who asked. |
| No lead | - | `groups.activity.data.asks[].lead` | Null when the caller is not recorded. |
| Name | `name` | `groups.activity.data.asks[].name` | Stream name. |
| Stream | `stream` | `groups.activity.data.asks[].stream` | Stream ID. |
| Prompt | `ask` | `groups.activity.data.asks[].ask_line`, `groups.activity.data.asks[].ask_line_long` | First words, short and long, secrets removed. |
| Stall | - | `groups.activity.data.asks[].stall` | Stall evidence of a running ask, or null. |
| Run counts | - | `decision.runs.open`, `decision.runs.run`, `decision.runs.overdue`, `decision.runs.orphan` | Open asks, and how many are running, overdue or orphaned. |
| Stall counts | - | `decision.runs.stalled`, `decision.runs.stall_unknown` | Stalled, and not judged. |
| Run coverage | - | `decision.runs.coverage`, `decision.runs.read_at` | How complete the read was, and when. |

## SESSIONS

Live sessions: leads and peers.

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Section | `SESSIONS` | - | One row per live session; the rest fold as retained. |
| Token details | `Tokens` | - | Opens the TOKENS table in the live view. |
| Actor list | - | `groups.context.data.actors` | The rows; empty when no session. |
| Role | - | `groups.context.data.actors[].role` | `lead` or `peer`. |
| Actor ID | - | `groups.context.data.actors[].id` | Opaque, stable for this store. |
| Actor label | - | `groups.context.data.actors[].label` | Lead label, or peer and stream. |
| Peer session keys | - | `groups.context.data.actors[].stream_id`, `groups.context.data.actors[].handle`, `groups.context.data.actors[].generation` | Peer rows only. |
| Binding | `MODEL` | `groups.context.data.actors[].binding.provider`, `groups.context.data.actors[].binding.model` | Provider and model. |
| Peer binding | - | `groups.context.data.actors[].binding.profile`, `groups.context.data.actors[].binding.effort` | Profile and effort, peer rows. |
| Stored state | - | `groups.context.data.actors[].state` | State as stored; the terminal shows liveness instead. |
| Liveness | `STATE` | `groups.context.data.actors[].liveness`, `groups.context.data.actors[].liveness_basis` | `active`, `idle`, `retained` or `unknown`, and the evidence. |
| Context tokens | `CTX used/limit` | `groups.context.data.actors[].used_tokens`, `groups.context.data.actors[].limit_tokens` | Tokens used and window. Terminal shows thousands, rounded down. |
| Context percent | - | `groups.context.data.actors[].percent` | Percent of the window. |
| Context source | `est` | `groups.context.data.actors[].basis`, `groups.context.data.actors[].limit_source` | How used tokens and the window were obtained. |
| Context time | `AGE` | `groups.context.data.actors[].observed_at` | When measured; the terminal shows its age, else time since last seen. |
| Context reason | - | `groups.context.data.actors[].reason` | Why a value is missing. |
| Activity | - | `groups.context.data.actors[].activity.last_seen`, `groups.context.data.actors[].activity.running` | Last activity and running asks. |
| Lead activity | - | `groups.context.data.actors[].activity.last_ask_at`, `groups.context.data.actors[].activity.alive` | Last ask and process liveness, lead rows. |
| Resume | - | `groups.context.data.actors[].resume` | Null for leads. |
| Resume facts | - | `groups.context.data.actors[].resume.resumable`, `groups.context.data.actors[].resume.uses`, `groups.context.data.actors[].resume.execution_mode` | Peer rows: can resume, use count, `fresh` or `reused`. |
| Owning lead | - | `groups.context.data.actors[].lead` | Lead that uses the peer session, or null. |
| Owning lead keys | - | `groups.context.data.actors[].lead.id`, `groups.context.data.actors[].lead.label` (when present: a lead's ask used the session) | Lead actor ID and label. |

## RECENT

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Section | `RECENT`, `recent` | - | Finished asks, newest first. |
| Usable rate | `usable 24h` | - | Per profile: usable percent, failed/asks, input tokens per usable reply. |
| End | - | `groups.activity.data.asks[].ended_at`, `groups.activity.data.asks[].ended_exact` | End time, and whether it is exact. |
| Age | - | `groups.activity.data.asks[].age_s` | Seconds since the end. |
| Superseded | - | `groups.activity.data.asks[].superseded` | A later ask replaced this one. |
| Note | - | `groups.activity.data.asks[].note` | Short outcome note, such as `unverified reply`. |
| Reasons | - | `groups.activity.data.asks[].reasons` | Reason codes; empty when none. |
| Reason code | - | `groups.activity.data.asks[].reasons[]` (when present: the ask has a reason) | One code. |
| Reply | `reply` | `groups.activity.data.asks[].reply_line`, `groups.activity.data.asks[].reply_line_long` | First words, secrets removed. |
| Token counts | `in`, `out`, `cache` | `groups.activity.data.asks[].tokens.input`, `groups.activity.data.asks[].tokens.output`, `groups.activity.data.asks[].tokens.cache_read`, `groups.activity.data.asks[].tokens.cache_write` | Terminal rounds to thousands; `%` is the cache share of input. |
| No token counts | - | `groups.activity.data.asks[].tokens` | Null when unreported. |
| Turn input | - | `groups.activity.data.asks[].tokens.turn_input` (when present: the last-call input differs from the turn total) | Input of the whole turn. |
| Session | `gen` | `groups.activity.data.asks[].session.generation`, `groups.activity.data.asks[].session.provider` | Session generation and provider. |
| Session use | `R`, `F`, `u` | `groups.activity.data.asks[].session.execution_mode`, `groups.activity.data.asks[].session.uses` | Resumed (`R`) or fresh (`F`), and use count. |
| No session | - | `groups.activity.data.asks[].session` | Null when none is known. |
| Session context | `ctx` | `groups.activity.data.asks[].session.context.percent`, `groups.activity.data.asks[].session.context.occupancy_tokens`, `groups.activity.data.asks[].session.context.window_tokens` | Percent (terminal rounds down to a whole number), tokens used, window. |
| Context state | - | `groups.activity.data.asks[].session.context.state`, `groups.activity.data.asks[].session.context.observed_at` | `MEASURED`, `ESTIMATED` or `UNKNOWN`, and when. |
| Outcome command | `mark if unusable` | - | Command to reject or retry an ask. |
| Sample | - | `groups.activity.data.sample_size`, `groups.activity.data.truncated`, `groups.activity.data.scopes_total`, `groups.activity.data.superseded_omitted`, `groups.activity.data.reason` | Rows returned, whether cut, total scopes, superseded rows left out, read note. |

## LEADS

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Section | `LEADS`, `entry`, `session found` | - | Sessions that launched asks. |
| Lead count | - | `groups.activity.data.counts.leads` | Distinct leads with open asks. |
| Label | - | `groups.activity.data.leads[].label` | Caller label. |
| Tool and ID | - | `groups.activity.data.leads[].tool`, `groups.activity.data.leads[].id` | Caller tool and short session ID. |
| Running | `running` | `groups.activity.data.leads[].running` | Running asks of this lead. |
| Asks | `asks 24h` | `groups.activity.data.leads[].asks_24h` | Asks in 24 hours. |
| Last ask | `last ask` | `groups.activity.data.leads[].last_ask_at` | Time of the newest ask. |
| Session ID | - | `groups.activity.data.leads[].session.id`, `groups.activity.data.leads[].session.tool` | Matched local session. |
| Process | `pid`, `alive` | `groups.activity.data.leads[].session.pid`, `groups.activity.data.leads[].session.alive` | Process ID and liveness. |
| Entry | `entry`, `claude`, `started` | `groups.activity.data.leads[].session.entry`, `groups.activity.data.leads[].session.version`, `groups.activity.data.leads[].session.started_at` | Entry point, Claude Code version, start. |
| Name and folder | `name`, `cwd` | `groups.activity.data.leads[].session.name`, `groups.activity.data.leads[].session.folder`, `groups.activity.data.leads[].session.cwd` | Session name and working folder. |
| State | `busy`, `since` | `groups.activity.data.leads[].session.state`, `groups.activity.data.leads[].session.state_since` | Claude's state and since when. |
| Last activity | `active` | `groups.activity.data.leads[].session.active_at` | Time of last activity. |
| Model | `model` | `groups.activity.data.leads[].session.model` | Model in use. |
| Context | `ctx` | `groups.activity.data.leads[].session.context_pct`, `groups.activity.data.leads[].session.context_tokens`, `groups.activity.data.leads[].session.context_window`, `groups.activity.data.leads[].session.context_at` | Percent (terminal rounds down), tokens, window, measured at. |
| Turn tokens | `cache r/w`, `start` | `groups.activity.data.leads[].session.cache_read_tokens`, `groups.activity.data.leads[].session.cache_write_tokens`, `groups.activity.data.leads[].session.output_tokens`, `groups.activity.data.leads[].session.session_start_tokens` | Latest turn's cache and output tokens; first turn's total. |
| Text | `title`, `prompt`, `said` | `groups.activity.data.leads[].session.title`, `groups.activity.data.leads[].session.prompt_line`, `groups.activity.data.leads[].session.said_line` | Title and latest excerpts; `PEERHUB_MONITOR_TEXT=off` hides them. |
| Inspect ref | `inspect` | - | Ref for `monitor inspect-efficiency`. |
| Lead read | - | `groups.activity.data.leads_read.state`, `groups.activity.data.leads_read.unreadable`, `groups.activity.data.leads_read.not_read` | `read`, `partial` or `error`, and files skipped. |
| Folders tried | - | `groups.activity.data.leads_read.folders` (when present: the reader reports it) | Claude folders attempted. |
| Lead tally | `leads` | `decision.leads.verified_busy`, `decision.leads.verified_live` | Title line `leads busy/live`. |
| Tally coverage | - | `decision.leads.coverage`, `decision.leads.unregistered`, `decision.leads.unknown`, `decision.leads.unknown_callers` | Whether the tally is complete, and what is left out. |
| Discovery | - | `decision.leads.discovery.state`, `decision.leads.discovery.unreadable`, `decision.leads.discovery.not_read` | Lead read result behind the tally. |

## TOKENS

Terminal only: the table is built from stored asks of the last 24 hours. `peerhub profile stats` gives the data.

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Section and profile | `TOKENS` | - | One row per profile. |
| Model | `model` | - | Latest measured model. |
| Input | `in` | - | Total input tokens, rounded to `k` or `M`. |
| Output | `out` | - | Output tokens. |
| Cache read | `cache read` | - | Share of prompt tokens read from cache, whole percent. |
| Cache write | `wr` | - | Cache write tokens. |
| Hits | `hit` | - | Asks with a cache read out of all asks. |
| Uses | `uses` | - | Asks per fresh session, rounded. |
| Fresh input | `fresh-in` | - | Median input of fresh asks. |

## QUOTA

Raw quota evidence. The terminal shows it in POOLS and in the `ACCOUNTS`, reset credit and restart notes.

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Reading list | - | `groups.capacity.data.observations` | Stored readings. |
| Reading identity | - | `groups.capacity.data.observations[].observation_id`, `groups.capacity.data.observations[].kind`, `groups.capacity.data.observations[].attribution_scope` | Row ID, kind, and whether it belongs to a pool or a peer. |
| Owner | - | `groups.capacity.data.observations[].peer_id`, `groups.capacity.data.observations[].provider` | Peer and provider. |
| Pool | - | `groups.capacity.data.observations[].pool_ref`, `groups.capacity.data.observations[].pool_kind` | Pool ref and kind. |
| Source | `source` | `groups.capacity.data.observations[].source` | Probe that reported it. |
| State | - | `groups.capacity.data.observations[].state`, `groups.capacity.data.observations[].stored_state` | State now, and as stored. |
| Times | `captured` | `groups.capacity.data.observations[].observed_at`, `groups.capacity.data.observations[].captured_at` | ISO 8601 UTC text. |
| Order key | - | `groups.capacity.data.observations[].effective_at_us` | Unix microseconds. |
| Freshness | `expires` | `groups.capacity.data.observations[].age_seconds`, `groups.capacity.data.observations[].ttl_seconds`, `groups.capacity.data.observations[].freshness_basis`, `groups.capacity.data.observations[].skew_seconds` | Age, time to live, which timestamp counts, clock skew. |
| Left fraction | - | `groups.capacity.data.observations[].measurements.remaining_fraction` | 0 to 1, the pool's own value. |
| Measurements | - | `groups.capacity.data.observations[].measurements` | Null unless the reading is fresh. |
| Reset in | - | `groups.capacity.data.observations[].reset_in_seconds` | Seconds until reset. |
| Reason | - | `groups.capacity.data.observations[].reason` | Why the reading has no value. |
| Fresh account plan | - | `groups.capacity.data.observations[].display_plan`, `groups.capacity.data.observations[].plan_source` (when present: the note lacks a plan and the account has one) | Plan to display. |
| Forecast pace | - | `groups.capacity.data.observations[].projection.pace_pt`, `groups.capacity.data.observations[].projection.projected_at_reset`, `groups.capacity.data.observations[].projection.state` | Pace in points, percent used by reset, verdict. |
| Forecast times | - | `groups.capacity.data.observations[].projection.exhaustion_at`, `groups.capacity.data.observations[].projection.measured_at` | Forecast exhaustion, and the reading it rests on. |
| Forecast basis | - | `groups.capacity.data.observations[].projection.anchor_basis`, `groups.capacity.data.observations[].projection.reason` | How the window start was found; why there is no forecast. |
| Reset credits | `reset credits`, `soonest` | `groups.capacity.data.reset_credits[].peer_id`, `groups.capacity.data.reset_credits[].available_count`, `groups.capacity.data.reset_credits[].nearest_expires_at` | Available credits and nearest expiry. |
| Credit reading | - | `groups.capacity.data.reset_credits[].state`, `groups.capacity.data.reset_credits[].age_seconds` | Freshness. |
| Credit list | - | `groups.capacity.data.reset_credits` | Empty when no credit reading. |
| Early restart | `restarted early` | `groups.capacity.data.early_restarts[].peer`, `groups.capacity.data.early_restarts[].pool`, `groups.capacity.data.early_restarts[].resource_pool_ref`, `groups.capacity.data.early_restarts[].restarted_at` | A window that restarted before its reset. |
| Restart resets | `next reset` | `groups.capacity.data.early_restarts[].previous_resets_at`, `groups.capacity.data.early_restarts[].next_resets_at` | Reset before and after. |
| Restart cause | `cause unknown` | `groups.capacity.data.early_restarts[].cause`, `groups.capacity.data.early_restarts[].credit_count_before`, `groups.capacity.data.early_restarts[].credit_count_after` | `credit_used` or `unexplained`, with credit counts. |
| Restart list | - | `groups.capacity.data.early_restarts` | Empty when no early restart. |
| Account | `ACCOUNTS` | `groups.capacity.data.accounts[].peer_id` | One row per provider account. |
| Login | `login` | `groups.capacity.data.accounts[].logged_in` | True, false or `UNKNOWN`. |
| Plan | `plan` | `groups.capacity.data.accounts[].plan`, `groups.capacity.data.accounts[].plan_status` | Plan name, and whether it was reported. |
| Login expiry | `login token expiry` | `groups.capacity.data.accounts[].login_token_expires_at`, `groups.capacity.data.accounts[].login_expiry_status` | Login token expiry, not billing. |
| Login method | `auth` | `groups.capacity.data.accounts[].auth_method`, `groups.capacity.data.accounts[].endpoint_access` | Auth method, or credits endpoint access. |
| Account reading | `MEASURED` | `groups.capacity.data.accounts[].state`, `groups.capacity.data.accounts[].stored_state`, `groups.capacity.data.accounts[].age_seconds`, `groups.capacity.data.accounts[].ttl_seconds`, `groups.capacity.data.accounts[].probe_error` | Freshness, and the error of a failed probe. |
| Plan change | - | `groups.capacity.data.accounts[].plan_changed`, `groups.capacity.data.accounts[].plan_source` (when present: a newer quota reading reports another plan) | The plan comes from quota. |
| Accounts cut | - | `groups.capacity.data.accounts_truncated` (when present: more accounts than the cap) | True. |
| Sample | - | `groups.capacity.data.sample_size`, `groups.capacity.data.truncated` | Rows read, and whether cut. |
| Probe results | - | `decision.quota_refresh.stored{}.state`, `decision.quota_refresh.stored{}.reason`, `decision.quota_refresh.stored{}.age_s` | Latest stored probe per peer. |
| Live probe | - | `decision.quota_refresh.live`, `decision.quota_refresh.stored_omitted` | Watch refresh results (null in a snapshot), and peers left out. |

## PEERS

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Section | `PEERS` | - | Up to eight peers. |
| Peer | - | `groups.peers.data.peers[].peer_id`, `groups.peers.data.peers[].provider_kind` | Peer and provider kind; null kind has no quota. |
| Quota | `quota` | `groups.peers.data.peers[].quota.percent`, `groups.peers.data.peers[].quota.remaining_fraction`, `groups.peers.data.peers[].quota.pool_ref` | Lowest applicable pool. Terminal rounds as `LEFT`. |
| Quota evidence | `unmapped` (when present: the profile does not map the pool) | `groups.peers.data.peers[].quota.state`, `groups.peers.data.peers[].quota.source`, `groups.peers.data.peers[].quota.age_seconds`, `groups.peers.data.peers[].quota.scope` | State, probe, age, and whether the profile maps the pool. |
| No quota | - | `groups.peers.data.peers[].quota` | Null when the peer has no reading. |
| Profile | `packaged default` | `groups.peers.data.peers[].profile.profile`, `groups.peers.data.peers[].profile.model`, `groups.peers.data.peers[].profile.source` | Profile of the latest session and its config layer. |
| No profile | - | `groups.peers.data.peers[].profile` | Null without a session. |
| Latest session | `latest session` | `groups.peers.data.peers[].session.generation`, `groups.peers.data.peers[].session.execution_mode`, `groups.peers.data.peers[].session.resumable` | Generation, `fresh` or `reused`, resumable. |
| No session | - | `groups.peers.data.peers[].session` | Null. |
| Context | `-> context` (when present: the latest session has a context estimate) | `groups.peers.data.peers[].context.percent`, `groups.peers.data.peers[].context.occupancy_tokens`, `groups.peers.data.peers[].context.window_tokens`, `groups.peers.data.peers[].context.observed_at`, `groups.peers.data.peers[].context.state` | Context of the latest session. |
| No context | - | `groups.peers.data.peers[].context` | Null. |
| Billing | `billing evidence` (when present: API peer with billing records) | `groups.peers.data.peers[].billing` (when present: API peer) | API billing observations. |
| Sample | - | `groups.peers.data.sample_size`, `groups.peers.data.truncated`, `groups.peers.data.session_sample_truncated`, `groups.peers.data.peer_sample_truncated` | Peers returned and what was cut. |
| Peer total | `showing` (when present: more peers than the cap) | `groups.peers.data.peers_total` (when present: more peers than the cap) | All peers. |
| Model facts | `Model facts` | `groups.peers.data.defaults_revision`, `groups.peers.data.observed_at` | Revision and date of the packaged profiles. |
| Fact check | `Facts` | `groups.peers.data.facts_report.status`, `groups.peers.data.facts_report.checked_at` | `ok`, `unverified` or `needs_recheck`, and the date checked. |
| Fact checks | - | `groups.peers.data.facts_report.checks{}` | Result per check. |
| Check dates | - | `groups.peers.data.facts_report.check_dates` | Date per check. |
| Check date | - | `groups.peers.data.facts_report.check_dates{}` (when present: a check has a date) | One date. |
| Recheck reasons | `DRIFT` (when present: a recheck is needed and QUOTA is not selected) | `groups.peers.data.facts_report.reasons` | Why a recheck is needed. |
| Recheck reason | - | `groups.peers.data.facts_report.reasons[]` (when present: a recheck is needed) | One reason. |
| CLI versions | - | `groups.peers.data.facts_report.installed_versions{}`, `groups.peers.data.facts_report.observed_versions{}` | Installed, and tested with these defaults. |

## EXECUTION

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Section | `EXECUTION` | - | Delivery evidence, not task success. |
| Scope | - | `groups.execution.data.scopes[].stream_id`, `groups.execution.data.scopes[].peer_id` | One stream and peer. |
| Certainty | `Delivery certainty`, `not started`, `may have started`, `terminal` | `groups.execution.data.scopes[].certainty.not_started`, `groups.execution.data.scopes[].certainty.may_have_started`, `groups.execution.data.scopes[].certainty.started`, `groups.execution.data.scopes[].certainty.terminal` | Deliveries in each state; the terminal sums the scopes. |
| Latency | `Measured delivery latency` | `groups.execution.data.scopes[].latency_30d.sum_ns`, `groups.execution.data.scopes[].latency_30d.count` | Nanoseconds and samples; the terminal shows the average in seconds, two decimals. |
| Latency gaps | - | `groups.execution.data.scopes[].latency_30d.missing_start`, `groups.execution.data.scopes[].latency_30d.domain_mismatch`, `groups.execution.data.scopes[].latency_30d.invalid_ticks`, `groups.execution.data.scopes[].latency_30d.terminal_before_start` | Deliveries left out of the latency. |
| Delivery done | - | `groups.execution.data.scopes[].delivery_complete` | Every delivery ended. |
| Usage coverage | - | `groups.execution.data.scopes[].usage_coverage.terminal`, `groups.execution.data.scopes[].usage_coverage.measured`, `groups.execution.data.scopes[].usage_coverage.absent`, `groups.execution.data.scopes[].usage_coverage.unsupported`, `groups.execution.data.scopes[].usage_coverage.unknown`, `groups.execution.data.scopes[].usage_coverage.missing`, `groups.execution.data.scopes[].usage_coverage.complete`, `groups.execution.data.scopes[].usage_coverage.coverage_start_seq` | Ended deliveries by usage evidence. |
| Retained sessions | - | `groups.execution.data.scopes[].retained_session_count`, `groups.execution.data.scopes[].retained_complete` | Count, and whether it is complete. |
| Sample | - | `groups.execution.data.sample_size`, `groups.execution.data.truncated` | Scopes returned, and whether cut. |
| Running during a sample | `Running asks now` (when present: the scopes were cut) | - | Running count from leases. |
| Coverage group | - | `groups.coverage.data.scopes[].stream_id`, `groups.coverage.data.scopes[].peer_id`, `groups.coverage.data.scopes[].delivery_complete`, `groups.coverage.data.truncated` | The same scopes, completeness only. |
| Coverage group usage | - | `groups.coverage.data.scopes[].usage_coverage.terminal`, `groups.coverage.data.scopes[].usage_coverage.measured`, `groups.coverage.data.scopes[].usage_coverage.absent`, `groups.coverage.data.scopes[].usage_coverage.unsupported`, `groups.coverage.data.scopes[].usage_coverage.unknown`, `groups.coverage.data.scopes[].usage_coverage.missing`, `groups.coverage.data.scopes[].usage_coverage.complete`, `groups.coverage.data.scopes[].usage_coverage.coverage_start_seq` | As above. |

## SESSIONS

Retained peer sessions, and where their profile came from.

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Section | `SESSIONS`, `sampled`, `resumed` | - | Per peer counts, then the most used sessions. |
| Session | - | `groups.sessions.data.items[].handle`, `groups.sessions.data.items[].stream_id`, `groups.sessions.data.items[].peer_id`, `groups.sessions.data.items[].provider` | Keys. |
| Session state | - | `groups.sessions.data.items[].state`, `groups.sessions.data.items[].resumable`, `groups.sessions.data.items[].execution_mode` | Stored state, resumable, `fresh` or `reused`. |
| Generation and use | `gen`, `turns` | `groups.sessions.data.items[].generation`, `groups.sessions.data.items[].uses` | Generation and use count. |
| Times | - | `groups.sessions.data.items[].created_at`, `groups.sessions.data.items[].last_seen`, `groups.sessions.data.items[].tombstoned_at` | Created, last seen, closed. |
| Binding | - | `groups.sessions.data.items[].configured_binding.profile`, `groups.sessions.data.items[].configured_binding.model`, `groups.sessions.data.items[].configured_binding.effort` | Binding saved with the session. |
| Telemetry | - | `groups.sessions.data.items[].telemetry.configured_model`, `groups.sessions.data.items[].telemetry.resolved_model`, `groups.sessions.data.items[].telemetry.adapter_version`, `groups.sessions.data.items[].telemetry.provider_cli_version`, `groups.sessions.data.items[].telemetry.observed_at` | Models, versions, time of the report. |
| Context | `ctx` | `groups.sessions.data.items[].telemetry.context.percent`, `groups.sessions.data.items[].telemetry.context.occupancy_tokens`, `groups.sessions.data.items[].telemetry.context.window_tokens`, `groups.sessions.data.items[].telemetry.context.state`, `groups.sessions.data.items[].telemetry.context.reason` | Percent (rounded down), tokens, window, state, why unknown. |
| Context source | - | `groups.sessions.data.items[].telemetry.context.source`, `groups.sessions.data.items[].telemetry.context.observed_at`, `groups.sessions.data.items[].telemetry.context.window_reported_at` | Where and when it came from. |
| Usage | - | `groups.sessions.data.items[].telemetry.usage` | Null when unreported. |
| Usage header | - | `groups.sessions.data.items[].telemetry.usage.schema_version`, `groups.sessions.data.items[].telemetry.usage.scope`, `groups.sessions.data.items[].telemetry.usage.attribution` | Record version and what it covers. |
| Usage counts | - | `groups.sessions.data.items[].telemetry.usage.reported{}`, `groups.sessions.data.items[].telemetry.usage.normalized{}` | Token counts, as reported and normalized. |
| Usage evidence | - | `groups.sessions.data.items[].telemetry.usage.coverage.state`, `groups.sessions.data.items[].telemetry.usage.coverage.reason` | Whether usage was measured. |
| Sample | - | `groups.sessions.data.sample_size`, `groups.sessions.data.truncated` | Sessions returned, and whether cut. |
| Total when cut | - | `groups.sessions.data.sample_total`, `groups.sessions.data.peer_sample_truncated` (when present: the sample was cut) | Total, and whether peers were cut. |
| Retained per peer | - | `groups.sessions.data.retained_sessions_by_peer{}.value`, `groups.sessions.data.retained_sessions_by_peer{}.complete`, `groups.sessions.data.retained_sessions_by_peer{}.reason` | Count, and why it is incomplete. |
| Profile provenance | `RUNTIME` | `groups.runtime.data.sessions[].handle`, `groups.runtime.data.sessions[].peer_id`, `groups.runtime.data.sessions[].provider` | The `runtime` group. |
| Saved binding | `profile` | `groups.runtime.data.sessions[].configured_binding.profile`, `groups.runtime.data.sessions[].configured_binding.model`, `groups.runtime.data.sessions[].configured_binding.effort` | Binding saved with the session. |
| Saved provenance | - | `groups.runtime.data.sessions[].configured_binding_provenance.basis`, `groups.runtime.data.sessions[].configured_binding_provenance.field_sources{}` | Saved facts carry no config layer. |
| Session versions | - | `groups.runtime.data.sessions[].resolved_model`, `groups.runtime.data.sessions[].adapter_version`, `groups.runtime.data.sessions[].provider_cli_version` | From the session receipt. |
| Current profile | `current` | `groups.runtime.data.sessions[].current_profile.basis`, `groups.runtime.data.sessions[].current_profile.profile` | The same profile in today's config. |
| Current fields | - | `groups.runtime.data.sessions[].current_profile.fields`, `groups.runtime.data.sessions[].current_profile.fields{}.source` | Each value's config layer; null fields when unavailable. |
| Current values | `model`, `effort` | `groups.runtime.data.sessions[].current_profile.fields{}.value`, `groups.runtime.data.sessions[].current_profile.fields{}.value[]` | Model, effort, pools; the screen shows model and effort, each with its config layer. |
| Current profile error | - | `groups.runtime.data.sessions[].current_profile.reason` | Why; only when the profile cannot be read. |
| Current card | - | `groups.runtime.data.sessions[].current_profile.card{}.value`, `groups.runtime.data.sessions[].current_profile.card{}.value[]`, `groups.runtime.data.sessions[].current_profile.card{}.source` | Profile card text and its layer. |

## USAGE

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Section | `USAGE`, `provider-reported tokens` | - | Per peer token totals over the listed sessions. A session counts the sum of its asks where usage counts one ask (cc and the API peers), else its latest total (cx, ag). |
| Lower bound | `>=` | - | Before a session's `tok`, a peer's or session's `provider-reported tokens`, or a heaviest session's `input`: the measured count is a lower bound, displayed in rounded compact units. The exact measured count is in JSON. `?` means nothing was measured. A cache share beside it covers the measured asks only. |
| Session sum | `with/`, `without usage` | `groups.usage.data.sessions[].session_total.tokens`, `groups.usage.data.sessions[].session_total.input_tokens`, `groups.usage.data.sessions[].session_total.cached_input_tokens`, `groups.usage.data.sessions[].session_total.complete`, `groups.sessions.data.items[].session_total.tokens`, `groups.sessions.data.items[].session_total.input_tokens`, `groups.sessions.data.items[].session_total.cached_input_tokens`, `groups.sessions.data.items[].session_total.complete` | Per-ask peers only, and not on a store whose deliveries name no session (the latest receipt stands). A running ask is not part of the sum. `complete` is false when an ask has no usage, the session has more than 200 asks, or nothing was summed: the sums are then a lower bound (`>=` in the terminal), and the session counts as without usage. |
| Session | - | `groups.usage.data.sessions[].handle`, `groups.usage.data.sessions[].peer_id`, `groups.usage.data.sessions[].provider`, `groups.usage.data.sessions[].generation` | Keys. |
| No usage | - | `groups.usage.data.sessions[].telemetry` | Null when unreported. |
| Usage header | - | `groups.usage.data.sessions[].telemetry.schema_version`, `groups.usage.data.sessions[].telemetry.scope`, `groups.usage.data.sessions[].telemetry.attribution` | Record version and what it covers. |
| Usage counts | `heaviest`, `input`, `cache` | `groups.usage.data.sessions[].telemetry.reported{}`, `groups.usage.data.sessions[].telemetry.normalized{}` | Token counts. Cache percent is whole. |
| Usage evidence | - | `groups.usage.data.sessions[].telemetry.coverage.state`, `groups.usage.data.sessions[].telemetry.coverage.reason` | Whether usage was measured. |
| Scope coverage | `Telemetry coverage` | `groups.usage.data.coverage_by_scope[].stream_id`, `groups.usage.data.coverage_by_scope[].peer_id`, `groups.usage.data.coverage_by_scope[].complete` | Scopes with complete usage. |
| Scope counts | - | `groups.usage.data.coverage_by_scope[].terminal`, `groups.usage.data.coverage_by_scope[].measured`, `groups.usage.data.coverage_by_scope[].absent`, `groups.usage.data.coverage_by_scope[].unsupported`, `groups.usage.data.coverage_by_scope[].unknown`, `groups.usage.data.coverage_by_scope[].missing`, `groups.usage.data.coverage_by_scope[].coverage_start_seq` | Ended deliveries by usage evidence. |
| Sample | - | `groups.usage.data.sample_size`, `groups.usage.data.truncated` | Sessions returned, and whether cut. |

## CONTEXT

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Section | `CONTEXT` | - | Context occupancy per peer session. |
| Session | - | `groups.context.data.sessions[].handle`, `groups.context.data.sessions[].peer_id`, `groups.context.data.sessions[].generation` | Keys. |
| Occupancy | - | `groups.context.data.sessions[].context.percent`, `groups.context.data.sessions[].context.occupancy_tokens`, `groups.context.data.sessions[].context.window_tokens` | Percent, tokens used, window. |
| Occupancy evidence | `UNKNOWN` | `groups.context.data.sessions[].context.state`, `groups.context.data.sessions[].context.reason`, `groups.context.data.sessions[].context.source` | State, why unknown, source. |
| Occupancy time | - | `groups.context.data.sessions[].context.observed_at`, `groups.context.data.sessions[].context.window_reported_at` | Measured at. |
| Inspect ref | `inspect` | - | Ref for `monitor inspect-efficiency`. |
| Sample | - | `groups.context.data.sample_size`, `groups.context.data.truncated` | Sessions returned, and whether cut. |
| Total when cut | - | `groups.context.data.sample_total` (when present: the sample was cut) | Total sessions. |
| Page | - | `groups.context.data.session_page.returned`, `groups.context.data.session_page.total`, `groups.context.data.session_page.next_before` | Retained session page, newest created sessions first, plus the running ones when activity is selected; pass `next_before` to `--session-before` for older ones. |
| Lead read | - | `groups.context.data.lead_coverage.state`, `groups.context.data.lead_coverage.unreadable`, `groups.context.data.lead_coverage.not_read` | Lead read result. |
| Evidence rows | - | `groups.context.data.session_evidence.items[].kind`, `groups.context.data.session_evidence.items[].id`, `groups.context.data.session_evidence.items[].provider`, `groups.context.data.session_evidence.items[].active` | Leads and peers in one list; needs `activity` too. |
| Evidence peer keys | - | `groups.context.data.session_evidence.items[].stream`, `groups.context.data.session_evidence.items[].peer`, `groups.context.data.session_evidence.items[].handle`, `groups.context.data.session_evidence.items[].generation` | Peer rows. |
| Evidence context | - | `groups.context.data.session_evidence.items[].context.tokens`, `groups.context.data.session_evidence.items[].context.window`, `groups.context.data.session_evidence.items[].context.percent`, `groups.context.data.session_evidence.items[].context.at`, `groups.context.data.session_evidence.items[].context.reason` | Tokens, window, percent, time, why missing. |
| Evidence source | - | `groups.context.data.session_evidence.items[].context.source`, `groups.context.data.session_evidence.items[].context.window_source`, `groups.context.data.session_evidence.items[].context.basis`, `groups.context.data.session_evidence.items[].context.age_s` | Source and age, peer rows. |
| Evidence totals | - | `groups.context.data.session_evidence.total`, `groups.context.data.session_evidence.returned`, `groups.context.data.session_evidence.partial`, `groups.context.data.session_evidence.next` | Counts; `partial` rows lack tokens or window. |
| Evidence lead read | - | `groups.context.data.session_evidence.lead_read.state`, `groups.context.data.session_evidence.lead_read.unreadable`, `groups.context.data.session_evidence.lead_read.not_read` | Lead read result. |

## Envelope and groups

The title and DB lines, the fields around the groups, and the `overview` and `store` groups.

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Title line | `PeerHub`, `running`, `ATTN` | - | Version, UTC clock, running asks, lead tally, alert count. |
| Schema | - | `schema_version` | `2.0`. |
| Frame status | - | `status` | `OK`, `PARTIAL` or `FAILED`. |
| Read time | `read` | `read_at`, `decision.read_at` | When the store was read. |
| Errors | - | `errors` | Empty when everything was read. |
| Error per group | - | `errors{}` (when present: a read failed or was cut) | Error name. |
| Group status | `OK` | `groups{}.status` | `OK` or `ERROR`. |
| Group coverage | `Coverage` | `groups{}.coverage.read`, `groups{}.coverage.sample_size`, `groups{}.coverage.truncated`, `groups{}.coverage.reason` | `complete`, `partial` or `unavailable`, rows, and why. |
| Sample note | `sample` (when present: a detail section was cut) | - | `sample N/M` in a section head. |
| Selected groups | - | `selected_groups[]`, `available_groups[]` | Groups in this frame, and all groups. |
| Group preference | - | `preference.status`, `preference.source`, `preference.reason` | Where the group choice came from. |
| Store path | `DB`, `explicit`, `path` | `store_selection.path`, `store_selection.source` | Store and how it was chosen. |
| Store facts | `schema`, `size` | `store.schema_version`, `store.database_size_bytes` | Schema version and bytes. The terminal uses compact decimal byte units. |
| Store group | - | `groups.store.data.schema_version`, `groups.store.data.database_size_bytes` | The same, as the `store` group. |
| Overview peers | - | `groups.overview.data.peers[].peer_id`, `groups.overview.data.peers[].display_name`, `groups.overview.data.peers[].adapter_ref` | Registered peers. |
| Overview sample | - | `groups.overview.data.sample_size`, `groups.overview.data.truncated`, `groups.overview.data.session_sample_size`, `groups.overview.data.session_sample_truncated` | Peers and sessions sampled. |
| Overview peer total | - | `groups.overview.data.peers_total` (when present: more peers than the cap) | All peers. |
| Query count | - | `query_families` | SELECT statements used. |
| Profile cost error | - | `profile_cost_error` (when present: the cost config is invalid) | Message. |
| Decision store | - | `decision.store.source`, `decision.store.schema_version`, `decision.store.database_size_bytes`, `decision.separate_observation_store` | Store facts, and whether quota comes from another store. |
| Decision read state | - | `decision.db_read.state`, `decision.db_read.affected`, `decision.db_read.history_sampled` | `ok`, `partial`, `failed` or `unknown`, failed groups, whether history was cut. |
| Failed group | - | `decision.db_read.affected[]` (when present: a read failed) | Group ID. |
| Decision read errors | - | `decision.db_read.errors{}` (when present: the display-only quota read failed) | Error name. |
| Decision coverage | - | `decision.coverage{}` | Per group: `complete`, `sample_cap`, `query_error`, `not_selected`, `unknown`. |

The footer says how much was read. A read that failed or was cut (`ERROR`, `UNAVAILABLE`, or a failed, capped,
truncated or partly read source, wherever its state is stored) makes it `Coverage: partial`. This includes a partial
or unavailable GPU sample unless its reason is `utility_unavailable` or `refreshing`. Uncertain or old readings
(`UNKNOWN`, `STALE`) are exempt.
Otherwise it is `Coverage: complete`, or `Coverage: No scope evidence` when the coverage group holds no scope.

## diag --plan --json

The entry point for AI callers: pool actions, profile cards, load and the decision board. Top-level keys only.
See [planning options](commands.md#diagnostics-and-observation).

| Item | Terminal label | JSON path | Meaning |
|---|---|---|---|
| Schema | - | `schema_version` | `1.0`. |
| Status | - | `status` | `OK` or `ERROR`. |
| Read time | - | `read_at` | When the store was read. |
| Store | - | `store_selection` | Path and how it was chosen. |
| Legend | - | `legend` | Short key to the pool actions. |
| Pools | - | `pools` | Per pool: left, pace, forecast, action, reason, profiles. |
| Weekly gaps | - | `gaps` | Weekly pools compared with the baseline, percentage points. |
| Early restarts | - | `early_restarts` | Windows that restarted early. |
| Reset credits | - | `reset_credits` | Credit readings per provider. |
| Credit rule | - | `reset_credit_legend` | How a reset credit moves the window. |
| Load | - | `load` | Active asks, RAM (GiB) and CPU, sampled now. |
| Order | - | `order` | Sort order of the pools. |
| Excluded peers | - | `exclude_peers` | Peers the workspace policy excludes. |
| Task class | - | `task_class` | The `--class` filter, or null. |
| Class sample floor | - | `min_class_samples` | Samples needed before class statistics count. |
| Profiles | - | `profiles` | Profile cards, pools, rates and benchmarks. |
| Config files | - | `config_files` | Config files consulted. |
| Host | - | `host` | Version, CPU, RAM and GPU (GiB). |
| Running | `RUN` | `running` | `used` running asks, the `cap`, and `mine`, the number attributed to the caller. The summary keeps `run` as the used/cap pair and gives the caller count in `run_mine`. The caller count is null when identity or load is unavailable. |
| Peers | - | `peers` | Running asks and cap per peer. |
| Alerts | - | `alerts` | Alerts with a command for each. |
| Value pick | - | `pick` | Picked profile, or null. |
| Usable | - | `usable` | Usable reply rates. |
| Next step | - | `next` | What to do next when there is no pick. |
| Omitted | - | `omitted` | Counts left out. |
| Start admission | - | `start_admission` | Whether the workspace pact allows a start. |
| Rate note | - | `rate_note` | What the published rates mean. |
| Alert sources | - | `alert_sources` | Which alert sources were read. |
| Decision | - | `decision` | Monitor decision facts plus the DECIDE board (`families`, `host`, `lead`, `next`). |
| Value picks | - | `value_picks` | Best measured pick per family; only when there is one. |
| Monitor frame | - | `monitor` (when present: `--monitor GROUP`) | Monitor groups. |
| Helper Python | - | `helper_python` (when present: the helper Python has a problem) | Problem and path. |
| Error | - | `error` (when present: the profile config is invalid) | Code and message. |

## Change a display item

1. Change the code: the read model (`peerhub/extensions/monitor_*.py`) or the renderer (`peerhub/cli/monitor_*.py`).
2. Change its row here.
3. Change [monitor.md](monitor.md) if the meaning or layout changed.
4. Run `python -m pytest -q tests/communication/diag/test_monitor_fields_catalog.py`. It seeds a store and compares
   this page with the real output. It checks names, not meanings, so read the meaning you changed.
