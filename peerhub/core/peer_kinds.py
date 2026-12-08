"""Provider-kind vocabulary: the built-in peer ids, their aliases and the quota-capable defaults.

A neutral, dependency-free core module: the CLI (composition root) and every extension read it, and it must stay importable
when the first-party extensions are disabled (core-only mode).
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from typing import Literal, Protocol

WorkspaceAccess = Literal["none", "read", "write"]  # the most a provider can do to the workspace it runs in
ReadOnlyIsolation = Literal["os_sandbox", "provider_policy", "none"]  # what keeps a read-only ask from writing
SilenceMode = Literal["pipe_activity", "socket_operation"]


class ProviderTraits(Protocol):
    """The facts about a provider's workspace that shared code may ask (a CLI `ProviderSpec` and an API target state them).

    `workspace_access`: `none` = no workspace (API peers), `read` = can only read, `write` = a CLI that can edit.
    `read_only_isolation`: `os_sandbox` = the OS enforces read-only; `provider_policy` = the CLI's own mode or permission rules
    do (not a sandbox: a tool the policy misses could still write); `none` = nothing enforces it."""
    workspace_access: WorkspaceAccess
    read_only_isolation: ReadOnlyIsolation
    @property
    def silence_mode(self) -> SilenceMode: ...


CLI_PEER_ALIASES = {"cx": "codex", "cc": "claude", "ag": "agy"}
API_PEER_KINDS = ("ca", "oa", "ga")  # Claude API through ant, OpenAI and Gemini
BUILTIN_PEER_KINDS = (*CLI_PEER_ALIASES, *API_PEER_KINDS)
QUOTA_CAPABLE_PEERS = tuple(CLI_PEER_ALIASES)  # CLI peers have quota probes, in default collection order
DISPATCH_PEER_ORDER = ("cx", "ag", "cc")  # PACE routing order: diag --pick ties and the plan RUN line

# Default root, runtime environment variable, probe-only override.
_QUOTA_CONFIG_ROOTS: dict[str, tuple[str, str | None, str | None]] = {
    "cx": ("~/.codex", "CODEX_HOME", None),
    "cc": ("~/.claude", "CLAUDE_CONFIG_DIR", "PEERHUB_CLAUDE_CONFIG_DIR"),
    "ag": ("~/.gemini/antigravity-cli", None, None),
}

ALIASES = {
    **{name: kind for kind, alias in CLI_PEER_ALIASES.items() for name in (alias, kind)},
    **{kind: kind for kind in API_PEER_KINDS},
}
BUILTIN_PEER_LABELS = tuple(f"{kind}/{alias}" for kind, alias in CLI_PEER_ALIASES.items()) + API_PEER_KINDS
BUILTIN_PEER_CHOICES = f"{', '.join(BUILTIN_PEER_KINDS[:-1])} or {BUILTIN_PEER_KINDS[-1]}"


def config_root_key(root: str) -> str:
    return hashlib.sha256(os.path.normcase(os.path.realpath(os.path.expanduser(root))).encode("utf-8", "surrogatepass")).hexdigest()


def quota_config_root(kind: str | None, env: Mapping[str, str], *, probe: bool = False) -> str | None:
    """Resolve the config location for a quota-capable provider without reading its files."""
    facts = _QUOTA_CONFIG_ROOTS.get(kind) if kind is not None else None
    if facts is None:
        return None
    default, runtime_var, probe_var = facts
    if probe and probe_var and (override := env.get(probe_var)):
        return override
    return (env.get(runtime_var) if runtime_var else None) or default


def peer_kind(adapter_ref: str | None, peer_id: str) -> str | None:
    """The provider kind of a peer: its registered adapter decides; only an unregistered peer goes by its name."""
    return ALIASES.get(adapter_ref or peer_id)

# The kind of work an ask does, recorded as prompt metadata `task_class` so that profile stats compare like with like.
TASK_CLASSES = ("vote", "review", "lookup", "plan", "implement", "other")
