# docs/adapters/ — Index

This directory documents the current peer CLI adapters supported by PeerHub and
their invocation and decoding contracts. Runtime truth is jointly defined by the
adapter source, packaged model defaults, the model profile manifest,
and reviewed observations; no document contains a second independent
configuration surface.

## 1. Active Peer Adapters

| Peer | Adapter Doc | Target Peer Binary |
|---|---|---|
| **ag** | [ag.md](ag.md) | `agy.exe` (Antigravity CLI) |
| **cc** | [cc.md](cc.md) | `claude.cmd` (Claude Code) |
| **cx** | [cx.md](cx.md) | `codex.cmd` (Codex CLI) |
| **ca** | [API peers](../api-credits.md) | `ant` (Claude API CLI) |
| **oa** | [API peers](../api-credits.md) | none: one HTTPS request to the OpenAI Responses API |
| **ga** | [API peers](../api-credits.md) | none: one HTTPS request to the Gemini API |

See [ask](../commands.md#ask) for session selectors and Stream reuse.

## One interface (R-adapter-boundary)

Each AI CLI's peculiarities are handled in its adapter; shared code uses one common adapter interface and names no
provider. `ProviderSpec` (`peerhub/extensions/adapters/common.py`) is that interface; shared code asks its facts or calls
its methods instead of comparing a provider id. Stage 1 facts, on every CLI spec and API target:

| Fact | cx | ag | cc | API peers |
|---|---|---|---|---|
| `workspace_access` (`none`, `read`, `write`) | write | write | write | none |
| `read_only_isolation` (`os_sandbox`, `provider_policy`, `none`) | os_sandbox | provider_policy | provider_policy | none |

`peerhub.extensions.ask.provider_traits(kind)` returns them for any built-in kind (the CLI hands it to `batch`, which may not
import adapters). `batch` counts a read-only
task as a writer unless `read_only_isolation` is `os_sandbox` or the task sets `"overlap": "read"`, because a policy-only
mode can miss a tool that writes ([batch](../batch.md)); `ask` observes workspace changes for any provider whose
`workspace_access` is not `none`. A new provider states its two facts and needs no change in `batch` or `ask`.

`tests/communication/package/test_provider_branch_ratchet.py` walks the source and fails on any new branch on a provider id
in shared code; its allowlist of existing branches can only shrink. A branch that is not about a provider is cleared with
`# provider-ok: <reason>`. Next steps (0.31.0): a usage contract, a quota-probe registry, launch and refusal hooks, and
per-provider stream decoders; each shrinks the allowlist in the same change.

## 2. CLI Reference & Contracts

- [peer-cli-reference.md](peer-cli-reference.md) — Comprehensive reference of supported flags, subcommands, and invocation patterns across all three peers.

Historical snapshots are in the [adapter checkpoints](../history/adapter-checkpoints/).
