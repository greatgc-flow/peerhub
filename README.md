# PeerHub

A durable communication layer for collaborating AI peers. The Core owns only Peer, Stream, Record and Offset. Runtime delivery, observations, diagnostics, work continuity and collaboration capabilities are extensions.

## Install

Supported on Windows with Python 3.14 or 3.15. Choose one:

```powershell
pipx install peerhub
uv tool install peerhub
pip install peerhub
```

A winget package is not provided.

### What each peer needs

PeerHub talks to each peer through that vendor's own tool or API key. It installs none of them and never downloads or runs an installer: a vendor's installer is a script from the network that differs per system and changes over time. Install only what the peers you use need, from the official page, and sign in as that page describes. `peerhub explain setup` prints the same list.

| Peer | Needs | Official page | Check |
|---|---|---|---|
| `cc` | the `claude` CLI, signed in | https://code.claude.com/docs/en/setup | `claude --version` |
| `cx` | the `codex` CLI, signed in | https://developers.openai.com/codex/cli | `codex --version` |
| `ag` | the `agy` CLI, signed in | https://antigravity.google/docs/cli/install | `agy --version` |
| `ca` | the `ant` CLI, signed in with `ant auth login` | https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart and, for Windows binaries, https://github.com/anthropics/anthropic-cli/releases | `ant --version` |
| `oa` | the environment variable `OPENAI_API_KEY` | a key is made at https://platform.openai.com/api-keys | the variable is set in the environment of the process that runs PeerHub |
| `ga` | the environment variable `GEMINI_API_KEY` | a key is made at https://aistudio.google.com/apikey | the variable is set in the environment of the process that runs PeerHub |

What each peer may do once it runs (tools, commands, files, network) is set in that CLI's own settings: `peerhub diag permissions` checks them, and [peer tool permissions](docs/permissions.md) gives the defaults PeerHub passes, a safe baseline and a live check. Before delegating, an AI reads `peerhub explain setup` and the [collaboration playbook](docs/collaboration.md).

Use the [account checks](docs/accounts.md#check-the-default-login) to check CLI sign-in and the [API key setup](docs/api-credits.md#setup-and-first-ask) for `oa` and `ga`. For a missing prerequisite, see [CLI startup errors](docs/adapters/peer-cli-reference.md#startup-errors) or [API outcomes](docs/api-credits.md#invocation-and-outcomes).

## Develop from this checkout

Supported on Windows with Python 3.14 or 3.15.

```powershell
python -m pip install -e ".[dev]"
peerhub --help
peerhub --version
```

See [STATUS](docs/STATUS.md) for the current source version and deferred work, and [CHANGELOG](CHANGELOG.md) for release history. The public command is `peerhub`; the temporary milestone-specific entrypoint has been retired. `python -m peerhub` and `python -m peerhub.cli` use the same public CLI.

## First ask

After installing and signing in to one peer's tool (table above), pick the store explicitly. Replace `<peer>` and `<profile>` with the peer and qualified profile you chose from `peerhub profile list`.

```powershell
peerhub --db .peerhub/core.db ask <peer> "Reply OK" --profile <profile> --stream smoke --request-id smoke-1
```

The reply prints on stdout with a receipt line; use a new `--request-id` for every ask and a new `--stream` for every new task.

- AI agents use `peerhub guide` and `peerhub diag --plan` as described in [session setup](docs/collaboration.md#before-the-first-ask). See [guide and explain](docs/commands.md#guide-and-explain) for lesson lookup.
- Shared stores: follow `peerhub explain caller-ownership` to export a unique `PEERHUB_OWNER` per lead session, a readable `PEERHUB_LEAD` and batch lane identifiers.
- People use `peerhub monitor --snapshot` to read once or `peerhub monitor` for a live TTY watch with probes.
- Something wrong: `peerhub explain report-issues` lists what to include before filing an issue.

## Core recipe

The Core stores Peers, Streams, immutable Records, and per-peer Offsets.
These commands create a `core-demo` Stream in `.peerhub/core.db` without calling a provider.

```powershell
peerhub --db .peerhub/core.db peer register --peer reader --name "Demo reader"
peerhub --db .peerhub/core.db stream create --stream core-demo --members reader
peerhub --db .peerhub/core.db record append --stream core-demo --author-peer reader --kind message --body '"Hello"' --idempotency-key core-demo-001 --created-at 2026-10-10T00:00:00Z
peerhub --db .peerhub/core.db record read --stream core-demo --after 0 --limit 10
peerhub --db .peerhub/core.db offset get --peer reader --stream core-demo
peerhub --db .peerhub/core.db offset advance --peer reader --stream core-demo --position 1 --revision 1
peerhub --db .peerhub/core.db offset get --peer reader --stream core-demo
```

On an existing Stream, advance to the position you actually read and pass the
revision returned by `offset get`; the revision is a compare-and-swap guard.
Keep the same body, timestamp, and idempotency key when retrying an append.

## Quick reference & guide

Run `peerhub guide` (or bare `peerhub`) for the offline quick reference in at most 1600 bytes. `peerhub explain lessons` lists topics, and `peerhub explain <code>` explains an ask outcome and its recovery steps.

```powershell
peerhub guide
peerhub explain ask_blocked_uncertain
```

CLI output defaults to compact human text, including when redirected. Use `--json` for scripts. Errors carry an outcome code and `next:` hint. Run `peerhub explain exit-codes` for the process exit codes and error output by command.

## Everyday commands

[Account-bound peers](docs/accounts.md) isolate cc/cx vendor roots behind immutable peer identities; `peerhub account list` inspects bindings.

[Batch runs](docs/batch.md): `peerhub batch run tasks.json --batch-id review-001 --max-parallel n --dry-run` validates a flat batch before execution. See [parallel wave sizing](docs/batch.md#size-a-parallel-wave) to choose `n`.

```powershell
# Persist the prompt, execute one provider, and persist its response.
peerhub ask <peer> "Summarize this repository" --stream review --request-id review-001

# Explicit collection may contact provider CLIs.
peerhub observation refresh --peers <peer>
peerhub observation refresh --peers <peer> --system-dir D:\tools\portable  # explicit provider installation directory

# Read stored quota and load for the current session.
peerhub diag --plan

# Read one dashboard snapshot without provider refresh or writes.
peerhub monitor --snapshot

# Review with a second provider using a declared profile.
peerhub ask <peer> "Explain the Core Peer, Stream, Record and Offset flow" --stream learning --request-id learning-001 --profile <profile> --json

# Inspect stored profile measurements and installed model catalogs.
peerhub profile stats
peerhub profile stats --json
peerhub profile check

# Replace ASK_ID with requested_record_id from ask JSON or the ID in the terminal receipt.
peerhub outcome ASK_ID accepted
```

`peerhub peer show` aliases `peer get`. For `ask`, `--prompt-file` aliases `--query-file`. For `profile list`, `show`, `stats`, and `check`, `-w` aliases `--workspace`.

The two `ask` examples require the corresponding vendor CLI to be installed and
authenticated, and spend provider quota. See the [adapter guide](docs/adapters/README.md).
Add `--dry-run` to an ask to preview its resolved settings, stream, session and replay status without provider calls or store writes.

`peerhub profile list` includes ask counts and stale flags. `peerhub explain ask-metrics`
covers usage coverage, outcome corrections, the terminal receipt, and stream budget warnings.
See [profile measurements and stream budgets](docs/config-hierarchy.md#profile-measurements-and-stream-budgets).

Builtin provider names are `cx/codex`, `cc/claude` and `ag/agy`, and the API peers `ca`, `oa` and `ga` (see [API peers](#api-peers-ca-oa-and-ga)). Custom Peer identities can be registered with `peer register --peer worker --adapter cx`.

See the [ask command reference](docs/commands.md#ask) for flags, session selection
and the result format.

Asks default to read-only. Antigravity uses agy's plan mode, a provider policy. See [peer tool permissions](docs/permissions.md#what-peerhub-passes) for each peer's mode and the effect of changing modes on resume.

Use the [diagnostics reference](docs/commands.md#diagnostics-and-observation)
for stored quota, machine load and explicit collection.
Observation refresh defaults to `cx`, `cc`, and `ag`.
Use the [monitor guide](docs/monitor.md) for layout, liveness, context and watch options.

## API peers: ca, oa and ga

Use `ca`, `oa` or `ga` for a text-only ask paid from API credits. See [API setup and first ask](docs/api-credits.md#setup-and-first-ask), [reading the balance](docs/api-credits.md#reading-the-balance) and [invocation and outcomes](docs/api-credits.md#invocation-and-outcomes).

## Store selection and existing data

Use global `--db PATH` before the subcommand to pick or initialize a store explicitly. See [store selection and existing data](docs/config-hierarchy.md#store) for discovery, existing stores and restore behavior.

## Common tasks

### Continue across two turns

To continue an active multi-turn conversation with the same vendor session:

```powershell
# Turn 1: Initial prompt on a dedicated stream
peerhub ask <peer> "Explain the store schema" --stream convo-01 --request-id turn-001

# Turn 2: Continue using the native session
peerhub ask <peer> "Now show an append example" --stream convo-01 --request-id turn-002
```

Use `peerhub session list` and `peerhub session show` to inspect retained sessions.
See the [retained session contract](docs/implementation/RETAINED_SESSIONS.md)
for retention, replay and context fields.

To create another generation on the same Stream, then return to the first
session, copy its full handle from the first result:

```powershell
peerhub ask <peer> "Start another conversation with Stream context" --stream convo-01 --request-id turn-003 --fresh
peerhub ask <peer> "Continue the first conversation" --stream convo-01 --request-id turn-004 --session <handle-from-turn-001>
```

Use a dedicated stream when the next task needs independent history.

### Recover from a blocked stream

If a turn becomes uncertain, inspect it with `peerhub diag health --stream STREAM`
and follow the [interrupted ask procedure](docs/monitor.md#recover-an-interrupted-ask).

### Offline read-only checks

See the [offline diagnostic commands](docs/commands.md#diagnostics-and-observation)
for quota, stream health and active asks.

### Upgrade

See [Store migrations](docs/migrations.md) for schema details.

0. **Plan and back up**. `peerhub update --plan` lists blocking asks and processes and prints the backup, restore and upgrade commands. `peerhub explain store-and-upgrade` covers the hazards. Wait until `peerhub update --plan` exits 0 (it exits 1 while asks are running), then back up by running the printed backup command. It writes `.peerhub/core.db.pre-update-<UTC time>.bak` for the default store. Copy the exact path the plan prints. The command must exit 0 and the file must show a new modified time before step 2.
1. **Stop `peerhub monitor`**: Stop any active monitor process before upgrading. A running monitor locks `peerhub.exe` on Windows and keeps old code running. Wait for active asks to finish as well. See [Windows upgrade troubleshooting](docs/windows.md#upgrades-and-executable-locks) for locked files and interrupted installs.
2. **Run upgrade**. Use the installer you originally used. The plan lists `uv tool upgrade peerhub` and `python -m pip install -U peerhub` as alternatives to the pipx example below.
   ```powershell
   pipx upgrade peerhub
   ```
   > [!NOTE]
   > If pip says no matching version right after a release, retry after a few minutes or install the file URL directly (PyPI index lag).
3. **Check, or restore**. `peerhub diag health` must report OK for the store you upgraded. If the new version cannot open the store, reinstall the old version and stop every client. Run the printed restore command; it names the interpreter that runs PeerHub, so it also works for pipx and uv installs. The command validates the backup, fences old clients by rotating `workspace.generation`, and runs `peerhub diag health` after the restore succeeds.
4. **Restart monitor** after the health check reports OK. Restart any other clients you stopped.
   ```powershell
   peerhub monitor
   ```

### Uninstall

```powershell
pipx uninstall peerhub
# or
uv tool uninstall peerhub
# or
pip uninstall peerhub
```

> **Note**: Uninstalling the package removes executable entrypoints but retains the local database and artifacts in `.peerhub/`. To delete store data, remove the `.peerhub/` directory manually.

## Package structure

```text
peerhub/
  core/          Peer, Stream, Record, Offset; SQLite storage
  extensions/    Bridge, Observation, Diag, Artifact, Work, Search, Routing, …
  cli/           public parser and command handlers
  config_data/   packaged provider model defaults
tests/
  communication/ Core, delivery, observations, migration and package gates
  continuity/    extension host, artifacts, work, skills, backup and eval
  collaboration/ federation, memory, search, routing, orchestration and approval
tools/           maintainer scripts
  a2a_sdk_echo_server.py  a2a_sdk_interop.py      ci_platform.py
  command_inventory.py    lint_changelog.py       live_gate.py
  model_ping.py           quota_report.py         release_evidence.py
  release_notes.py        traceability.py
```

`peerhub/cli/app.py` registers and dispatches commands. Each command family owns its parser and handler in `peerhub/cli/`, with shared store selection in `store_select.py`.

Milestones describe development progress, not runtime ownership. Frozen specifications, historical evidence and existing durable wire/storage identifiers retain their original names. See [the cleanup decisions and AG review](docs/history/implementation/STRUCTURE_CLEANUP.md).

## Where model facts come from and how to refresh them

Profiles (model, effort, pools, and a short evidence-backed card: use for / avoid for / traits; `peerhub profile show ID`) and observed CLI versions live in `peerhub/config_data/model-defaults.toml` (the single source); `docs/model-profiles/model-profiles.json` is the refresh recipe (sources, tier rules, update targets).
Run the `refresh-model-profiles` skill (or query installed CLIs per manifest instructions) to verify models, update `observed_at`/`observed_versions`, and bump the defaults revision.
Observations are evidence, not policy: profile model and effort definitions require explicit review and approval.

## Doc map

See the [documentation map](docs/index.md) for all documentation.
See the [usage and feedback loop](docs/feedback-loop.md) for policy, dispatch decisions and how to report what you learn.

## Limitations

See [Windows launcher and encoding issues](docs/windows.md#windows-launchers-and-encoding), [the Codex Windows sandbox workflow](docs/adapters/cx.md#windows-sandbox-workflow) and [peer CLI limitations](docs/adapters/peer-cli-reference.md#external-limitations).

## Validation

```powershell
python -m pytest -q
pyright
python tools/command_inventory.py --check
python tools/traceability.py --upto 9
```

See the [local live gate guidance](CONTRIBUTING.md#local-live-gate) for opt-in provider checks, call budgets and skip behavior.

The 2026-10-04 archived snapshot has [VERIFIED-LOCAL records](docs/history/m1_impl/matrix_evidence/windows-py3.11-3.13.json). The recorded CI head has [VERIFIED-CI records](docs/history/m1_impl/matrix_evidence/ci-run-37189754726.json). Each record applies only to the snapshot or head it identifies.
