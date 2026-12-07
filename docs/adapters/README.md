# Provider adapter interface

See the [CLI compatibility reference](peer-cli-reference.md) for invocation and
troubleshooting, [tool permissions](../permissions.md) for web and command grants, and [API peers](../api-credits.md) for API-specific behavior.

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
`# provider-ok: <reason>`. As of 0.32.0, the ratchet still tracks provider branches in shared code.
When a branch moves behind the adapter boundary, remove its allowlist entry in the same change.
