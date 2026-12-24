# Configuration and store selection

This page describes the current public CLI. The legacy `config`, `node
bind-profile`, and `backup` CLI commands were retired; historical designs are
retained in [the design index](design/README.md).

## Store

The store is `.peerhub/core.db`. Discovery picks the nearest one (current directory, then parents); `--db PATH` takes precedence over `PEERHUB_DB`, then discovery (nearest wins). If discovery misses inside a Git worktree, PeerHub asks Git for the common directory and searches the main checkout and its parents. This fallback requires Git >=2.36. A local store still wins. `peerhub diag health` reports `store_selection` (the path and how it was chosen: `explicit`, `env`, `discovered`, `default`).

Put the global `--db PATH` before the subcommand. An explicit missing path is never redirected to another store. `ask --workspace DIR` searches only that directory, then Git's main checkout root on a miss (never its parents), unless a database was explicitly selected. A main root already searched is skipped. Without an explicit selection, a discovery miss exits 5 with `[store_missing]` and a `next:` hint before creating files or contacting providers. To bootstrap a new store, including with `peer register` in a fresh directory, pass `--db .peerhub/core.db` or set `PEERHUB_DB`. Read-only commands do not create a missing store even when explicitly selected.

See [store recovery and upgrades](windows.md#upgrade) before restoring a backup. Stop clients before restoring a store and reopen them afterward. Snapshot and
bundle restores fence old CoreStore instances from reads and writes using
`workspace.generation`; changes to the bundle rollback marker `restore.epoch`
also fence old instances. A stale instance raises `StoreReplacedError`.

Monitor and diagnostics exit 5 before probing when the selected database is
missing. Initialize it explicitly with
`peerhub --db <path> peer register --peer <id> --name <name>`.
`observation refresh` also needs an explicit `--db` or `PEERHUB_DB` to bootstrap a missing store.

Keep developer scratch, such as live-gate reports, under `.peerhub/work/`.
The top of `.peerhub/` holds the store and its `restore.epoch` metadata.

Repeat the same `--db PATH` on every command in a recipe to keep `PEERHUB_DB` from redirecting a later step.

### After moving a workspace root

Store selection follows the current workspace, but records and external tools
may retain absolute paths from before a move. First stop PeerHub clients and
workers, then select the intended store explicitly with `--db` (or verify
`PEERHUB_DB`) and run `peerhub diag health` to confirm the selected path. Keep
the store and its `restore.epoch` together; moving or restoring a database is
covered by the [store recovery procedure](windows.md#upgrade).

Do not edit stored paths with SQL or a text replacement. Inventory any old-root
references read-only, record their table/field, owner, and whether a current
reader actually consumes them, and separate immutable history and external
paths. If no live consumer needs retargeting, retain the historical values and
document the new root for operators. If a live consumer is confirmed, stop and
obtain a reviewed, backed-up, lineage-fenced retarget procedure before changing
data. A moved path alone does not authorize store mutation.

### Move from a shared store to one per project

A user-level `PEERHUB_DB` selects one shared store for launchers that inherit it and have no `--db`. Move nothing: SHARED (its absolute path, as `peerhub diag health` shows today) stays. A session finishing old asks, batches, follow-ups or runs keeps SHARED until done; only then it switches. Read earlier conversations with `--db "SHARED"`. Switch one project at a time.

1. **List its launchers:** session settings, scripts, scheduled jobs, monitors.
2. **Create its store.** NEW is the absolute path of `core.db` in a folder that does not exist yet, outside every project and Git checkout, using the layout `STORES/PROJECT/.peerhub/core.db`. Run `peerhub --db "NEW" peer register --peer local --name local`.
3. **Point every launcher at NEW:** set the project's own `PEERHUB_DB` to NEW in its environment, because the programs it starts inherit it. Remove every `--db` override from the launcher and its scripts.
4. **Check each launcher** before it runs again: in the same start folder and environment, run `peerhub diag health` in place of its command. It must show NEW with `(env)`. `PARTIAL` with exit code 4 is expected while a new store has no `observations` table.
5. **Start new work** on new streams, with a regular `ask` first. Restart running monitors.

When all projects have switched, remove the user-level variable (an empty value is not enough), restart the programs that start shells, and repeat step 4 everywhere. From then on, a forgotten launcher finds an old store or none.

**Going back:** set `PEERHUB_DB` to SHARED in every launcher, remove any `--db` overrides, and repeat step 4 expecting `SHARED (env)`. Restart running monitors. Work done in NEW stays in NEW.

**Not carried over:** streams, history and account bindings. Bind extra accounts again before asking. For the monitor, copy the project's `.peerhub/config/models.toml`, if any, to `config/` beside NEW.

**Cost:** each store keeps its own quota readings and refusals. An eligible default-account ask attempts a refresh when its store has no matching quota observation from the last 15 minutes and it can acquire the refresh lock. A [workspace pact](#share-one-host-between-workspaces) limits running asks across stores.

## Model profiles

`ask --profile` resolves profile fields from workspace, then global, then
packaged defaults (highest priority first):

| Layer | File |
|---|---|
| Workspace | Nearest `.peerhub/config/models.toml` in the workspace or its parents |
| Global | `~/.peerhub/config/models.toml` |
| Packaged | `peerhub/config_data/model-defaults.toml` |

If the workspace and its parents have no file, a linked Git worktree also searches the main checkout and its parents.
`diag --plan --json` lists the global and workspace candidates in `config_files`, with each layer, path and existence.

Quota probes read `PEERHUB_CLAUDE_CONFIG_DIR` (the Claude configuration directory for the cc usage probe; else `CLAUDE_CONFIG_DIR`), `PEERHUB_SYS_DIR` (a portable installation directory, as `--system-dir`), `PEERHUB_NPM_GLOBAL_DIR` (where npm installed `claude` and `codex`), `PEERHUB_AG_BINARY`, `PEERHUB_CC_BINARY` and `PEERHUB_CX_BINARY` (the exact provider executable a probe runs) and `PEERHUB_AG_STATUSLINE_LOG` (an agy status-line log to read instead of starting agy).
`PEERHUB_WORKSPACE_PACT` (path to an opt-in workspace pact file that limits cross-workspace starts) and `PEERHUB_WORKSPACE_ID` (this workspace's identifier in that pact); with neither set the pact is inactive. See [share one host](#share-one-host-between-workspaces).

`PEERHUB_CONFIG_HOME` replaces the global config directory. A missing file in
that directory contributes no values; it does not select another global root.
Malformed selected files are errors. Profile entries merge by field, with
`schema_version = 1` and entries under `[profiles."<peer>.<profile>"]`.
An explicit `--model` or `--effort` overrides the resolved profile defaults.
Without `--profile`, the vendor CLI supplies its defaults unless explicitly
overridden. Configuration does not prove model availability.

### Launch options

The packaged `[launch_options.<peer>]` table lists the available CLI switches.
Set the same key in global or workspace `models.toml` to override it. Workspace
values win per key. An ask uses its target workspace. A standalone quota or account
probe uses the invoking directory. See [named options and verification](adapters/cli-options.md#named-options)
for accepted values, the switch list and the lead verification command.

### Ask timeouts

The packaged total is 1800 seconds for `vote`, `review`, and `plan`, 3600 for
`implement`, and 600 for `lookup` and `other`. Unclassified asks use `other`.
With `--writable -p effort` (including qualified effort profile IDs), the
packaged total is at least 1800 seconds. Configured totals and
`--timeout-seconds` take precedence. A writable CLI ask with a total budget
over a minute reports one checkpoint in the final minute. Text modes show it
on stderr as it happens. Ask JSON includes it in the `stderr` field on completion.
Packaged silence is `off`. Set fields in `[ask_timeouts.<class>]` in `models.toml`.

```toml
[ask_timeouts.review]
total_seconds = 2400
silence_seconds = "off"
silence_by_adapter.cx = 300
```

Workspace and global overlays use the model profile discovery rules above.
An adapter-specific silence entry wins within its layer. A CLI or Python
argument wins over the files. Python uses `None` for explicit silence off.
Batch preserves the resolved values and their sources between parent and child
through the internal, scoped `PEERHUB_BATCH_TIMEOUT_POLICY` environment value.
The worker consumes it at entry, and provider environments omit it.

The total deadline of a launched native CLI ask (including `ca`) is
saved with the launch reservation and survives caller exit (#563).
The detached reaper or a later repair can enforce the deadline after
verifying the workspace generation, claim and recorded process tree.
On Windows the launch gate assigns the provider to a private Job Object.
An enclosing job that denies breakaway can still control the reaper's
lifetime. On POSIX the provider runs in its own session, which must be
verified before signalling. An unverifiable tree keeps its claim.

The deadline decision is recorded before signalling. Claim expiry follows
verified cleanup. A recorded deadline decision followed by confirmed cleanup
produces a total `runtime_timeout`. The evidence marks signal attribution
unknown if signalling could not be confirmed. Exit evidence without a
deadline decision produces `processes_dead`.
The ask remains uncertain and its stream offset stays held. See the
[interrupted ask procedure](monitor.md#recover-an-interrupted-ask).

### Dispatch exclusions

The owner can exclude built-in adapter kinds with this setting in `models.toml`. Replace the placeholder with
one of `cc`, `cx`, `ag`, `ca`, `oa` or `ga`.

```toml
[dispatch]
exclude_peers = ["<peer>"]
```

`ask` and `batch run` combine the global file, the calling directory's workspace file and the target workspace file.
An empty array in one file preserves exclusions from every other file. The policy applies to every profile and
registered peer ID using the excluded adapter kind. An invalid value produces `profile_config_error`.

`dispatch_excluded` (exit 2) names the source files before a prompt is stored. Batch checks all tasks before its
first launch and names the offending task. A stale pool reading for a selected profile produces one advisory
warning on stderr with the affected pools and a scoped refresh command. A pool that the newest refresh left out
while that refresh is still fresh is named as not reported by the last refresh, without a refresh command (#1201).

### Profile cards

Each packaged profile carries a short card for AIs choosing a profile: `use_for` and
`avoid_for` (at most 80 characters each), `traits` (1-3 items, at most 40 characters each),
`evidence` (lesson ids, repo paths or `#issue` numbers) and `card_checked` (`YYYY-MM-DD`).
Cards can also show `effort_evidence` (up to 80 characters) and a `fallback` (a qualified same-peer profile ID).
Setting any card key requires `evidence` and `card_checked`.
A card is bound to the binding it was checked against: when a higher layer changes
`selection_mode`, `model` or `reasoning_effort` (a different value, not a repeated one), the
inherited card is dropped and only that layer's own card keys apply. `peerhub explain ID` (an exact
profile id is matched before lessons) and `peerhub profile show ID` print the effective card with the
layer of each key, `profile list` shows a truncated `USE FOR`
column, and `--json` carries the full `card`. The loader checks card format only; the repository
test suite checks that packaged evidence paths and lesson ids exist (issue refs: format only) and that
`card_checked` is not older than the profile's `checked` date.

Four more optional profile keys (0.25.0): `alias_of`, `effort_override`, `suggest` and `measurement`
(see [model profiles](model-profiles/README.md)). They merge by field like the others and are not binding keys,
so setting them does not drop the card. The legacy boolean `suggest` is accepted for compatibility and ignored for planning.
An alias resolves effort in layer order across its `effort_override`, its `reasoning_effort`, and the
target profile's `reasoning_effort`. Within one layer, those keys win in that order.

### Model rates and benchmark cards

`[model_rates."<model id>"]` records `input`, `cached`, and `output` prices per
million tokens, `unit` (`credits` or `usd`), a pricing URL or array of URLs in
`source`, and the `checked` date in `YYYY-MM-DD` format. Rates merge by field
through packaged, global, and workspace layers. Changing `unit` requires a
complete rate in the new unit. Lookup uses the exact model ID first. For agy,
an effort-qualified slug can fall back to its base model's rate.

`[cache.<runtime kind>]` (`cc`, `cx`) records the prompt cache lifetime `ttl_seconds`,
the `write` price as a multiple of `input`, `after_ttl` (`cold`, or `unknown` when a
later resume may still hit the cache), and `source` and `checked` as above. It merges
by field like the rates. The resume estimate uses it with the exact model ID's rate.
Claude Code with an API key or usage credits gets a 5-minute lifetime: set
`ttl_seconds = 300` and `write = 1.25` under `[cache.cc]` with your own `source` and
`checked`; without that, turns that only wrote the 5-minute cache get no estimate.

A CLI profile can carry a `bench` inline table with `checked`, `model`, `effort`,
`task`, `score`, `seconds`, `cost`, and `evidence`. Use the model rate's unit for
the measured cost per task. Enter the score as a percentage from 0 to 100 or a
fraction such as `"111/115"`. The measured model ID and effort must match the
effective binding, including an alias override or an effort encoded in an agy
model slug. Aliases need their own cards. A different `ask --model` or `--effort`
binding has no benchmark evidence from the profile card.

Rates, durations, and costs must be finite and nonnegative. `profile check`
validates the configuration. A rate is marked `old` after 45 days. A missing
rate displays as `-`. The packaged Codex card uses Standard speed credits.
Claude and Gemini rates use USD API list prices. Published rates give relative
weights within a CLI family. Subscription draw is unmeasured.

See [model profiles](model-profiles/README.md) for packaged values and the refresh procedure, and
[profiles.py](../peerhub/extensions/adapters/profiles.py) for the loader.
Keep credentials with the vendor CLI's authentication mechanism.

### Refresh a local overlay

From a source checkout, put only the proposed values in a separate TOML file.
For example, this proposal changes effort on one profile.

```toml
[profiles."cx.effort"]
reasoning_effort = "low"
```

Use `[remove]` with entries such as `"cx.effort" = ["reasoning_effort"]` to remove an overlay field and inherit it
from a lower layer. An empty profile table requests fresh verification of the existing effective binding.

```powershell
python -m tools.profile_refresh plan proposed.toml refresh-plan.json --scope workspace --workspace .
python -m tools.profile_refresh apply refresh-plan.json --dry-run
python -m tools.profile_refresh rollback refresh-plan.json --dry-run
```

Use a new plan filename. For a workspace edit, select the directory containing the workspace overlay with
`--workspace` when discovery finds an inherited one. Select `--scope global` to target the global file and still preview its effect in the
given workspace. The preview includes alias dependants, exact pool mapping, fallbacks, card values and winning
layers. Resolve any workspace shadowing before verifying a global edit.

After approving the diff and quota spend, run `verify` and then `apply`.

```powershell
python -m tools.profile_refresh verify refresh-plan.json --evidence refresh-probes.json
python -m tools.profile_refresh apply refresh-plan.json --evidence refresh-probes.json
python -m peerhub profile check --workspace .
```

`verify` checks the staged catalog and CLI version and probes each distinct effective binding once. Missing
relevant evidence can hold verification even if `profile check` returns 0. A quota-pending probe leaves the
previous binding active. `apply` rechecks both overlay revisions and the executable identity, replaces the
target file atomically, and reads the effective profiles back. It preserves unrelated TOML values, including
dispatch exclusions. The file is reserialized and comments and layout can change. Try the binding in a fresh
ask after applying. Existing turns use their recorded binding.

Keep the plan for `python -m tools.profile_refresh rollback refresh-plan.json`. Rollback checks the applied
fields and their receipts before restoring just those fields. It preserves later edits to other fields and
refuses conflicting changes. The overlay's `profile_refresh` table holds tool-owned verification receipts.
After a PeerHub upgrade, `python -m tools.profile_refresh plan refresh-plan.json prune-plan.json --prune`
previews removing tool-owned fields that still match their receipts and now match packaged defaults.

## Share one host between workspaces

A workspace pact limits or stops the asks of several workspaces on one host, also when each has its own store. Set
`PEERHUB_WORKSPACE_PACT` to the absolute path of the shared file and `PEERHUB_WORKSPACE_ID` to your name in `workspaces`.
With a pact path set, a missing or malformed ID defers every ask of that session. Sessions without a pact path run
without the pact. The people or leads who share the host agree on the file and on who edits it.

```json
{"version": 1, "workspaces": ["project-a", "project-b"], "peer_caps": {"cx": 2}, "total_cap": 4,
 "min_free_ram_gib": 8, "pause_reason": null, "expires_at": 4102444800}
```

- `peer_caps` (by adapter, for example `cc`, `cx` or `ag`) and `total_cap` limit the asks of the listed workspaces that
  run at one time. An ask over a cap, or with less free RAM than `min_free_ram_gib` (a whole number, at least 1), is
  deferred. A workspace name can use up to 128 characters: letters, digits, `.`, `_` and `-`.
- All seven fields are required. A missing file, an unknown field or a bad value defers every ask of the sessions that
  use the pact, so write a new file beside it and move it over the old one in one step.
- `pause_reason` stops every new ask of every listed workspace, yours too, until someone sets it back to `null`. It does
  not end by itself. Use it only when the host must be free of asks, for example before an upgrade, not to announce a
  local job. Running asks continue.
- `expires_at` is in Unix seconds (the example is 2100-01-01 00:00 UTC; set your own). After it, every new ask of the
  listed workspaces is deferred until someone renews the file.
- A stopped ask does not wait: it ends as `deferred` with the reason, and a batch task as `FAILED`, `not_started`. Repeat
  it with the same request ID (for a batch, run it with the same batch ID) when starts are allowed again. A different ask
  to the same peer on that stream closes it; then send it with a new request ID.
- `diag --plan` shows in its `START` lines whether the pact defers a new ask, and the caps in `RUN`. The used counts in
  `RUN` cover your own store only.
- Every session needs write access to the folder of the pact file: PeerHub keeps `<file>.slots.sqlite3` there.
- A workspace that is not in the list is not limited.

## Profile measurements and stream budgets

`peerhub profile stats [--json]` reads the selected SQLite store on demand. Each stored
ask prompt with a named profile counts once, including asks without a measurement.
The latest delivery attempt supplies the measurement. Model and effort come from the
stored binding, session mode from the accepted session, and wall time from the fenced
start and terminal timing. Token counters come from each delivery's provider telemetry.
The existing `bridge_session_history.usage_json` stores the session's latest usage.
`bridge_session_usage_coverage_*` and `bridge_session_latency_daily` roll up monitor
metrics by stream and peer. Profile stats use the underlying delivery evidence, and
quota readings come from the existing `observations` table. The additive migration
installs only the outcome history and attributable quota deltas.
Delivery-scoped counters apply directly to the ask: cc, ca, oa and ga report one ask, also
for stored cc rows labelled `session_cumulative`. For session-cumulative counters (cx and ag),
PeerHub subtracts the previous delivery's values for the same stream, peer, and session
handle. The first delivery of a fresh session has no previous delivery and takes its values
as they are, because the session starts at zero. A counter is unknown when either value is
missing or the current value is lower, as can happen after compaction. `profile stats --class C` keeps only asks recorded with that task class (`ask --class`).
Each ask also gets a reply state from its latest delivery: `usable` when the stored terminal reply is not empty and
carries no error, `open` while a delivery without a result (or a prompt not yet delivered) still holds a live claim,
`refused` when no reply was spent (no delivery, a prespawn failure, a provider refusal before work), otherwise `failed`.
Each refused or failed ask has one cause, read from stored evidence (`refused_causes`: `no_delivery`, `prespawn`,
`quota`, `limit`; `failed_causes`: `denied`, `empty`, `error`, `quota`, `config`, `provider`, `timeout`,
`process_lost`, `no_result`, and `marked` for a usable reply the lead marked). `replies` counts the four states (text
`REF` shows refusals); `usable_pct` (text `OK%`) is usable replies over usable plus failed (refusals are not counted),
where a reply the lead marked `rejected` or `retried` is not usable; and
`pool_pct_per_usable_answer` (text `POOL/OK`) divides the attributable pool points of finished asks by usable replies.
With `diag --plan --class <class>`, each eligible profile shows its usable percentage and finished-ask count once the class reaches `PLAN_MIN_CLASS_SAMPLES`. A delivered, nonempty reply with no error counts as usable until marked, so this rate is an upper bound on usefulness.

Mark a reply when you discard it as unusable; an unused but sound reply is not marked. `outcomes` counts the marks themselves. Stats average each metric over asks with an attributable
value. Zero counts toward coverage. Cache-read percentage divides the sum of per-ask
cache reads by total prompt tokens over asks with both counters and a positive prompt
total. Claude reports fresh input separately from its cache counters. Antigravity's input
count excludes cached input, so its input and prompt totals add the cached tokens. The p50 uses
measured wall times.

The text table shows one row per profile, with compact durations, rounded input and output
averages (using `k` and `M`), and the latest benchmark date. `TOK%` is the share of asks
with both input and output counts. Missing values appear as `-`. JSON retains the
per-metric coverage and full measurement values, with `null` for unknowns and
`token_coverage_pct` for the table's token coverage.
For each profile, `launch_option_cohorts` groups these measurements and outcomes by
the sorted `launch_options` recorded for each ask's latest delivery attempt.
`[]` means a known empty set. `null` covers older asks, API peers and asks without
recorded launch evidence. The selected set is recorded before spawn, so an
attempt can have a set and still be refused. Replays reuse the saved attempt.

Outcomes start as `unknown`. `peerhub outcome <ask-id> accepted|rejected|retried`
appends a correction. The ask ID is `requested_record_id` in `ask --json` and the
first field of the receipt. The latest mark supplies the outcome. Pool cost divides
the sum of valid percentage-point deltas by the number of accepted asks in the profile,
including accepted asks without a delta. A result requires both a valid delta and an
accepted ask. A delta uses the longest interval of comparable readings inside a
confirmed call with no overlapping call on the same pool in the selected store.
PeerHub prefers a weekly pool when more than one pool qualifies. A reset, uncertain
overlap, or missing pool evidence leaves that interval's delta unknown.

A profile is stale when the effective model or effort differs from its latest measured
binding. `profile list` still shows the catalog when telemetry cannot be read. It displays
`unavailable` for stats and uses `null` for `stats.n` and `stats.stale` in JSON.
`profile check` reports the installed CLI version, the local verification revision for each profile with a receipt,
and the packaged revision and observed CLI version. A receipt is current for its effective binding, executable
identity and installed version. Packaged `version_drift` remains visible, and `unverified_version_drift` lists
affected profiles without current verification. Unverified drift, missing selectable models, unsupported efforts
and invalid fallbacks yield `FAIL` and exit 1. An omitted fallback also fails when an alternative seat exists.
Packaged drift covered by local verification is advisory, as are unavailable evidence and stale measurements.
Exit 0 covers `OK` and `PARTIAL`. `--offline` skips all provider CLI processes.

Failed and empty catalogs report `UNKNOWN`. JSON `catalog_failures` and the text `PARTIAL` line name the cause per peer (`CLI not found`, `no answer in 30s`, `exit N`, `no model rows`, or the error type). `agy models` rows are read from stdout, then stderr. Stats read `docs/benchmarks/suite-v1/results*.jsonl` from the
workspace when available. A result line uses `profile`, `finished_at` (RFC 3339),
and the effective `model` and `effort` (`null` for provider defaults).

When stderr is a terminal and text output is selected, `ask` prints a receipt with the
per-ask token counts and cache-read percentage. Alias notices use the same conditions.
Set `PEERHUB_NO_RECEIPT=1` to silence both.
Inlined query files over 64 KB are passed in full and produce one warning under the shared
[pre-dispatch warning rule](commands.md).

Set these keys in `models.toml` at the same workspace or global scope as profiles.
The workspace value wins per key. Both values are positive integers.

```toml
[stream_budget]
resumed_turns = 12
```

Before a resumed ask, PeerHub checks how many resumed calls the selected session has
already had. Reaching the threshold prints one warning with a fresh-stream command and a
handoff checklist. The ask proceeds with the selected session. The former `prompt_tokens`
key is ignored: a peer CLI's per-ask prompt total sums every model call of the turn, so it
does not measure the context size. Keeping a session keeps its prompt cache, and a fresh
stream rereads its context uncached.

`ask` and `diag health` report `resume_costly` and suggest `--fresh` when the estimated cost of
resuming a cc or cx session is at least twice that of a fresh one, at list prices. Without an
estimate (no stored model or rate, for example a session started without `--profile` or `--model`)
there is no warning. Set `PEERHUB_REVIEW_RESUME_INPUT_TOKENS` to warn instead when the last turn's
input exceeds that many tokens; an invalid value is ignored.
