"""Provider-kind vocabulary: the built-in peer ids, their aliases and the quota-capable defaults.

A neutral, dependency-free core module: the CLI (composition root) and every extension read it, and it must stay importable
when the first-party extensions are disabled (core-only mode).
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, Protocol, cast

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
    exclusive_root_platforms: tuple[str, ...]  # #1301: where `--exclusive-writable-root` is enforced
    @property
    def silence_mode(self) -> SilenceMode: ...


CLI_PEER_ALIASES = {"cx": "codex", "cc": "claude", "ag": "agy"}
MODEL_EFFORT_ORDER = ("none", "low", "medium", "high", "xhigh", "max")
MODEL_SLUG_EFFORTS = frozenset(MODEL_EFFORT_ORDER)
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

_QUOTA_AUTH_FIELDS = {
    "cx": ("auth.json", "tokens", "account_id"),
    "cc": (".claude.json", "oauthAccount", "accountUuid"),
}
QUOTA_ACCOUNT_SCOPE_PREFIX = "account-v1:"
_MAX_QUOTA_AUTH_BYTES = 16 * 1024 * 1024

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


def _absolute_quota_path(root: Path, env: Mapping[str, str] | None, *, os_name: str,
                         workspace: Path | None = None) -> Path | None:
    if env is None:
        return root.expanduser().absolute()
    if root.parts[:1] == ("~",):
        if os_name == "nt":
            windows_env = {name.upper(): value for name, value in env.items()}
            home = windows_env.get("USERPROFILE")
            if home is None:
                drive, path = windows_env.get("HOMEDRIVE"), windows_env.get("HOMEPATH")
                home = drive + path if drive and path else windows_env.get("HOME")
        else:
            home = env.get("HOME")
        if home is None or not Path(home).is_absolute():
            return None
        root = Path(home).joinpath(*root.parts[1:])
    if not root.is_absolute() and workspace is not None:
        root = workspace / root
    return root if root.is_absolute() else None


def quota_config_path(kind: str, env: Mapping[str, str], *, workspace: Path,
                      probe: bool = False, os_name: str = os.name) -> Path | None:
    """Resolve the selected quota config in the original launch workspace."""
    selected = quota_config_root(kind, env, probe=probe)
    root = None if selected is None else _absolute_quota_path(Path(selected), env, os_name=os_name, workspace=workspace)
    return root.resolve() if root is not None else None


def _quota_auth_identity(kind: str, root: Path, *, default_home: Path | None, env: Mapping[str, str]) -> str | None:
    fields = _QUOTA_AUTH_FIELDS.get(kind)
    if fields is None:
        return None
    if kind == "cc" and any(env.get(name) for name in (
        "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
        "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
    )):
        return None
    filename, section, key = fields
    try:
        path = root / filename
        if default_home is not None:
            home_file = default_home / filename  # Claude looks beside ~/.claude, even if the directory is a junction.
            if home_file.exists():
                path = home_file
        with path.open("rb") as handle:
            data = handle.read(_MAX_QUOTA_AUTH_BYTES + 1)
        if len(data) > _MAX_QUOTA_AUTH_BYTES:
            return None
        document: object = json.loads(data)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(document, dict):
        return None
    top = cast(dict[str, object], document)
    if kind == "cx" and top.get("auth_mode") not in (None, "chatgpt"):
        return None
    account = top.get(section)
    identity = cast(dict[str, object], account).get(key) if isinstance(account, dict) else None
    if (isinstance(identity, str) and 0 < len(identity) <= 256 and identity.isascii()
            and identity.isprintable() and identity.strip() == identity):
        return identity
    return None


def quota_account_scope(peer: str, *, config_root: str | Path | None = None,
                        env: Mapping[str, str] | None = None, probe: bool = False,
                        os_name: str = os.name, workspace: Path | None = None) -> str | None:
    """Resolve a quota scope from local auth state, with the existing root digest as fallback."""
    try:
        kind = ALIASES.get(peer)
        active_env = os.environ if env is None else env
        selected = quota_config_root(kind, active_env, probe=probe)
        if kind is None or selected is None:
            return None
        path = _absolute_quota_path(Path(config_root or selected), env if workspace is None else active_env,
                                    os_name=os_name, workspace=workspace)
        if path is None:
            return None
        root = path.resolve()
        try:
            default, runtime_var, probe_var = _QUOTA_CONFIG_ROOTS[kind]
            default_home = None
            if (kind == "cc" and not (runtime_var and active_env.get(runtime_var))
                    and not (probe and probe_var and active_env.get(probe_var))):
                implicit = _absolute_quota_path(Path(default), env, os_name=os_name)
                if implicit is not None and (config_root is None or root == implicit.resolve()):
                    default_home = implicit.parent
            identity = _quota_auth_identity(kind, root, default_home=default_home, env=active_env)
        except (OSError, RuntimeError, ValueError):
            identity = None
        value = os.path.normcase(str(root)) if identity is None else identity
        digest = hashlib.sha256(json.dumps([kind, value], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        return digest if identity is None else QUOTA_ACCOUNT_SCOPE_PREFIX + digest
    except (OSError, RuntimeError, ValueError, TypeError):
        return None


def peer_kind(adapter_ref: str | None, peer_id: str) -> str | None:
    """The provider kind of a peer: its registered adapter decides; only an unregistered peer goes by its name."""
    return ALIASES.get(adapter_ref or peer_id)

# The kind of work an ask does, recorded as prompt metadata `task_class` so that profile stats compare like with like.
TASK_CLASSES = ("vote", "review", "lookup", "plan", "implement", "other")
