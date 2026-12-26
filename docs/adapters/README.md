# Provider adapter interface

See the [CLI compatibility reference](peer-cli-reference.md) for invocation and
troubleshooting, [tool permissions](../permissions.md) for web and command grants, and [API peers](../api-credits.md) for API-specific behavior.

## One interface (R-adapter-boundary)

Each AI CLI's peculiarities are handled in its adapter; shared code uses one common adapter interface and names no
provider. `ProviderSpec` (`peerhub/extensions/adapters/common.py`) is that interface; shared code asks its facts or calls
its methods instead of comparing a provider id. The [peer feature matrix](feature-matrix.md) lists the facts and the
features each peer supports.

`peerhub.extensions.ask.provider_traits(kind)` returns `workspace_access` and `read_only_isolation` for any built-in kind (the CLI hands it to `batch`, which may not
import adapters). `batch` counts a read-only
task as a writer unless `read_only_isolation` is `os_sandbox` or the task sets `"overlap": "read"`, because a policy-only
mode can miss a tool that writes ([batch](../batch.md)); `ask` observes workspace changes for any provider whose
`workspace_access` is not `none`. A new provider states its facts and needs no change in `batch` or `ask` ([add a peer](feature-matrix.md#add-a-peer)).

`tests/communication/package/test_provider_branch_ratchet.py` walks the source and fails on any new branch on a provider id
in shared code; its allowlist of existing branches can only shrink. A branch that is not about a provider is cleared with
`# provider-ok: <reason>`. As of 0.32.0, the ratchet still tracks provider branches in shared code.
When a branch moves behind the adapter boundary, remove its allowlist entry in the same change.

The launch option verifier uses `ProviderSpec.probe_turn` for arguments, temporary settings, and stdin, including any
gate on releasing the prompt. It uses `probe_reply` for terminal evidence and `execpolicy_options` for any command
rules check. Adapters declare `probe_session_paths` when a persistence check needs to locate session files,
`probe_workspace_scratch` when a probe must run under the trusted workspace, and `read_only_probe_option` when a
permission check inherits the normal launch options and requires process containment. The verifier's `PROBES` table
registers the checks and their provider-specific evidence readers.
