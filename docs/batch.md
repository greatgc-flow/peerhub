# Batch runs

Choose a positive integer for `n` based on quota and available machine resources.
Validate the manifest with `--dry-run` before executing asks that spend provider quota.

```powershell
peerhub batch run tasks.json --batch-id review-001 --max-parallel n --dry-run --json
peerhub batch run tasks.json --batch-id review-001 --max-parallel n --json
```

`peerhub batch run --help` includes a JSON example for the manifest path argument.

Use `--receipt-only` to receive status and bounded review reports for up to eight tasks in manifest order. The execution exit code is unchanged and each available reply locator can be [checked against the original store](commands.md#ask). Use this flag on its own during execution.

A manifest row with `prompt_file` can set `role_file`. Both paths are relative to the manifest unless absolute. PeerHub joins the role, the resolved CLI adapter's tools advice and the task before starting any worker. Leave the `TOOLS:` header to PeerHub.

Use global `--db PATH` before `batch` to select a store. The parent resolves one
absolute store path for every worker, including tasks with different workspaces.
Both dry runs and execution resolve every task's effective profile and timeout policy in its workspace before starting workers or creating the store.
Invalid local settings reject the entire manifest with `invalid_manifest` and exit 1. The error names the task.
This validation runs offline and checks local configuration. Provider installation, login and quota are checked separately.
When exclusions are active, `storage_busy` means a lock prevented the policy check and `storage_corrupt` means a storage error prevented it. Both exit 4 before any worker starts.
`--batch-id` and `--max-parallel` are required. PeerHub does not cap the count.

Dry-run warnings cover equal or nested workspaces for writable pairs
(`workspace_overlap`), low free RAM (`free_ram`), high CPU load (`cpu_busy`), and two or
more tasks that can run at once on the ag third-party pool `3P-5H` (`third_party_parallel`;
see [ag quota pools](adapters/ag.md#quota-pools)).
Dry runs show the same `load` object as `diag --plan`. The text line includes the
ownership split when other or unknown asks are active. JSON provides
`load.active_by_relation` with null counts for an unavailable sample. Pool
attribution is available through `diag --plan`. See
`peerhub explain caller-ownership` for session setup.
When the selected store has settled or uncertain tasks from the manifest for the same batch ID,
`replay: N settled, M uncertain` appears before the load line. JSON includes both
counts in `replay`. Workspace overlap can invalidate a manifest.

The execution report totals task outcomes as `ok`, `failed`, `uncertain`, and `quota_refused`.

The UTF-8 JSON manifest contains only `tasks`, with at least one entry.

```json
{"tasks":[{"task_id":"review","peer":"cx","prompt":"Review the code"}]}
```

Each task requires `task_id`, `peer`, and exactly one of `prompt` or `prompt_file`.
Optional keys are `workspace`, `profile`, `writable` and `web` (both default false), `overlap` (`"read"`, see below), `class` (passed as `ask --class`), `timeout_s`, and `silence_timeout_s`.
The [web grant](permissions.md#web-access) applies to read-only tasks on supported CLI peers.
Omitted limits inherit the [ask timeout policy](config-hierarchy.md#ask-timeouts).
Overrides take finite positive seconds, and `"off"` disables silence. Unknown keys, including `stream`, fail.
Dry runs show the profile in the table and in JSON `profile_display`. Tasks without a
manifest profile retain `null` in JSON `profile`. They display `(default: PROFILE)`
when the effective default is a named profile, or `(peer default)` for a valid unnamed default.
API peers (`ca`, `oa`, `ga`) require a manifest `profile` to select a model.
IDs match `[A-Za-z0-9._-]{1,64}`. Task IDs must be unique and are case-sensitive on all platforms. Prompt files are UTF-8,
at most 1 MiB, and resolved relative to the manifest; workspaces must exist and
relative workspace paths use the current directory. Peers must be builtin aliases
or registered with a supported adapter. Prompts must contain non-whitespace text.

Workspace overlap asks the adapter, not the provider name (R-adapter-boundary). A task is a writer when it sets `writable`,
or when its provider's read-only mode is not an OS sandbox (`read_only_isolation` is not `os_sandbox`) unless the task sets
`"overlap": "read"`. Today cx is the only sandbox (`-s read-only`); ag (plan mode, #512) and cc (headless deny-by-default
permission rules) enforce read-only by their own policy, so their read-only tasks count as writers, and API peers have no
workspace and never overlap. `"overlap": "read"` (a manifest field; invalid with `writable`) accepts the trade-off for that
task: a tool the provider's policy misses could still write, and equal or nested workspaces then run side by side. Use it for
reviews of one checkout by cx and ag (or cc) together; leave it out when the workspace holds anything you cannot lose.
If either task writes, equal or nested workspaces reject the entire batch.
Streams and request IDs derive from the batch/task IDs; no stream override exists.

Reports contain identities, sessions, elapsed seconds, statuses, and the timeout policy for each task. A `batch_watchdog` event records the worker deadline and kill confirmation. Uncertain work requires durable evidence before it can be treated as settled. A FAILED or UNCERTAIN task whose ask reports an error
adds `cause` (the error message as one line, at most 200 characters; a `cause: ...` line in text), for example the adapter's
spawn failure behind `not_started` (#544). A task whose ask reports denied tool actions
(for example `reason: denied_empty` from an ag task) adds `denied_actions`, the denied tool names only, to its JSON
row and a `denied: NAME, NAME` line under its row in text. The names tell an out-of-workspace read from a denied shell
command. A writable task whose ask observed workspace changes adds `workspace_changes` to its JSON row and a
`changed: N files (...)` line in text (#515). Use
`--responses` to include replies.

| Status | Meaning |
| --- | --- |
| COMPLETED | Terminal delivery with a nonempty response and no error. |
| UNVERIFIED | Terminal delivery with an empty response. |
| FAILED | A worker spawn failure, an unusable reply, or evidence of no execution. Quota refusals have reason `not_executed:quota_exhausted` or `not_executed:usage_limit` and count under `outcomes.quota_refused`. |
| UNCERTAIN | Launched worker without proof of a terminal or unexecuted result. |
| BLOCKED | Unlaunched cancellation, or earlier work/claims block this invocation. |

Exit 0 requires every task COMPLETED; exit 1 covers other statuses and invalid
manifests/options. Argparse syntax errors exit 2. Omit `--json` for a compact table.

For `cx_sandbox_start_failed`, a verified read-only ask settles as `incomplete` and counts as
`FAILED`. A writable ask holds its stream and counts as `UNCERTAIN`.

`--responses` adds every COMPLETED task's reply. JSON adds a `response` field to each included task. Text
adds a `--- TASK reply ---` block after the table, in manifest order. Replies can
contain separator lines themselves, so use `--json` for machine parsing. Dry runs
and tasks with other outcomes have no reply text. To read a stored reply later,
use `peerhub record read --stream <stream> --json`.

### Votes and reviews in one command

```powershell
peerhub batch run --prompt-file review.md --to <peer-a>:<profile-a> --to <peer-b>:<profile-b> --class review --batch-id ID --max-parallel n --responses
```

Each `--to PEER[:PROFILE]` becomes one fresh read-only task (task ID = the profile, else the peer) in its own empty
folder `<store dir>/work/batch/<batch-id>/<task-id>`, created when missing; distinct folders pass the overlap check
although ag and cc count as writers. `--class` (default `review`), `--timeout-seconds`, and `--silence-timeout-seconds` apply to every task. It cannot be combined with a
manifest; a repeated target, an empty profile or a folder outside the store fails before anything is created. Use a
manifest for different prompts, file-backed reviews or writable tasks. For a file-backed review, set `workspace`
to a separate [Git-free export](permissions.md#read-only-reviews-of-a-checkout) per reviewer and omit `writable`.
For an empty workspace, put the evidence in the prompt.
- `peerhub batch run votes.json --batch-id vote-001 --max-parallel n --responses`
- Replies are in the report (before 0.24.13: `peerhub record read --stream <stream> --json`).
- Measured 2026-11-14: three peers answered in 11 s.

Use the following as prompt files for `prompt_file` in a batch manifest or
`--query-file` in an ask. Replace `<facts>` with the task and its supporting
material. Keep repository paths, excerpts, decisions and other task facts after
the fixed instructions.

### Inline ag recipe prompt

```text
Use only the inline facts below. Do not use tools. Complete the requested task and return the result.

<facts>
```

### ag file-read recipe prompt

```text
Use only your file read tool. If a file cannot be read, say so. Complete the task below.

<facts>
```

### Fresh-stream handoff prompt

```text
Continue the work using the decisions, open work, and file references below.

<facts>
```

### Batch task prompt

```text
Complete the task below. Report the result and any blockers.

<facts>
```

### Batch vote prompt

Supply the [reviewer frame](roles/reviewer.md#scoring-review) with `role_file` or in the prompt packet.

```text
Review the proposal and evidence below. Reply using the supplied reviewer frame.

<facts>
```

Ctrl+C, SIGTERM, or Windows Ctrl+Break stops launches and terminates worker trees.
Windows tree termination is guaranteed when confirmed; unconfirmed termination
reports `UNCERTAIN` with `kill_unconfirmed`. POSIX termination is best-effort;
detached providers may survive. Started cancelled tasks are UNCERTAIN; queued
tasks are BLOCKED. Inspect `peerhub diag health` and effects before continuing.

Resume by rerunning the same manifest and batch ID: settled asks replay their
durable results. Keep their prompt, peer, profile and workspace/write binding.
Never change batch ID to bypass uncertainty or a live claim; wait or reconcile.
The runner supports flat tasks and explicit parallelism. Dependencies, retries, budgets
and failover are outside the manifest contract. The caller sizes the wave from quota
evidence. Each ask applies its usual quota checks and a quota refusal affects only that task.
COMPLETED describes delivery.

## Dependent read-only tasks

```powershell
peerhub batch run MANIFEST --chain --batch-id ID --max-parallel=1
```

A chain runs two to eight `lookup`, `review` or `vote` tasks, one at a time in manifest order.
Each task after the first sets `after` to the preceding task's `task_id`. Use
an existing workspace and a `cx` seat. Each task starts a fresh session with
the read-only sandbox and approvals disabled. `--dry-run` validates
the chain and displays its derived stream and request IDs without claiming
the ID or starting a task.

A lookup advances on a clean, attributable reply. A review or vote advances
on a complete `AGREE` report with clean evidence. Review and vote prompts
include the required report frame. An objection, incomplete evidence, binding
drift or cancellation stops execution. Start any writes in a separate ask.
PeerHub uses `PEERHUB_BATCH_CHAIN_BINDING` internally to verify each worker's
seat and prompt and match any recovered reply to the same attempt.

Each chain ID is single-use for its store. Under `<store>.chains`, the chain's
hashed directory holds `claim.json`, one `step-N.json` per attempted task and
`final.json` after completion or a block. Execution requires a local Windows
store path. The CLI prints the committed JSON receipt with the default output
options and exits 0 for `completed` or 1 for `blocked`. A reused ID or evidence
storage failure exits 4. If the process stops before emitting a receipt,
inspect the saved evidence and use the exact reply locator in the original store.

## Choosing profiles and concurrency (manual)

The caller selects the profile and decides how many tasks to run based on quota and machine resources.
Tiers: `standard` = eco, `effort` = normal (default for implementation), `deepthink` = quality,
`<peer>.<top>` (`cx.astra`, `ag.neon`, `cc.fable`; one per CLI family) is opt-in and never a default. Use at most one top-tier seat for hard analysis, design or review when the stage's usual tier is insufficient.
`ag.effort` (Helium Medium) and `ag.deepthink` (Neon Medium) give a batch two distinct Gemini model families on the same quota pool. `ag.neon` is the opt-in top seat (Neon High) for hard read-only review. When two Gemini seats vote, use one Helium seat and one Neon seat. `ag.sonnet` and `ag.opus` use Sonnet Medium and Opus Medium on 3P, independently of cc's pool. Pair either with a different model family, including when a cc seat is available.

### Choosing by value and context cost

- Choose by value: the cheapest profile that meets the task's quality bar, not the newest or most expensive. Start at the profile's effort. Each effort step costs about 1.4x to 2.2x and can cost far more, so raise it only after a verified miss. Re-measure with the [profile matrix](benchmarks/profile-matrix/README.md) when models or prices change.
- Every tool call re-reads your whole context, and a cold cache is written again (Claude Code subscriptions: after 1 h idle). Batch tool calls, compact or hand off at a task boundary before a long wait, and keep one model per session. Resume a stream for follow-up work on the same files. Use a fresh one for a new task or an independent review. ([#1295](https://github.com/greatgc-flow/peerhub/issues/1295))
- Web research: `"web": true`, read-only tasks only ([web access](permissions.md#web-access)).
- Edits: set `writable`; each peer's limits differ ([capability policy](permissions.md#capability-policy-one-for-every-peer)).
- Structured verdicts: `vote` and `review` asks ([cc](adapters/cc.md#current-contract), [cx](adapters/cx.md#current-contract); ag uses [text frames](adapters/ag.md#current-contract)).
- Sub-agents inside one ask: see the [lesson](lessons.md#peer-sub-agents-inside-one-ask-peer-subagents); read-only ag asks have [none](adapters/ag.md#current-contract).

### Context windows

For work that needs long context, compare the reported windows below. They describe the model on the named
peer. Session history and tool results also use that window. Unknown means the
[packaged data](../peerhub/config_data/model-defaults.toml) has no window recorded for that peer and model.
Check the effective profile card with `peerhub profile show ID` or `peerhub explain ID`.

| Peer | Profiles | Context window |
| --- | --- | --- |
| cc | `cc.standard` | 1,000,000 tokens |
| cc | `cc.effort`, `cc.deepthink`, `cc.fable` | Unknown |
| cx | `cx.effort`, `cx.deepthink` | 475,000 tokens |
| cx | `cx.standard`, `cx.astra` | Unknown |
| ag | `ag.standard`, `ag.effort`, `ag.deepthink`, `ag.neon`, `ag.sonnet`, `ag.opus` | Unknown |
| ca | `ca.standard`, `ca.effort`, `ca.deepthink` | Unknown |
| oa | `oa.standard`, `oa.effort`, `oa.deepthink` | Unknown |
| ga | `ga.standard`, `ga.effort` | Unknown |

### Suggested seats

For independent replies with facts inline, start with these pairs. Check current availability with `peerhub diag --plan`.
For when to request independent review, see the [PR gates](../CONTRIBUTING.md#releasing).

| Class | Profiles |
| --- | --- |
| vote | `ag.standard`, `cx.standard` |
| review | `ag.deepthink`, `cx.effort` |

**H. Balancing rule**

1. Read `peerhub diag --plan` for owner exclusions, freshness and each pool's action. The plan derives its PACE thresholds from `PLAN_SPEND_PACE_PT` and `PLAN_REST_PACE_PT` in [quota policy](../peerhub/core/quota_policy.py).
2. Choose the lowest tier that fits the task class and check the profile card. For a parallel wave, follow the [parallel wave procedure](#parallel-work-over-the-least-quota) and compare PACE among eligible candidates that fit.

The plan shows the Gemini windows `G-5H` and `G-7D` and labels unverified profile mappings.
The legacy `A-7D` window shows `n/a` when omitted from a complete report.
See [Antigravity quota pools](adapters/ag.md#quota-pools) and the
[0.26.11 release notes](../CHANGELOG.md#02611---2026-11-25) for when Antigravity stopped reporting it.

For an AI planning a parallel wave, `peerhub explain parallel-quota` summarizes the [parallel wave procedure](#parallel-work-over-the-least-quota).

**I. Concurrency**

PeerHub does not cap the caller's `--max-parallel`. Before each launch, the runner checks available RAM and CPU load.
While batch asks are running, it holds further launches and polls every few seconds when either
reading reaches its warning condition. With no batch asks running, it starts the next task and prints
the warning. Already running tasks continue. Unavailable readings show `?` and do not block launches.

| Resource | Warning condition |
| --- | --- |
| Free RAM | Below 6 GB |
| CPU load | At or above 80% |

The JSON `cpu_busy_pct` reports system-wide CPU utilization sampled over a short interval.
Read the load line before launching lanes, count other sessions' asks, and hold new work
at 80% CPU or higher. A standalone ask warns with the sampled load facts and proceeds
under CPU pressure. Low RAM keeps bounded protection when other asks are active.

If a provider throttles, reduce concurrency; do not reroute the same work to another peer.

Run one heavy local job (full test suite, build) at a time on a host. Two at once can take longer than one after the
other. Sessions that share the host agree on the order by message. Quote a duration only with the host load beside it.
([#1334](https://github.com/greatgc-flow/peerhub/issues/1334))

<a id="parallel-work-over-the-least-quota"></a>

### Size a parallel wave

The plan holds stale headroom for a peer-scoped refresh. Decisions about spending quota use current readings.

Read owner exclusions first, then freshness and each profile card’s use and avoid guidance. Compare PACE among candidates that fit the task. The plan prints facts in pool group, then profile id order.

1. `peerhub diag --plan` shows pools from stored evidence and the `load:` line with distinct active asks by peer, in-flight counts for each pool, free RAM, and CPU load and logical cores, sampled now. With `--json`, read the `load` object. `peerhub monitor` is the human screen. Missing or over-15-minute evidence needs a refresh if the launch depends on it. A pool's own freshness limit can expire sooner. Use DECIDE to compare measured quality, cost and time within each CLI family, then read PICK or monitor NEXT for the shared recommendation. Check HOST before starting more lanes and use LEAD to see the latest measured context size. Set `--max-pace-pp N` (or a peer override such as `CX=20`) when the session needs a stricter pace limit, and `--pace-until TIME` to restore the usual advice at a timezone-qualified ISO 8601 time. When a refresh is needed, use the plan's scoped command, then read the plan again. See [probe costs](implementation/OBSERVATION_PROBES.md) for when agy can consume model tokens.
   Compare the displayed effective action with the pool's own health. In JSON,
   use `binding` to identify the action gate, and consult the
   [plan field reference](commands.md#diagnostics-and-observation) for
   `target_pct_per_hour`, `left_pct`, `pace_pt`, `resets_in_seconds`, `health`
   and `action`. JSON preserves numeric precision.
2. Check every pool used by a candidate profile, including short windows that can gate it. Short windows that have reset show their own refresh advice and contribute no weekly gate. JSON rows also include profiles, age_seconds, ttl_seconds, fast, family, parent, and gates. A profile listed under several pools spends each of them.
3. Split into independent tasks (no shared files, one workspace per writer, ag a private empty one), the lowest tier that fits, one fresh ask each with facts inline, a different model per vote.
4. Choose `n` based on eligible pools and the available machine resources, then run `peerhub batch run tasks.json --batch-id ID --max-parallel n`.
5. After each wave, refresh only if the next launch depends on a stale pool. For stale Codex evidence, run `peerhub observation refresh --peers cx`. Read `peerhub diag --plan` again after refreshing. Keep a margin for in-flight spend the readings do not show yet. A task refused for quota is reported per task and the rest of that manifest still runs. The same batch ID replays settled tasks. Drop pools that turn `rest` or `blocked` and defer if no usable pools remain.
   Parallel ag asks were seen to spike G-5H. Account for that spend when deciding whether the next wave needs fresh G-5H evidence.
   The load line counts asks owned by another caller once, even if they use several pools. Its
   `in-flight n/a pools:` clause lists other mapped in-flight pools, with `+K` for any names
   beyond the display limit. Leave margin for in-flight and unmapped asks. JSON `load.by_pool` includes all mapped pools.
6. After an uncertain ask, check `peerhub diag running` and `peerhub diag health --stream STREAM`, then follow the [interrupted ask procedure](monitor.md#recover-an-interrupted-ask).

To make a shared pool last until a time before its reset, divide its `effective_left_pct` (`diag --plan --json`) by the
hours until then. That is the budget per hour for all sessions together. Agree on each session's share and on the level
the pool should have at two or three times in between, and compare the reading then. After a reset, use
`target_pct_per_hour` again.
