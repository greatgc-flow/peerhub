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

A key is never given to PeerHub on a command line or in a file. A tool must be on the PATH of the process that runs PeerHub. `--version` shows that a tool is installed, not that it is signed in: for `cc`, `cx` and `ag` the ACCOUNTS rows of `peerhub monitor --expand` show the login state.

When something is missing, the ask ends before anything starts (`failed_not_started`) and the message names the next step: `claude executable not found: install it and sign in (peerhub explain setup)` (the same for `codex` and `ant`; for `agy` it follows `cannot determine agy stdin support:`), `set OPENAI_API_KEY (peerhub explain setup)` or `set GEMINI_API_KEY (peerhub explain setup)`.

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

`--writable` is off by default. It maps to cc `--permission-mode acceptEdits`, cx `-s workspace-write` (default `-s read-only`), and ag `--mode accept-edits`. Because the `agy` CLI does not enforce a read-only sandbox when `--mode accept-edits` is omitted, native `ag` execution fails closed pre-spawn unless `--writable` is explicitly passed (`#140`). cx resume passes `-c sandbox_mode="workspace-write"` (default `read-only`) because resume does not accept `-s`; writable mode is therefore part of the session binding, and changing it starts a fresh generation.

Use the [diagnostics reference](docs/commands.md#diagnostics-and-observation)
for stored quota, machine load and explicit collection.
Observation refresh defaults to `cx`, `cc`, and `ag`.
Use the [monitor guide](docs/monitor.md) for layout, liveness, context and watch options.

## API peers: ca, oa and ga

`ca` (the Claude API), `oa` (the OpenAI Responses API) and `ga` (the Gemini API) answer one text question per ask. They spend API credits and have no subscription pool in `diag readiness`, `observation refresh` or the accounts view.

Can PeerHub read the credit balance? No. None of the three APIs gives the balance to the login or key that PeerHub uses. The Claude cost and usage reports need an admin key and report spend, not the balance. The OpenAI cost report needs a key with a usage scope, and the credit grants are readable in the browser only. For a Gemini API key no balance endpoint is known. Read the balance in the console of each provider: the Claude Console, the OpenAI Platform and Google AI Studio. What the account-side answers mean and where to read the balance by hand: [API credits](docs/api-credits.md).

Setup:

- `ca` runs the `ant` CLI. Put it on PATH and sign in once with `ant auth login`. PeerHub only runs `ant`; it never reads, stores or prints a credential, and it removes every `ANTHROPIC_*` variable from the environment of `ant`, so the call always uses the `ant` login and the official endpoint.
- `oa` reads the key from the environment variable `OPENAI_API_KEY` at the moment of the call. Set it in the environment of the process that runs PeerHub, for example from your secret store. There is no option for the key: never put it on a command line or in a file for PeerHub. The key is sent only in the `Authorization` header and is removed from any error text.
- `ga` reads the key from the environment variable `GEMINI_API_KEY` at the moment of the call, in the same way: there is no option for the key, so never put it on a command line or in a file for PeerHub. The key is sent only in the `x-goog-api-key` header, never in the URL, and is removed from any error text. `GOOGLE_API_KEY` is not read.
- An API key in the environment is visible to every peer process that PeerHub starts, except that an account-bound cc or cx peer gets no `OPENAI_*` variable ([accounts](docs/accounts.md)). With the Codex and agy CLIs logged in with an account, an invalid key in the environment did not change the answer (historical measurement with codex-cli 0.169.0 and agy 1.5.9; this does not tell "ignored" from "tried, then fell back"). Set the keys only where the API peers are used.

```powershell
peerhub ask <peer> --query-file review.md --stream review-001 --profile <profile>
```

`peerhub profile list` shows current API profiles and `peerhub explain <profile>` shows an individual card. With `--model`, the ID must match `^claude-[a-z0-9.-]{1,64}$` for `ca`, `^gpt-[a-z0-9.-]{1,64}$` for `oa` and `^gemini-[a-z0-9.-]{1,64}$` for `ga`. A custom peer uses `--adapter ca`, `--adapter oa` or `--adapter ga`.

What they can and cannot do:

- One ask is one API call, and PeerHub never retries it. There are no tools, no files, no workspace access and no session: inline the text. `-w` is still accepted, but nothing in it is read.
- One ask per stream. An ask on a stream that already has any record (another ask, delivered, failed, uncertain or still running, or a record put there some other way) is refused: `ca is stateless; use a new stream`. Only the same ask may come again: the same request-id and the same author (`--author-peer`) replay the stored result; another author with that request-id is refused the same way. Without `--stream`, every ask gets its own stream, `peer:<peer>:<request-id>` (PeerHub generates the request id when none is given), and the text output prints it before the `session:` line, for example `stream: peer:ca:<request-id>`; `--json` has it in `stream_id`. Other peers keep the default `peer:<peer>:chat`.
- Refused before anything is stored or sent, with `request_rejected` and exit status 2: no `--profile` and no `--model`, a model that does not match, `--effort`, and `--writable`. See `peerhub explain request_rejected`.
- The `@` rule: `ant` replaces a string that starts with `@` by the content of the file it names. The text that PeerHub sends to `ant` always starts with the fixed line `PeerHub ask (text only, no tools, no files).`, so a prompt that starts with `@<path>` is sent as that literal text, and no file is read.
- Limits: replies up to 16,000 output tokens for `ca` and `oa` and up to 32,000 for `ga`; prompts up to 1,000,000 bytes. The limit of `ga` is higher because a Gemini model counts its thinking against the output limit: in a real call with a limit of 20 tokens the thinking used them all, and the reply came back cut and without text.
- `oa` always calls `https://api.openai.com/v1/responses`, and `ga` always calls `https://generativelanguage.googleapis.com/v1beta/models/<model>:generateContent`. `OPENAI_BASE_URL` and the proxy variables are ignored, redirects are not followed and TLS is always verified. A network that needs a proxy is not supported. For `oa` and `ga`, `--timeout-seconds` is a total over the whole call (connecting, the headers and the body): when it passes, the ask ends `uncertain`. `--silence-timeout-seconds`, when given, limits one network operation.

Outcomes:

- `delivered`: a complete reply, with `input_tokens` and `output_tokens` in `usage`. An empty reply is `delivered` with `empty_response: true`. For `ga`, `output_tokens` is the reply plus the thinking, the thinking is never part of the reply text, and `usage` is left out (never shown as zero) when the answer carries no usable token counts.
- `truncated`: the reply was cut at the output limit (16,000 tokens for `ca` and `oa`, 32,000 for `ga`). `incomplete`: the reply ended for another reason, for example a refusal or, for `ga`, a blocked prompt (the error names it). Both exit with status 1, keep the text in `partial_response` and store no response; see `peerhub explain truncated` and `peerhub explain incomplete`. If the ask was interrupted after that result was stored but before it was acknowledged, repeating the same request returns the saved status with `partial_response`, without a new call.
- `not_executed` with the reason `quota_exhausted` and no reset time: the API credits are used up. For `ga` this is an HTTP 402 or 429 answer with the status `RESOURCE_EXHAUSTED`. With 429 Google uses that one status for a rate limit, for a quota that is spent and for a model that the key has no quota for, so PeerHub cannot tell them apart; with 402 the prepay balance of the key's project is depleted. Read the message, then wait and ask again on a new stream, or check the plan and billing of the key (the prepay balance is managed in Google AI Studio).
- `failed_not_started`: `ant` is not on PATH (`ant executable not found: install it and sign in (peerhub explain setup)`), `ant` is not signed in, `OPENAI_API_KEY` or `GEMINI_API_KEY` is not set or not usable in a header, or the API answered with an error object that proves that nothing ran. For `ca` and `oa` that is HTTP 400, 401, 403, 404, 413 or 429. For `ga` the HTTP status and the status name in the error must agree: 400 with `INVALID_ARGUMENT` or `FAILED_PRECONDITION`, 401 with `UNAUTHENTICATED`, 403 with `PERMISSION_DENIED`, 404 with `NOT_FOUND` (for example an unknown model), 413 with any name, or one of 400, 401, 403, 404, 413 and 429 without a name. Without a valid login the Claude API answers HTTP 401 `authentication_error`, and the message says `ant is not signed in or its login expired (run: ant auth login): HTTP 401: authentication_error: ...`. Nothing ran; once the cause is fixed (for example after `ant auth login`), the same command with the same request-id may be repeated.
- `uncertain`: anything else (a 5xx answer, a timeout, a broken answer, an `ant` error without an HTTP status and an error object, and for `ga` an HTTP status and a status name that do not agree). A reply of the wrong shape is `uncertain` too, never a reply: for `ca`, `content` must be a list of objects and a text block's `text` a string; for `oa`, `output` must be a list of objects with a `type`, a message's `content` a list of objects and an `output_text` block's `text` a string; and an `oa` answer that is `completed` but carries an `error` object is `uncertain`. For `ga`, the first candidate must be an object with a `finishReason` string, its `content` (when present) an object, `parts` (when present) a list of objects and a part's `text` (when present) a string; an answer without candidates and without a block reason, and an HTTP 200 answer with an `error`, are `uncertain` too. The call may have run; continue on a new stream.

What was measured: `ca.standard` answered a real call on 2026-11-15, and a real prompt whose first line was `@<path>` came back as the literal path, without the file's content. `oa` was checked against a local test server and without a key; a real reply through `oa` has not been recorded yet.

For `ga`, measured on 2026-11-16 with one key, through PeerHub on a temporary store and directly against the API:

- `ga.standard` (gemini-3.5-flash-lite) answered through PeerHub (9 input tokens, 1 output token).
- `ga.effort` (gemini-3.6-flash) answered 4 of 4 calls (1.6 s, 1.6 s, 3.5 s and 17.5 s). A fifth call, through PeerHub at 01:46Z, was delivered (9 input, 112 output tokens). In the same minutes gemini-3.5-flash answered 4 of 4 (1.1 s, 1.1 s, 4.1 s and 9.8 s).
- gemini-3.8-flash answered 1 of 10 tries between 00:29Z and 01:41Z: once in 12.7 s; HTTP 503 `UNAVAILABLE` ("This model is currently experiencing high demand") twice; no answer within 40 to 90 s seven times, three of them through PeerHub, which ended `uncertain`. gemini-3.7-flash answered 503 once. That is why `ga.effort` is gemini-3.6-flash. It says which model answered for that key, not which model is better: no benchmark was run through the API, and every pro-class model answers 429 for that key, so the result may be particular to that key's tier. gemini-3.8-flash is used with `--model gemini-3.8-flash`.
- gemini-4-argon, gemini-4-carbon, gemini-pro-latest and gemini-3.1-pro-preview answered HTTP 429 `RESOURCE_EXHAUSTED` ("You exceeded your current quota, please check your plan and billing details") for that key. PeerHub ends such an ask `not_executed` with `quota_exhausted` and keeps the message. This status does not tell a rate limit from a key without quota for the model.
- On 2026-11-16 04:24Z, after the billing setup of the key's project changed, every model answered HTTP 402 `RESOURCE_EXHAUSTED` ("Your prepayment credits are depleted"). PeerHub ends such an ask `not_executed` with `quota_exhausted` and keeps the message (0.24.19 ended it `uncertain`). The prepay balance is managed in Google AI Studio.
- gemini-2.5-flash and gemini-2.5-pro answered HTTP 404 `NOT_FOUND` ("no longer available to new users").
- Without `GEMINI_API_KEY` the ask ended `failed_not_started`. A model name with `/` was refused before anything was sent. The key's bytes were not in the store.

## Store selection and existing data

The store is `.peerhub/core.db`. Discovery picks the nearest one (current directory, then parents); `--db PATH` takes precedence over `PEERHUB_DB`, then discovery (nearest wins). If discovery misses inside a Git worktree, PeerHub asks Git for the common directory and searches the main checkout and its parents. This fallback requires Git >=2.36. A local store still wins. `peerhub diag health` reports `store_selection` (the path and how it was chosen: `explicit`, `env`, `discovered`, `default`). Developer scratch (live-gate JUnit etc.) goes under `.peerhub/work/`; the top of `.peerhub/` holds the database and its `restore.epoch` metadata.

Use global `--db PATH` before the command, or `PEERHUB_DB`, to select a store explicitly. An explicit missing path is never redirected to another store. `ask --workspace DIR` searches only that directory, then Git's main checkout root on a miss (never its parents), unless a database was explicitly selected. A main root already searched is skipped. Without an explicit selection, a discovery miss exits 5 with `[store_missing]` and a `next:` hint before creating files or contacting providers. To bootstrap a new store, including with `peer register` in a fresh directory, pass `--db .peerhub/core.db` or set `PEERHUB_DB`. Read-only commands do not create a missing store even when explicitly selected.

Stop clients before restoring a store and reopen them afterward. Snapshot and
bundle restores fence old CoreStore instances from reads and writes using
`workspace.generation`; changes to the bundle rollback marker `restore.epoch`
also fence old instances. A stale instance raises `StoreReplacedError`.

Monitor and diagnostics refuse a missing selected database with exit 5 before
any probes. Create it explicitly with `peerhub --db <path> peer register --peer
<id> --name <name>`. Observation refresh also refuses a missing automatically
selected store, including in a non-repository directory; an explicit `--db` or
`PEERHUB_DB` retains its existing collection bootstrap behaviour.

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
1. **Stop `peerhub monitor`**: Stop any active monitor process before upgrading. A running monitor locks `peerhub.exe` on Windows and keeps old code running. Also wait for running `peerhub ask` calls to finish: they keep dependency files such as `pydantic_core` loaded, so an in-place upgrade can fail and leave a half-deleted install. If peerhub crashes with `ModuleNotFoundError` after an upgrade, reinstall it and check the result records before re-sending an ask.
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

- On Windows, cx `--writable` cannot write into directories with owner-only ACLs (e.g. pytest tmp dirs, `tempfile.mkdtemp`); use a normally created directory.
- Paths containing spaces or special characters can expose quoting problems in
  external Windows launchers. The recorded path hazards are in the removed review
  `git show 465bfe98de7d6931864da4991e45cc1993e342e6:docs/history/reviews/mece-audit-2026-09-20-cross-repo.md`
  (see the [archival ledger](docs/history/ledger-2026-10-17.md)).
- Node.js based CLIs depend on their runtime and launcher installation; portable
  layouts may resolve differently. See the [CLI observations](docs/history/compatibility/peer-cli-observations.md)
  and [adapter reference](docs/adapters/peer-cli-reference.md).
- Windows console or pipe encoding can affect non-ASCII output. See the
  [recorded encoding failure](docs/history/m1_impl/wave7_report.md) and
  [adapter reference](docs/adapters/peer-cli-reference.md#external-limitations).

These are environment warnings; historical observations do not establish a
current failure on every installation.

## Validation

```powershell
python -m pytest -q
pyright
python tools/command_inventory.py --check
python tools/traceability.py --upto 9
```

See the [local live gate guidance](CONTRIBUTING.md#local-live-gate) for opt-in provider checks, call budgets and skip behavior.

The 2026-10-04 archived snapshot has [VERIFIED-LOCAL records](docs/history/m1_impl/matrix_evidence/windows-py3.11-3.13.json). The recorded CI head has [VERIFIED-CI records](docs/history/m1_impl/matrix_evidence/ci-run-37189754726.json). Each record applies only to the snapshot or head it identifies.
