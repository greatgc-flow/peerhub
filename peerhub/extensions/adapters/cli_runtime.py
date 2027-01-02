"""Real runtime adapters behind the Session Bridge RuntimeTarget (T1). Extension side only: Core never imports this package.

Semantics (TD-11): PrespawnError ONLY when the OS never created the process (or an argument/prompt was rejected before spawn);
once a process exists, any failure is reported as RuntimeTargetError / a timeout event (uncertain), never as pre-spawn.
Sessions: native resume is explicit and supported for cc/cx/ag with a caller-supplied vendor id.
Fresh deliveries expose candidate ids for the Bridge to persist. terminate kills the active local process tree;
interrupt/steer are unsupported.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from contextlib import AbstractContextManager, ExitStack, closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable, Generator, Iterable, Mapping, Sequence, cast

from peerhub._model_config import ASK_CHECKPOINT_SECONDS, BATCH_CHAIN_ENV, BATCH_TIMEOUT_ENV, positive_seconds
from peerhub.core.git_program import GitUnavailable, git_program
from peerhub.core.peer_kinds import SilenceMode, config_root_key, quota_config_root
from peerhub.core.temp_names import PYCACHE, PYTEST, SCHEMA, TMP
from peerhub.extensions.adapters import ag, ag_bypass, ag_transport, cc, common, exclusive_root, read_dirs as input_dirs, registry  # provider-ok: ag stream/transport and cc denial helpers not yet behind a ProviderSpec (stage 2)
from peerhub.extensions.adapters.ask_scratch import AskScratch, allocate_ask_scratch, temp_parent_without_probe
from peerhub.extensions.adapters.event_parser import IncrementalEventParser, parse_provider_events
from peerhub.extensions.adapters.live_output import LiveOutput
from peerhub.extensions.adapters.process import (DEFAULT_MAX_BYTES, DEFAULT_TIMEOUT_S, BoundedProcess, FirstLineGate,
                                                 LaunchDeadlineExpired, ProcessResult, SpawnFailure, WorkerStartFailure, check_argv)
from peerhub.extensions.adapters.profiles import enabled_launch_options, read_launch_probe_results
from peerhub.extensions.adapters.sanitize import Sanitizer, env_secrets, path_secrets
from peerhub.extensions.adapters.structured import verdict_frame, write_schema
from peerhub.extensions.process_tree import capture_process_identity, process_created
from peerhub.extensions.runtime_contract import (CX_SANDBOX_START_FAILED, CX_SANDBOX_START_MESSAGE, InvalidWebGrant,
                                                 PrespawnError, RuntimeEvent, RuntimeTargetError, reply_evidence)

if TYPE_CHECKING:
    from peerhub.extensions.accounts import AccountRef, AccountSnapshot


_SETTINGS_VERSION_TIMEOUT_S = 30.0  # the cached --version probe behind a launch setting's minimum CLI version
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


PEER_ENV = "PEERHUB_PEER"  # peer CLI kind (cc, cx or ag) of a process started by `peerhub ask` or `batch`
STREAM_ENV = "PEERHUB_STREAM"  # its conversation stream
# #759 I759-1: a --web ask states search, page open and download as separate facts; the grant itself is unchanged.
def _web_note(*, has_page_reader: bool) -> str:
    """The `WEB:` line of a --web turn, true with or without a page reader (#1347)."""
    if has_page_reader:
        tools = "web search and page-reading tools"
        fallback = "If a page or file is blocked, continue from the publisher page, abstract or search result"
    else:
        tools = "web search tool"
        fallback = "This ask has no page reader, so report page open as not tried, continue from search results"
    return (f"WEB: this ask grants the CLI's {tools} only. Shell network commands "
            "(curl, Invoke-WebRequest, pip or git downloads) are not granted. Report web search, page open and "
            f"file download separately as used, denied or not tried. {fallback}, and name each source you did not "
            "read in full.\n\n")


@dataclass(frozen=True)
class _AgContinuation:
    prompt: str
    session_id: str
    transport: ag_transport.AgTransport
    settings_path: Path
    deadline: float
    scratch: AskScratch | None
    # #1206: the second turn's bypass check covers both turns against the ask's original baseline, so a record that
    # first becomes readable between the two scans is still attributed to the ask.
    bypass_baseline: ag_bypass.Baseline | None = ag_bypass.Baseline()
    bypass_facts: ag.StreamFacts | None = None
    earlier: ag_bypass.EarlierTurns = ag_bypass.EarlierTurns()  # #1209: what the ask's earlier asks recorded


def _both_turns(facts: ag.StreamFacts, prior: ag.StreamFacts | None) -> ag.StreamFacts:
    """The facts of a denial continuation's two streams together (`prior` is the first turn's)."""
    if prior is None:
        return facts
    return ag.StreamFacts(None if facts.run_commands is None or prior.run_commands is None
                          else facts.run_commands + prior.run_commands, facts.subagents | prior.subagents,
                          facts.links | prior.links)


def _parse_turn(stdout: bytes, truncated: bool) -> ag.StreamFacts | None:
    """An ag turn's stream facts, or None when the parse fails: that turn's delegation memory is then unknown (#1209),
    and its check parses again and reports the failure. Never raises."""
    try:
        return ag.stream_facts(stdout, truncated=truncated)
    except Exception:  # evidence must never fail the ask
        return None


def _turn_memory(facts: ag.StreamFacts | None, prior: ag.StreamFacts | None, continued: bool,
                 check: object) -> dict[str, Any]:
    """An ag stream turn's `ag_delegations` (#1209). A denial continuation's value covers both streams. When a stream
    of the turn was not parsed, the value names `earlier_turns_unknown`, so later turns withhold a read-only reply."""
    if facts is None or (continued and prior is None):
        return ag_bypass.turn_memory((ag_bypass.EARLIER_UNKNOWN,), stream_read=False, check=check)
    both = _both_turns(facts, prior)
    return ag_bypass.turn_memory(both.subagents, stream_read=both.run_commands is not None, check=check)


def _ag_bypass_evidence(stdout: bytes, conversation_id: str | None, version: str | None,
                        baseline: ag_bypass.Baseline | None, san: Sanitizer, *, truncated: bool = False,
                        prior: ag.StreamFacts | None = None, facts: ag.StreamFacts | None = None,
                        earlier: ag_bypass.EarlierTurns = ag_bypass.EarlierTurns()) -> dict[str, Any]:
    """`ag_bypass_check` and, when agy recorded a BypassSandbox run, `ag_sandbox_bypass` (#1147). Never raises.
    A truncated capture gives no run_command count, so its check is unverified; a turn that ran a subagent is
    unverified with `subagents` (#1206). `prior` is the first turn's stream of a denial continuation: the check then
    covers both turns. `facts` is this turn's stream, already parsed (then `stdout` is not read again). `earlier` is
    what the conversation's earlier asks recorded about delegation (#1209)."""
    try:
        facts = _both_turns(ag.stream_facts(stdout, truncated=truncated) if facts is None else facts, prior)
        check = ag_bypass.check(conversation_id or "", version, stream_run_commands=facts.run_commands,
                                stream_subagents=facts.subagents, baseline=baseline, earlier=earlier,
                                stream_links=facts.links)
        bypassed = [{"command": ag.command_excerpt(str(item["command"]), san), "step_status": item["step_status"],
                     **({"conversation": str(item["conversation"])} if item.get("conversation") else {})}
                    for item in check.get("bypassed", [])]
    except Exception:  # evidence must never fail the ask; a delegation already known still counts
        check: dict[str, Any] = {"status": "unverified", "reason": f"check failed (agy {version or 'unknown'})",
                                 "agy_version": version}
        bypassed = []
        known = set(earlier.signals).union(*(item.subagents for item in (facts, prior) if isinstance(item, ag.StreamFacts)),
                                           baseline.delegations if baseline is not None else ())
        if names := sorted(name for name in known if name in ag_bypass.SUBAGENT_SIGNALS):
            check["subagents"] = names
    evidence: dict[str, Any] = {"ag_bypass_check": dict(check, bypassed=bypassed) if bypassed else check}
    if bypassed:
        evidence["ag_sandbox_bypass"] = list(dict.fromkeys(item["command"] or "command text unavailable"
                                                           for item in bypassed))
    return evidence


class CliRuntimeTarget:
    """RuntimeTarget over one vendor CLI. `command` overrides binary resolution (tests use python fake CLIs)."""

    supports_interrupt = False
    supports_terminate = True
    supports_steer = False

    def __init__(self, kind: str, workspace: str | Path, *, model: str | None = None, effort: str | None = None,
                 profile: str | None = None, silence_timeout_s: float | None = None, writable: bool = False, web: bool = False,
                 command: Sequence[str] | None = None, timeout_s: float = DEFAULT_TIMEOUT_S, max_bytes: int = DEFAULT_MAX_BYTES,
                 env_extra: Mapping[str, str] | None = None, extra_secrets: Iterable[str] = (),
                 on_output: Callable[[str], None] | None = None, on_timeout_checkpoint: Callable[[float], None] | None = None,
                 account: AccountRef | None = None, env_unset: Iterable[str] = (), notice_alias: bool = False,
                 add_dirs: Iterable[str | Path] = (), task_class: str | None = None, file_only: bool = False,
                 exclusive_root_store: str | Path | None = None, read_dirs: Iterable[str | Path] = (),
                 read_dir_store: str | Path | None = None) -> None:
        """`exclusive_root_store`: the ask's store, given when `workspace` is its one writable folder (#1301).
        `read_dirs`: input folders the turn may read and may not edit with its file tools (#997), as the caller wrote
        them; they are checked at delivery, also against the folders of `read_dir_store`, the ask's store."""
        if kind not in registry.SPECS:
            raise ValueError(f"unknown provider kind {kind!r}")
        self._spec = registry.SPECS[kind]
        self._exclusive_store = None if exclusive_root_store is None else Path(exclusive_root_store).resolve()
        if self._exclusive_store is not None and (not writable or tuple(add_dirs)):
            raise ValueError("an exclusive writable folder needs a writable target without --add-dir")
        self._read_dir_texts = tuple(sorted((str(d) for d in read_dirs), key=os.path.normcase))
        self.read_dirs = input_dirs.request_key(self._read_dir_texts)
        if self.read_dirs and not (writable and input_dirs.supported(self._spec) and read_dir_store is not None):
            raise ValueError("read-only input folders need a writable target of a peer that has them, and the store")
        self._read_dir_store = None if read_dir_store is None else Path(read_dir_store).resolve()
        self._read_temp: Path | None = None
        InvalidWebGrant.check_mode(web=web, writable=writable)
        if web and not self._spec.supports_web:
            raise InvalidWebGrant(f"{kind} does not support --web. Remove --web or use a web-capable CLI peer.")
        self._web = web
        options = self._spec.applicable_options(enabled_launch_options(kind, workspace), writable=writable,
                                                task_class=task_class, file_only=file_only)
        roots = [str(Path(d).resolve()) for d in add_dirs]
        self._launch_options = options if roots else options - {"add_dir"}
        self._allow_add_dir = "add_dir" in options
        missing = [d for d in roots if not Path(d).is_dir()]
        if missing:
            raise ValueError(f"--add-dir is not an existing directory: {missing[0]}")
        self.add_dirs: tuple[str, ...] = tuple(dict.fromkeys(roots))
        if account is not None and kind not in ("cc", "cx"):
            raise PrespawnError("account isolation supports cc/cx only; ag authentication lives in the OS keyring")
        if silence_timeout_s is not None:
            silence_timeout_s = positive_seconds(silence_timeout_s, "silence_timeout_s")
        if profile is not None:
            from peerhub.extensions.adapters.profiles import qualified_profile, resolve_profile
            profile = qualified_profile(kind, profile)
            profile_model, profile_effort = resolve_profile(kind, profile, workspace, notice_alias=notice_alias)
            model = model if model is not None else profile_model
            effort = effort if effort is not None else profile_effort
        for v in (model, effort):
            if v is not None and not _MODEL_RE.match(v):
                raise ValueError("model/effort contains unsupported characters")
        if kind == "ag" and effort is not None:
            if effort not in ("low", "medium", "high", "xhigh", "max"):
                raise ValueError("ag effort must be low, medium, high, xhigh or max")
            # AG advertises effort-qualified model IDs. Do not send contradictory
            # settings and silently let vendor precedence choose a different tier.
            suffix = model.rsplit("-", 1)[-1] if model else None
            if suffix in ("low", "medium", "high") and suffix != effort:
                raise ValueError("ag effort conflicts with the effort-qualified model")
        self._resume_sessions: dict[str, str] = {}  # Bridge-provided bindings only, never inferred from output
        # #1209: the Bridge-provided memory fields of a resumed session's earlier terminal turns; None when unread.
        self._session_memory: dict[str, list[dict[str, Any]] | None] = {}
        self.runtime_kind = kind
        self._workspace = str(workspace)
        self._chain_workspace: str | None = None
        self._model, self._effort = model, effort
        self._profile, self._silence_timeout_s = profile, silence_timeout_s
        self._writable = writable  # peers are read-only unless the caller explicitly asks for write access
        self._command = list(command) if command is not None else None
        self._timeout_s, self._max_bytes = positive_seconds(timeout_s, "timeout_s"), max_bytes
        self._on_output = on_output
        self._on_timeout_checkpoint = on_timeout_checkpoint
        self._active_lock = threading.Lock()
        self._active: dict[str, BoundedProcess] = {}
        self.workspace_activity: Callable[[float], None] | None = None
        self.workspace_before_release: Callable[[], None] | None = None
        self.workspace_after_exit: Callable[[], bool] | None = None
        self.workspace_probe_scope: Callable[[], AbstractContextManager[None]] | None = None
        self.workspace_contain_tree = False
        self.read_only_workspace_paths: tuple[Path, ...] = ()
        self.workspace_tree_exited: bool | None = None
        self.workspace_root_exited = True
        # #676: the live grant probe (tools/grant_conformance_probe) reads each turn's raw provider result and per-ask
        # scratch here; best-effort, after the turn's finalization.
        self.on_provider_result: Callable[[ProcessResult, Path | None], None] | None = None
        self._account = account
        self._parent_env = dict(os.environ)
        self._env_extra = dict(env_extra or {})
        self._extra_secrets = tuple(extra_secrets)
        # #374: batch ids describe the ask process only; a nested ask made by the provider is not a task of that batch.
        # #514: the peer markers are set per delivery; probes and nested asks never inherit the caller's.
        unset = {name.upper() for name in env_unset} | {
            "PEERHUB_BATCH_ID", "PEERHUB_BATCH_TASK", BATCH_TIMEOUT_ENV, BATCH_CHAIN_ENV, PEER_ENV, STREAM_ENV,
        }
        self._env_unset = unset
        merged = {**self._parent_env, **self._env_extra}
        self._child_env: dict[str, str] | None = (
            None if account is not None else common.launch_environment(
                self._spec, {name: value for name, value in merged.items() if name.upper() not in unset}))
        self.env_scrubbed: list[str] = []
        self._san = Sanitizer(secrets=[*env_secrets(merged), *self._extra_secrets])
        self.evidence: deque[dict[str, Any]] = deque(maxlen=100)  # sanitized and bounded
        self._ag_transport: ag_transport.AgTransport | None = None  # decided before submission, consumed by the next delivery

    @property
    def timeout_s(self) -> float:
        return self._timeout_s

    @property
    def silence_timeout_s(self) -> float | None:
        return self._silence_timeout_s

    @property
    def silence_mode(self) -> SilenceMode:
        return self._spec.silence_mode

    @property
    def _env(self) -> dict[str, str]:
        if self._child_env is None:
            raise PrespawnError("account environment has not been bound")
        return self._child_env

    @property
    def env(self) -> Mapping[str, str]:
        """The prepared child environment."""
        if self._child_env is not None:
            return MappingProxyType(self._child_env)
        return MappingProxyType(self._env)

    @property
    def workspace(self) -> str:
        """The child's launch directory."""
        return self._workspace

    @property
    def workspace_writable(self) -> bool:
        return self._writable

    @property
    def read_only_input_roots(self) -> tuple[str, ...]:
        if not self._writable and self._spec.read_only_isolation == "os_sandbox":
            return self.add_dirs
        return ()

    def bind_account_env(self, snapshot: AccountSnapshot) -> None:
        from peerhub.extensions.accounts import ROOT_VARS, scrub_names

        if self._account is None or snapshot.slot_id != self._account.slot_id or snapshot.provider != self.runtime_kind:
            raise PrespawnError("account snapshot does not match target identity")
        root_var = ROOT_VARS[snapshot.provider]
        merged = {**self._parent_env, **self._env_extra}
        self.env_scrubbed = scrub_names(self._parent_env, snapshot.provider)
        removed = {name.upper() for name in scrub_names(merged, snapshot.provider)} | self._env_unset
        # Normalize the root variable's spelling so mixed-case keys cannot win.
        self._child_env = common.launch_environment(self._spec, {name: value for name, value in merged.items()
                                                                 if name.upper() not in removed and name.upper() != root_var})
        self._child_env[root_var] = str(snapshot.root_realpath)
        self._san = Sanitizer(secrets=[*env_secrets(self._parent_env), *env_secrets(merged),
                                      *self._extra_secrets, *path_secrets(str(snapshot.root_realpath))])

    def execution_metadata(self, *, renew: Callable[[], None] | None = None) -> dict[str, Any]:
        metadata: dict[str, Any] = {"launch_options": sorted(self._launch_options)}
        if self._account is not None:
            metadata["env_scrubbed"] = list(self.env_scrubbed)
        self._ag_transport = None
        if self._child_env is None:
            return metadata
        try:
            check = self.validate_execution_policy()
        except PrespawnError:
            # Delivery will report the refusal through its pre-spawn failure path.
            return metadata
        if notice := self._read_only_notice(check):
            metadata["read_only_check"] = notice
        if self.runtime_kind == "ag":
            try:
                decision = self._ag_transport_decision(renew=renew)
            except Exception as e:  # evidence must never fail the delivery; the decision fails it closed instead
                decision = ag_transport.AgTransport("undetermined", "help", None, f"cannot determine agy stdin support: {type(e).__name__}")
            self._ag_transport = decision
            metadata.update(decision.metadata())
        return metadata

    def _read_only_notice(self, check: common.ReadOnlyCheck | None) -> dict[str, str | None] | None:
        if check is None or check.status != "unconfirmed":
            return None
        return {"status": check.status, "reason": self._san.clean(check.reason, common.EXCERPT_CHARS),
                "command": check.command}

    def _ag_transport_decision(self, *, renew: Callable[[], None] | None = None) -> ag_transport.AgTransport:
        return ag_transport.select_transport(self._launch_base, self._env, self._workspace, self._spec.binary, renew=renew,
                                             probe=self._probe_workspace if self.workspace_probe_scope is not None else None)

    @property
    def can_resume(self) -> bool:
        return self._spec.can_resume and self._spec.nonpersistent_option not in self._launch_options

    @property
    def resumable(self) -> bool:
        """Whether this target's launch options permit native session reuse."""
        return self.can_resume

    # ---- helpers
    def _argv_roots(self, roots: tuple[str, ...], session: str | None, env: Mapping[str, str]) -> tuple[str, ...]:
        """#1250: a resumed writable cx turn passes its roots as config, which replaces the config file's own."""
        resume_roots = getattr(self._spec, "resume_roots", None)
        if session is None or not self._writable or resume_roots is None:
            return roots
        return cast(tuple[str, ...], resume_roots(roots, env, self._workspace, self._note))

    def _note(self, event: str, **kw: Any) -> None:
        self.evidence.append({"ts": _now(), "provider": self.runtime_kind, "event": event, **kw})

    def _attach_schema(self, invocation: ExitStack, base: list[str], argv: list[str]) -> tuple[list[str], bool]:
        """#979: argv with the verdict schema from a per-ask directory; unchanged (text parsing) when it cannot pass."""
        try:
            parent = None if self._writable else self._checked_temp_parent()  # writable asks keep tempfile's fallback
            directory = invocation.enter_context(tempfile.TemporaryDirectory(prefix=SCHEMA, dir=parent,
                                                                            ignore_cleanup_errors=True))
            candidate = [*base, *self._spec.structured_turn(argv[len(base):], write_schema(Path(directory)))]
            check_argv(candidate)
        except (OSError, ValueError) as e:
            self._note("structured_verdict_skipped", reason=type(e).__name__)
            return argv, False
        return candidate, True

    def _base(self) -> list[str] | None:
        return list(self._command) if self._command is not None else registry.resolve_binary(self._spec)

    def _launch_base(self) -> list[str] | None:
        """The command every launch starts with: the binary and its launch arguments (R-cli-no-self-update)."""
        base = self._base()
        return None if base is None else [*base, *self._spec.launch_prefix(options=self._launch_options)]

    def validate_execution_policy(self) -> common.ReadOnlyCheck | None:
        """Check launch policy, deferring the saved gate until the account environment is bound."""
        if self.add_dirs and "add_dir" not in self._launch_options:
            raise PrespawnError(f"--add-dir is disabled by launch_options.{self.runtime_kind}.add_dir")
        if self.read_dirs and not self._allow_add_dir:  # #997: the same switch stops every extra folder
            raise PrespawnError(f"--read-dir is disabled by launch_options.{self.runtime_kind}.add_dir")
        if not self._writable and self._spec.has_read_only_gate and self._child_env is not None:
            return self._spec.require_read_only_launch(self._base(), self._child_env, read_launch_probe_results())
        return None

    # ---- discovery (LIVE-004/005): never spends model tokens
    def discover(self, timeout_s: float = 20.0) -> dict[str, Any]:
        """Observed version + capabilities as timestamped evidence. Unavailable/unsupported is reported, never synthesized."""
        caps: dict[str, dict[str, Any]] = {c: {"status": "unsupported", "source": "adapter", "reason": "not implemented by this adapter"}
                                 for c in ("interrupt", "steer")}
        caps["terminate"] = {"status": "supported", "source": "adapter",
                             "reason": "kills active local process tree and observes exit"}
        info: dict[str, Any] = {"provider": self.runtime_kind, "observed_at": _now(), "available": False, "version": None,
                                "version_line": None, "reason": None}
        try:
            base = self._base()
            if base is None:
                raise SpawnFailure(common.executable_not_found(self._spec.binary))
            if not os.path.isdir(self._workspace):
                raise SpawnFailure(common.WORKSPACE_NOT_A_DIRECTORY)
            env = self._env
            launch = [*base, *self._spec.launch_prefix(options=self._launch_options)]
            observed = common.cached_cli_version(
                base, env, lambda: common.run_version_probe(launch, env=env, cwd=self._workspace, timeout_s=timeout_s,
                                                            max_bytes=self._max_bytes, san=self._san),
                wait_s=timeout_s)
        except SpawnFailure as e:
            info["reason"] = self._san.clean(f"cannot spawn: {e}", common.EXCERPT_CHARS)
            info["capabilities"] = {c: {"status": "unavailable", "source": "discovery", "reason": "provider CLI not available"}
                                    for c in ("resume", *caps)}
            self._note("discover", available=False)
            return info
        line = self._san.clean(observed.line) if observed.line is not None else None
        version = self._san.clean(observed.version) if observed.version is not None else None
        ok = observed.failure is None
        info.update(available=ok, version=version if version == observed.version else None, version_line=line)
        if not ok:
            info["reason"] = "timeout" if observed.failure in common.PROBE_TIMEOUT_FLAGS else f"--version {observed.failure}"
        cli_resume = "unavailable"
        if ok:
            try:
                h = common.probe_cli(launch, ["--help"], env=env, cwd=self._workspace, timeout_s=timeout_s, max_bytes=self._max_bytes)
                cli_resume = "supported" if h.returncode == 0 and self._spec.resume_flag in (h.stdout + h.stderr).decode("utf-8", "replace") else "unsupported"
            except SpawnFailure:
                cli_resume = "unavailable"
        caps["resume"] = {"status": "supported" if self.resumable else "unsupported", "source": "adapter", "cli_status": cli_resume,
                          "reason": "explicit vendor session binding" if self.resumable else "native resume is disabled",
                          "fallback": "fresh session generation with Stream catch-up"}
        info["capabilities"] = caps
        self._note("discover", available=ok, version=info["version"])
        return info

    # ---- RuntimeTarget
    def fingerprint(self) -> str:
        return f"adapter:{self.runtime_kind}:v2"

    def binding(self) -> str:
        binding = f"{self._model or 'default'}/{self._effort or 'default'}"
        binding = f"{self._profile}/{binding}" if self._profile is not None else binding
        # The provider cwd and write mode decide whether a native session may be reused; keep the path itself out of Records.
        scope = f"{os.path.normcase(str(Path(self._workspace).resolve()))}|{'w' if self._writable else 'r'}"
        if self.add_dirs:  # #517: other workspace roots are part of what a resumed session may access
            scope += "|add:" + "|".join(os.path.normcase(d) for d in self.add_dirs)
        if self.read_dirs:  # #997
            scope += "|read:" + json.dumps(list(self.read_dirs))
        if self._account is not None:
            scope += f"|acct:{self._account.slot_id}"
        if not self._writable and self._spec.read_only_binding_revision is not None:
            # #1209: the read-only tool set, web tools included, is fixed when a conversation starts, so a conversation
            # begun with --web must not be resumed by an ask without it.
            scope += f"|{self._spec.read_only_binding_revision}" + ("|web" if self._web else "")
        if self._exclusive_store is not None:  # #1301: what this session may write differs
            scope += "|xroot"
        return f"{binding}#{hashlib.sha256(scope.encode('utf-8')).hexdigest()[:12]}"

    def session_binding(self) -> dict[str, Any]:
        """Effective creation metadata; no cwd, credentials or vendor identity."""
        facts = dict(profile=self._profile, model=self._model, effort=self._effort, writable=self._writable)
        if self._child_env is not None and self._spec.has_rollout_context:
            root = quota_config_root(self.runtime_kind, self._child_env)
            if root is not None:
                facts["codex_root_key"] = config_root_key(root)
        return facts

    def read_only_chain_binding(self) -> tuple[str, str, str | None, str, str, str]:
        argv = self._spec.argv(self._model, self._effort, "", self._writable,
                               options=self._launch_options, add_dirs=self.add_dirs, web=self._web)
        if (self._writable or self.add_dirs or self._spec.workspace_access == "none"
                or self._spec.read_only_isolation != "os_sandbox" or not self._spec.enforces_read_only(argv)):
            raise PrespawnError("chain requires an OS-enforced read-only invocation without extra roots")
        # #978: a per-ask rule opt-out would make delivered argv differ from this frozen binding; refuse it here.
        chain_refusal = getattr(self._spec, "chain_execpolicy_refusal", None)
        if chain_refusal is not None:
            env = self._child_env if self._child_env is not None else {**self._parent_env, **self._env_extra}
            if reason := chain_refusal(env):
                raise PrespawnError(reason)
        flags = (*self._spec.launch_prefix(options=self._launch_options), *argv)
        return (self.runtime_kind, str(Path(self._workspace).resolve(strict=True)), self._profile, self.binding(),
                self.fingerprint(), hashlib.sha256(json.dumps(flags).encode("ascii")).hexdigest())

    def require_chain_workspace(self, workspace: str) -> None:
        self._chain_workspace = workspace

    def quota_pools(self) -> list[str] | None:
        """Store quota is observed for the default account and known model pools."""
        if self._account is not None:
            return None
        if self.runtime_kind == "cx":
            scopes = ["X-7D", "X-5H"]
        elif self.runtime_kind == "cc":
            model = self._model or ""
            if model.startswith(("fable", "claude-fable")):
                scopes = ["C-7D", "C-5H", "F-7D"]
            else:
                scopes = ["C-7D", "C-5H"]  # the all-models pools also apply to CLI-default models
        else:
            from peerhub.extensions.adapters.profiles import inspect_model_pools
            try:
                model_pools = inspect_model_pools(self._model or "", self._workspace)
            except (OSError, ValueError):
                return None
            if not model_pools or not model_pools["verified"]:
                return None
            scopes = sorted(model_pools["pools"], key=lambda scope: (not scope.endswith("7D"), scope))
        return [f"quota:{self.runtime_kind}:{scope}" for scope in scopes]

    def create_session(self) -> str:
        return f"{self.runtime_kind}-local-{uuid.uuid4().hex}"  # a local handle: one process per delivery, no vendor call

    def resume_session(self, external_session_id: str, *, vendor_session_id: str | None = None) -> str:
        """Bind an explicit vendor id; the one-argument Bridge call remains valid."""
        if not self.resumable:
            self._note("resume_unsupported")
            return "unsupported"
        if vendor_session_id is None:
            return "missing"
        if common.session_id(vendor_session_id) is None:
            return "rejected"
        with self._active_lock:
            if external_session_id in self._active:
                return "rejected"
            self._resume_sessions[external_session_id] = vendor_session_id
            self._session_memory.pop(external_session_id, None)  # a binding never inherits an older session's memory
        return "ok"

    @property
    def session_memory_keys(self) -> tuple[str, ...]:
        """The terminal result fields the Bridge hands back on a native resume (`remember_session`)."""
        return tuple(self._spec.session_memory_keys)

    def remember_session(self, external_session_id: str, prior_turns: list[dict[str, Any]] | None) -> None:
        """The `session_memory_keys` fields of each earlier terminal turn of the resumed session, oldest first, or
        None when the Bridge could not read them all. A resumed turn without this call counts as unread (#1209)."""
        with self._active_lock:
            self._session_memory[external_session_id] = (None if prior_turns is None
                                                         else [dict(turn) for turn in prior_turns])

    def _earlier_turns(self, external_session_id: str) -> ag_bypass.EarlierTurns:
        """What a resumed session's earlier asks recorded about delegation; unknown without the Bridge's memory."""
        with self._active_lock:
            return ag_bypass.earlier_turns(self._session_memory.get(external_session_id))

    def terminate(self, external_session_id: str) -> None:
        with self._active_lock:
            proc = self._active.get(external_session_id)
            if proc is None:
                raise RuntimeTargetError("nothing running")
        # Keep the process reference, not the registry lock, during the bounded OS wait.
        # A racing session replacement cannot redirect this cancellation to a new process.
        try:
            proc.terminate()
        except OSError as e:
            self._note("terminate_failed", pid=proc.pid, error=str(e), termination_confirmed=False)
            raise RuntimeTargetError(str(e), termination_confirmed=False) from e
        self._note("terminated", pid=proc.pid, termination_confirmed=True)

    def deliver_supervised(self, external_session_id: str, record: Any, catch_up: list[Any],
                           publish_launch: Callable[[dict[str, Any]], None]) -> Iterable[RuntimeEvent]:
        return self.deliver(external_session_id, record, catch_up, publish_launch=publish_launch)

    def _checked_temp_parent(self) -> Path:
        parent = temp_parent_without_probe()
        if not parent.is_absolute():
            raise ValueError("the system temp directory must be absolute")
        parent = parent.resolve(strict=True)
        paths = self.read_only_workspace_paths
        if not paths and not self._writable:
            paths = tuple(Path(root).resolve() for root in (self._workspace, *self.add_dirs))
        if any(parent.is_relative_to(path) for path in paths):
            raise ValueError("the system temp directory is inside a monitored workspace path")
        return parent

    @property
    def read_temp_parent(self) -> Path:
        """The one temp folder of an ask with input folders (#997): its scratch and settings file go there, and the
        input folders are checked against it."""
        if self._read_temp is None:
            try:
                self._read_temp = self._checked_temp_parent()
            except (OSError, ValueError) as e:
                raise PrespawnError("cannot select the temp folder for --read-dir") from e
        return self._read_temp

    def checked_read_dirs(self, env: Mapping[str, str]) -> tuple[Path, ...]:
        """#997: the input folders as they are now, checked against what a launch with `env` protects."""
        if not self.read_dirs:
            return ()
        assert self._read_dir_store is not None  # required with read_dirs
        return input_dirs.checked_folders(self._read_dir_texts, input_dirs.protected_folders(
            workspace=self._workspace, add_dirs=self.add_dirs, temp_parent=self.read_temp_parent,
            db=self._read_dir_store, settings_home=self._spec.read_dir_settings_home(env)))

    def _prespawn_read_dirs(self, check: Callable[[], tuple[Path, ...]]) -> tuple[Path, ...]:
        try:
            return check()
        except input_dirs.ReadDirRefusal as e:
            raise PrespawnError(self._san.clean(str(e)), reason=e.reason) from e

    def _require_read_dirs(self, env: Mapping[str, str]) -> None:
        """#997: the last step before the spawn, after every wait (the version probe can take 30 seconds): the folders
        and what they must not overlap, with the environment the turn gets."""
        self._prespawn_read_dirs(lambda: self.checked_read_dirs(env))

    def _read_dir_launch(self) -> tuple[str, dict[str, Any], dict[str, Any]]:
        """#997: the line before the prompt, the settings' input folders and the temp folder to use, all empty for an
        ask without input folders. Kept out of the delivery, which pyright can no longer analyze with more branches."""
        if not self.read_dirs:
            return "", {}, {}
        # The line and the rules need the real paths now; `_require_read_dirs` judges the folders again before the spawn.
        folders = self._prespawn_read_dirs(
            lambda: tuple(dict.fromkeys(input_dirs.plain_folder(text) for text in self._read_dir_texts)))
        return (self._spec.read_dir_note(folders), {"read_dirs": tuple(map(str, folders))},
                {"parent": self.read_temp_parent})

    def _require_settings_version(self, settings: Mapping[str, Any], base: list[str], env: Mapping[str, str],
                                  san: Sanitizer) -> None:
        """#676: fail closed when the installed CLI cannot honour the settings (cc: hook `onFailure`)."""
        if not self._spec.launch_settings_need_version(settings):
            return
        problem = self._spec.launch_settings_error(settings, self._settings_cli_version(base, env, san))
        if problem is None:
            return
        raise PrespawnError(san.clean(problem, common.EXCERPT_CHARS), reason=getattr(problem, "reason", None))

    def _read_only_check_env(self, invocation: ExitStack, env: Mapping[str, str]) -> dict[str, str]:
        """#1025: a per-ask pytest basetemp, default temp directory and empty bytecode cache prefix outside the
        monitored roots, and the configured Git filters pinned off. #1233: Git runs by absolute path from outside the
        workspace and the added roots; without such a Git the ask is refused."""
        try:
            git_program((self._workspace, *self.add_dirs))
        except GitUnavailable as e:
            raise PrespawnError(f"cannot list the Git filters to disable for this read-only ask: {e}") from e
        drivers = common.git_filter_drivers(self._workspace, env, self.add_dirs)
        if drivers is None:
            raise PrespawnError("cannot list the Git filter drivers to disable for this read-only ask")
        submodules = common.git_submodule_names(self._workspace, env, self.add_dirs)
        if submodules is None:
            raise PrespawnError("cannot list the Git submodules to ignore for this read-only ask")
        try:
            parent = self._checked_temp_parent()
            basetemp, temp, pycache = (
                invocation.enter_context(tempfile.TemporaryDirectory(prefix=prefix, dir=parent,
                                                                     ignore_cleanup_errors=True))
                for prefix in (PYTEST, TMP, PYCACHE))
        except ValueError as e:
            raise PrespawnError(str(e)) from e
        except OSError as e:
            raise PrespawnError("cannot allocate a system temp directory for read-only pytest") from e
        return common.read_only_check_env(env, basetemp, drivers, submodules, temp=temp, pycache=pycache)

    def _probe_workspace(self, base: list[str], args: list[str], *, env: Mapping[str, str], cwd: str,
                         timeout_s: float, max_bytes: int) -> ProcessResult:
        scope = self.workspace_probe_scope
        assert scope is not None
        with scope():
            proc = BoundedProcess([*base, *args], stdin=None, cwd=cwd, env=env, timeout_s=timeout_s, max_bytes=max_bytes)
            proc.start(suspended=True, contain_tree=True)
            try:
                proc.release_launch()
                result = proc.wait()
            except BaseException:
                proc.abort()
                raise
            if not result.tree_exited:
                raise PrespawnError("The read-only probe process tree could not be verified as exited.")
        return result

    def _settings_cli_version(self, base: list[str], env: Mapping[str, str], san: Sanitizer) -> str | None:
        """The installed CLI version (cached `--version` probe), or None when it cannot be determined."""
        launch = [*base, *self._spec.launch_prefix(options=self._launch_options)]
        probe = self._probe_workspace if self.workspace_probe_scope is not None else None
        try:
            observed = common.cached_cli_version(
                base, env, lambda: common.run_version_probe(launch, env=env, cwd=self._workspace,
                                                            timeout_s=_SETTINGS_VERSION_TIMEOUT_S,
                                                            max_bytes=self._max_bytes, san=san, probe=probe),
                wait_s=_SETTINGS_VERSION_TIMEOUT_S)
        except (SpawnFailure, OSError):
            return None
        return observed.version if observed.failure is None else None

    def _delivery_note(self, scratch: Path) -> str:
        """#1304: an ask with its own temp folder has two writable places, so the turn is told which is for what."""
        return (f"Files the brief asks for are delivered where it says, otherwise in {Path(self._workspace).resolve()}; "
                f"the scratch directory {scratch} is only for disposable files, deleted after this ask.\n\n")

    def _check_workspace(self, invocation: ExitStack, base: list[str], env: dict[str, str],
                         options: frozenset[str]) -> tuple[AskScratch | None, frozenset[str]]:
        """What must hold before the turn starts in the workspace (PrespawnError). An exclusive ask (#1301) first runs
        its refusals and gets its one temp folder there, its only scratch, and ends with the launch proof."""
        preflight = getattr(self._spec, "workspace_preflight", None)  # R-cx-workspace-cwd: the cwd is confirmed
        probe = self._probe_workspace if self.workspace_probe_scope is not None else None
        scratch: AskScratch | None = None
        exclusive: dict[str, bool] = {}
        try:
            if self._exclusive_store is not None:
                program = base[:len(base) - len(self._spec.launch_prefix(options=self._launch_options))]
                scratch = exclusive_root.prepare(invocation, self._workspace, spec=self._spec, env=env,
                                                 db=self._exclusive_store, program=program, note=self._note)
                exclusive, options = {"exclusive": True}, options | {exclusive_root.OPTION}
            if preflight is not None:
                preflight(base=base, workspace=self._workspace, env=env, writable=self._writable, note=self._note,
                          probe=probe, **exclusive)
            if exclusive:
                self._spec.prove_exclusive_root(base=base, root=self._workspace, env=env, probe=probe)
        except exclusive_root.ExclusiveRootRefusal as e:
            raise PrespawnError(self._san.clean(str(e)), reason=e.reason) from e
        return scratch, options

    def deliver(self, external_session_id: str, record: Any, catch_up: list[Any], *,
                publish_launch: Callable[[dict[str, Any]], None] | None = None) -> Iterable[RuntimeEvent]:
        with ExitStack() as ask_resources:
            yield from self._deliver_turn(external_session_id, record, catch_up, publish_launch, ask_resources,
                                          is_ag=self.runtime_kind == "ag", is_cc=self.runtime_kind == "cc")

    def _deliver_turn(self, external_session_id: str, record: Any, catch_up: list[Any],
                      publish_launch: Callable[[dict[str, Any]], None] | None, ask_resources: ExitStack, *,
                      is_ag: bool, is_cc: bool,
                      continuation: _AgContinuation | None = None) -> Generator[RuntimeEvent, None, None]:
        tools = self._spec.brief_tools_for(writable=self._writable) if self._spec.include_tools_in_prompt else None
        prompt_record = record if continuation is None else SimpleNamespace(body=continuation.prompt)
        original_prompt = common.render_prompt(prompt_record, catch_up)
        prompt = common.render_prompt(prompt_record, catch_up, tools=tools) if tools is not None else original_prompt
        # A cycle may pick up an earlier queued prompt. Apply web only to its own grant.
        web = getattr(record, "metadata", {}).get("web") is True
        if web and not self._web:
            raise PrespawnError("the queued prompt requires --web; retry that ask with its original grant")
        # ---- genuine pre-spawn failures: nothing was created
        env = self._env  # a turn, including a continuation, requires the environment before checking policy
        read_only_check = self.validate_execution_policy()
        stream = False
        decision = continuation.transport if continuation is not None else None
        if continuation is None and is_ag:
            surrogate = next((i for i, ch in enumerate(original_prompt) if "\ud800" <= ch <= "\udfff"), None)
            if surrogate is not None:
                raise PrespawnError(f"prompt contains a lone surrogate at index {surrogate}")
            decision, self._ag_transport = self._ag_transport or self._ag_transport_decision(), None
            if decision.transport not in ("stream", "argv"):
                raise PrespawnError(self._san.with_prompt(original_prompt).clean(decision.error or "cannot determine agy stdin support", common.EXCERPT_CHARS))
        if decision is not None:
            stream = decision.transport == "stream"
        prefix = _web_note(has_page_reader=self._spec.has_page_reader) if web else ""
        if input_roots := self.read_only_input_roots:
            prefix += "Additional read-only input directories: " + json.dumps(input_roots, ensure_ascii=False) + "\n\n"
        input_note, input_rules, checked_temp = self._read_dir_launch()
        prefix += input_note
        prompt = prefix + prompt
        n_bytes = len(prompt.encode("utf-8"))
        limit = common.MAX_PROMPT_BYTES if stream else min(common.MAX_PROMPT_BYTES, self._spec.max_prompt_bytes)
        if n_bytes > limit and continuation is None:
            prompt = prefix + common.render_prompt(record, catch_up, limit=limit - len(prefix.encode("utf-8")),
                                                   tools=tools)
            n_bytes = len(prompt.encode("utf-8"))
        if n_bytes > limit:
            raise PrespawnError(f"prompt is {n_bytes} bytes, exceeding the {self.runtime_kind} inline limit of {limit} bytes "
                                f"(catch-up history is never truncated silently; lower the catch-up budget)")
        if is_ag:
            source, version = (decision.source, decision.version) if decision is not None else (None, None)
            if self._writable:
                ag.require_writable_stream(stream, source, version)
            else:
                ag.require_read_only_stream(stream, source, version)
        san = self._san.with_prompt(prompt)
        if tools is not None:
            san = san.with_prompt(original_prompt)
        if not Path(self._workspace).is_dir():
            raise PrespawnError(common.WORKSPACE_NOT_A_DIRECTORY)
        base = self._launch_base()
        if base is None:
            raise PrespawnError(common.executable_not_found(self._spec.binary))
        with self._active_lock:
            requested_vendor_session = self._resume_sessions.get(external_session_id)
        if continuation is not None:
            requested_vendor_session = continuation.session_id
        # #1147: under --sandbox, read agy's own record of BypassSandbox runs after the turn. A resumed conversation's
        # earlier calls are read first so that only this turn's calls count.
        bypass_check = is_ag and stream and bool(self._launch_options & ag_bypass.SANDBOX_OPTIONS)
        agy_version = decision.version if decision is not None else None
        bypass_baseline: ag_bypass.Baseline | None = ag_bypass.Baseline()
        earlier = ag_bypass.EarlierTurns()
        if continuation is not None:
            bypass_baseline = continuation.bypass_baseline  # both turns are checked against the ask's start
            earlier = continuation.earlier
        elif bypass_check and requested_vendor_session is not None:
            bypass_baseline = ag_bypass.baseline(requested_vendor_session, agy_version)
            earlier = self._earlier_turns(external_session_id)  # #1209: also a delegation seen only in a stream
        # #514: mark the peer process so project hooks can tell it from the owner's own session.
        peer_env = common.launch_environment(self._spec, env, model_turn=True, options=self._launch_options)
        peer_env.update({PEER_ENV: self.runtime_kind, STREAM_ENV: str(getattr(record, "stream_id", "") or "")})
        self._require_read_dirs(peer_env)  # here, ahead of scratch's own refusal of a moved temp, and again before the spawn
        # #978: a spec may refuse before launch (ValueError) or add per-turn options, with receipt evidence.
        turn_options = self._launch_options
        rules_evidence: dict[str, str] = {}
        execpolicy_options = getattr(self._spec, "execpolicy_options", None)
        if execpolicy_options is not None:
            try:
                extra, rules_evidence = execpolicy_options(self._workspace, peer_env,
                                                           writable=self._writable,
                                                           chain=self._chain_workspace is not None)
            except ValueError as e:
                raise PrespawnError(self._san.clean(str(e))) from e  # untruncated: it names the file and the opt-out
            turn_options = turn_options | extra
            if rules_evidence:
                self._note("execpolicy_rules", **rules_evidence)
        invocation = ExitStack()
        capture = None
        proc: BoundedProcess | None = None
        launched = False
        structured = self._spec.structured_option in self._launch_options
        settings_path = None
        expected_agent: str | None = None
        try:
            roots = self.add_dirs
            scratch_reason: str | None = None
            allocation: str | None = None
            scratch, turn_options = self._check_workspace(invocation, base, peer_env, turn_options)
            prepare_scratch = getattr(self._spec, "prepare_test_scratch", None)
            if prepare_scratch is not None and scratch is None:
                roots, scratch, scratch_reason, allocation = prepare_scratch(
                    invocation, base=base, workspace=self._workspace, env=peer_env, roots=roots,
                    writable=self._writable, allow_add_dir=self._allow_add_dir, note=self._note,
                )
            scratch_evidence: dict[str, str] = {}
            if scratch is not None:
                scratch_evidence = {"status": "available", "allocation": scratch.path.name}
            elif scratch_reason is not None:
                scratch_evidence = {"status": "unavailable", "reason": scratch_reason, "affected_tmp_path": "NOT RUN"}
                if allocation is not None:
                    scratch_evidence["allocation"] = allocation
                self._note("scratch_unavailable", reason=scratch_reason, affected_tmp_path="NOT RUN")
                prompt = (f"Windows cx scratch is unavailable ({scratch_reason}). Report affected tmp_path tests "
                          "as NOT RUN and hand them back to the lead.\n\n" + prompt)
                if len(prompt.encode("utf-8")) > limit:
                    raise PrespawnError("prompt exceeds the inline limit with the scratch-unavailable notice")
            elif continuation is not None:
                scratch = continuation.scratch
                if scratch is not None:
                    try:
                        scratch.validate_for_reuse()
                    except (OSError, ValueError, RuntimeError) as e:
                        raise PrespawnError("cannot verify the existing per-ask scratch") from e
            elif self._writable and self._allow_add_dir:
                try:
                    scratch = allocate_ask_scratch(ask_resources if is_ag else invocation,
                                                   Path(self._workspace), roots, self._note,
                                                   **checked_temp)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
                    raise PrespawnError("cannot allocate per-ask scratch outside the workspace") from e
                if not is_ag:
                    roots = (*roots, str(scratch.path))
            if scratch is not None:
                scratch_tools = self._spec.brief_tools_for(writable=True)
                prefix += self._delivery_note(scratch.path)
                prompt = prefix + common.render_prompt(prompt_record, catch_up, tools=scratch_tools, scratch=scratch.path,
                                                       limit=limit - len(prefix.encode("utf-8")))
                if len(prompt.encode("utf-8")) > limit:
                    raise PrespawnError("prompt exceeds the inline limit with the scratch directory")
                san = san.with_prompt(prompt)
            if is_ag:
                settings_path = continuation.settings_path if continuation is not None else ag.ask_settings_file(
                    ask_resources, Path(self._workspace), roots, writable=self._writable, web=web, note=self._note,
                    scratch=scratch.path if scratch else None)
                expected_agent = ag.turn_agent(settings_path, writable=self._writable, web=web,
                                               workspace=Path(self._workspace).resolve(), rewrite=continuation is not None)
                argv = ag.AgSpec.turn_argv(self._model, self._effort, None if stream else prompt, self._writable,
                                          requested_vendor_session, options=self._launch_options, add_dirs=roots,
                                          web=web, base=base, settings_path=settings_path)
                stdin_payload = ag.encode_user_line(prompt) if stream else None
            else:
                argv = [*base, *self._spec.argv(self._model, self._effort, prompt, self._writable, requested_vendor_session,
                                                options=turn_options,
                                                add_dirs=self._argv_roots(roots, requested_vendor_session, peer_env), web=web)]
                stdin_payload = prompt.encode("utf-8") if self._spec.stdin_prompt else None
                if structured:
                    argv, structured = self._attach_schema(invocation, base, argv)
            try:
                check_argv(argv)
            except ValueError as e:
                raise PrespawnError(san.clean(str(e), common.EXCERPT_CHARS)) from e

            parser = IncrementalEventParser(self.runtime_kind, max_bytes=self._max_bytes, spec=self._spec)

            def mark_display_truncated() -> None:
                if proc is not None:
                    proc.mark_display_truncated()

            def emit(text: str) -> bool:
                if self._on_output is None:
                    return False
                try:
                    self._on_output(self._san.clean(text))
                    return True
                except Exception:
                    self._on_output = None
                    display.mark_truncated()
                    return False

            display = LiveOutput(self.runtime_kind, stream, self._max_bytes, emit, mark_display_truncated)

            def display_callback(chunk: bytes) -> None:
                if self._on_output is not None:
                    try:
                        display.feed(chunk)
                    except Exception:
                        self._on_output = None
                        display.mark_truncated()
                else:
                    display.mark_truncated()

            if not self._writable and self._spec.contains_read_only_checks:
                pins = self._read_only_check_env(invocation, peer_env)
                # Windows names are case-insensitive: drop an inherited `Temp` or `tmpdir` the pin would not replace.
                for name in [name for name in peer_env if name.upper() in pins and name not in pins]:
                    del peer_env[name]
                peer_env.update(pins)
            # #786: settings the launch must carry (cc's Bash grant) share the per-ask capture file.
            try:
                settings = self._spec.launch_settings(
                    writable=self._writable, workspace=self._workspace, roots=tuple(roots), **input_rules)
            except ValueError as e:  # #676: e.g. the cc gate snapshot would land inside a writable root
                raise PrespawnError(san.clean(str(e), common.EXCERPT_CHARS)) from e
            if settings is not None:
                self._require_settings_version(settings, base, peer_env, san)
            capture =self._spec.prepare_instruction_capture(base, Path(self._workspace), peer_env, self._launch_options,
                                                             roots, resumed=requested_vendor_session is not None,
                                                             settings=settings, writable=self._writable,
                                                             **checked_temp)
            if capture is None and settings is not None:
                raise PrespawnError(f"cannot write the {self.runtime_kind} launch settings file")
            if capture is not None:
                instrumented = [*argv[:len(base)], *capture.args, *argv[len(base):]]
                try:
                    check_argv(instrumented)
                except ValueError as e:
                    capture.close()
                    capture = None
                    if settings is not None:
                        raise PrespawnError(san.clean(f"cannot pass the launch settings file: {e}", common.EXCERPT_CHARS)) from e
                else:
                    argv = instrumented
            if self._chain_workspace is not None and (
                str(Path(self._workspace).resolve(strict=True)) != self._chain_workspace
                or not self._spec.enforces_read_only(argv[len(base):])
            ):
                raise PrespawnError("chain workspace or sandbox changed before launch")
            timeout_s = self._timeout_s if continuation is None else continuation.deadline - time.monotonic()
            if timeout_s <= 0:
                raise PrespawnError("the original ask deadline elapsed before continuation")
            self._require_read_dirs(peer_env)
            proc = BoundedProcess(argv, stdin=stdin_payload, cwd=self._workspace,
                                  env=peer_env, timeout_s=timeout_s, max_bytes=self._max_bytes,
                                  silence_timeout_s=self._silence_timeout_s,
                                  on_stdout=None if stream else parser.feed,
                                  on_display=display_callback if self._on_output is not None and not self.workspace_contain_tree else None,
                                  # #1043/#1048/#1049: a stream prompt goes out only after agy's init shows the pinned mode
                                  # and, for resumed/continued turns, the requested session
                                  # and, for read-only turns, the per-ask agent (#1209)
                                  stdin_gate=FirstLineGate(lambda line: ag.init_allows_prompt(
                                      line, expected_session=requested_vendor_session, expected_agent=expected_agent))
                                  if is_ag and stream else None)
            # Publish only after spawn; serialize registration with external cancellation.
            with self._active_lock:
                if external_session_id in self._active:
                    raise PrespawnError("delivery already running for session")
                try:
                    self.workspace_tree_exited = False
                    self.workspace_root_exited = False
                    suspended = publish_launch is not None or scratch is not None or self.workspace_contain_tree
                    if self.workspace_contain_tree:
                        proc.start(suspended=suspended, contain_tree=True)
                    else:
                        proc.start(suspended=suspended)
                except BaseException:
                    proc.cancel_launch()
                    raise
                self._active[external_session_id] = proc
                launched = True
        except SpawnFailure as e:
            self.workspace_tree_exited = None  # the provider was never created
            self.workspace_root_exited = True
            if capture is not None:
                capture.close()
            self._note("prespawn_failure")
            raise PrespawnError(san.clean(f"cannot spawn {self._spec.binary}: {e}", common.EXCERPT_CHARS)) from e
        except WorkerStartFailure as e:
            if capture is not None:
                capture.close()
            assert proc is not None
            self.workspace_root_exited = proc.termination_confirmed is True
            raise RuntimeTargetError(san.clean(f"{self.runtime_kind} {e}", common.EXCERPT_CHARS),
                                     termination_confirmed=proc.termination_confirmed) from e
        except BaseException:
            if capture is not None:
                capture.close()
            raise
        finally:
            if not launched:
                invocation.close()
        # ---- a process exists; only an explicit exec rejection proves the provider never started
        finished = False
        before_release = self.workspace_before_release
        workspace_clean = True
        try:
            try:
                created = process_created(proc.pid)
            except Exception:  # process identity is best-effort evidence after spawn
                created = None
            process: dict[str, object] = dict(provider_pid=proc.pid, provider_created=created,
                                              provider_identity=capture_process_identity(proc.pid))
            if read_only_check is not None:
                # A check can finish during transport setup. The launch state supersedes the earlier metadata.
                process["read_only_check"] = self._read_only_notice(read_only_check)
            if scratch_evidence:
                process["test_scratch"] = scratch_evidence
            if scratch is not None:
                process["ask_scratch"] = scratch.path.name
            if publish_launch is not None:
                if process["provider_identity"] is None and (sys.platform.startswith("linux") or created is None):
                    raise RuntimeTargetError("could not verify the supervised launch process")
            started = ("started", f"{self.runtime_kind}:{proc.pid}:{uuid.uuid4().hex[:8]}", process)
            if suspended:
                prepared = False
                try:
                    if scratch is not None:
                        scratch.track_worker(proc.job_name)
                    if publish_launch is not None:
                        publish_launch({**process, "provider_job": proc.job_name, "deadline_monotonic": proc.deadline,
                                        "limit_seconds": timeout_s})
                    if before_release is not None:
                        proc.prepare_launch()
                        prepared = True
                        yield started
                        before_release()
                    proc.release_launch()
                except LaunchDeadlineExpired:
                    proc.abort()
                    self.workspace_root_exited = proc.termination_confirmed is True
                    finished = True
                    yield ("timeout", self._timeout_s, proc.termination_confirmed,
                           {"kind": "total", "error": f"{self.runtime_kind} timed out after {self._timeout_s} seconds"})
                    return
                except SpawnFailure as e:
                    if prepared:
                        raise RuntimeTargetError(san.clean(f"cannot resume {self._spec.binary}: {e}", common.EXCERPT_CHARS)) from e
                    self.workspace_root_exited = True  # the gate rejected exec
                    self._note("prespawn_failure")
                    raise PrespawnError(san.clean(f"cannot spawn {self._spec.binary}: {e}", common.EXCERPT_CHARS)) from e
                except OSError as e:
                    raise RuntimeTargetError(san.clean(str(e), common.EXCERPT_CHARS)) from e
            if before_release is None:
                yield started
            checkpoint = self._on_timeout_checkpoint
            if self.workspace_activity is not None:
                res = proc.wait(checkpoint=(ASK_CHECKPOINT_SECONDS, checkpoint)
                                if checkpoint is not None and self._timeout_s > ASK_CHECKPOINT_SECONDS else None,
                                on_activity=self.workspace_activity)
            elif checkpoint is not None and self._timeout_s > ASK_CHECKPOINT_SECONDS:
                res = proc.wait(checkpoint=(ASK_CHECKPOINT_SECONDS, checkpoint))
            else:
                res = proc.wait()
            self.workspace_root_exited = res.returncode is not None
            self.workspace_tree_exited = res.tree_exited
            if self.workspace_after_exit is not None:
                workspace_clean = self.workspace_after_exit()
            parser.close()
            finished = True
            if capture is not None:
                capture.finish(parser.parse_session_id())
            if self.on_provider_result is not None:  # after finalization, before the per-ask scratch is removed
                try:
                    self.on_provider_result(res, scratch.path if scratch is not None else None)
                except Exception:  # best-effort observer: it never changes the ask
                    self._note("provider_result_observer_failed")
        finally:
            try:
                proc.cancel_launch()
                if not finished:  # consumer stopped iterating (fenced/closed): never leave an orphan process
                    proc.abort()
                    self.workspace_root_exited |= proc.termination_confirmed is True
                    self._note("aborted", pid=proc.pid, termination_confirmed=proc.termination_confirmed)
                    if capture is not None:
                        capture.close()
            finally:
                with self._active_lock:
                    if self._active.get(external_session_id) is proc:
                        del self._active[external_session_id]
                invocation.close()
        if parser.oversized_count:
            self._note("event_counts", oversized_event_count=parser.oversized_count)
        display_truncated = res.display_truncated or display.truncated
        worker_exit = dict(exit_code=res.returncode, stdout_truncated=res.stdout_truncated or parser.truncated
                           or parser.oversized_count > 0, output_truncated=res.output_truncated or parser.truncated
                           or parser.oversized_count > 0, display_truncated=display_truncated)
        self._note("exited", pid=res.pid, returncode=res.returncode, timed_out=res.timed_out,
                   silence_timed_out=res.silence_timed_out,
                   output_exceeded=res.output_exceeded, output_truncated=res.output_truncated,
                   display_truncated=display_truncated,
                   parser_failed=res.parser_failed or parser.parser_failed,
                   aborted=res.aborted,
                   termination_confirmed=res.termination_confirmed,
                   duration_s=round(res.duration_s, 3))

        # #545: every uncertain or failed end after a background request names it (the request is the evidence)
        background = f" ({self._spec.background_cause})" if parser.background_task and self._spec.background_cause else ""

        def ag_exit_limit() -> dict[str, Any] | None:
            return ag.exit_limit_evidence(res, san, stream=stream) if is_ag else None

        if res.aborted:
            raise RuntimeTargetError(f"{self.runtime_kind} delivery aborted by termination request{background}",
                                     termination_confirmed=res.termination_confirmed, evidence_detail=ag_exit_limit())
        if res.timed_out or res.silence_timed_out:
            trigger = "total" if res.timed_out else "silence"
            limit = self._timeout_s if res.timed_out else self._silence_timeout_s
            cause = (f"{self.runtime_kind} timed out after {limit} seconds{background}" if res.timed_out else
                     f"{self.runtime_kind} produced no stdout/stderr for {limit} seconds{background}")
            detail = {"kind": trigger, "error": cause}
            if background and self._spec.background_cause is not None:
                detail["background_cause"] = self._spec.background_cause
            yield ("timeout", limit, res.termination_confirmed, detail)
            return
        if res.drain_timed_out or not res.stdout_eof or not res.stderr_eof:
            raise RuntimeTargetError(f"{self.runtime_kind} output drain timed out; outcome indeterminate{background}",
                                     termination_confirmed=res.termination_confirmed, evidence_detail=ag_exit_limit())
        if res.termination_confirmed is False:
            raise RuntimeTargetError(f"{self.runtime_kind} process termination is unconfirmed{background}",
                                     termination_confirmed=False, evidence_detail=ag_exit_limit())
        if res.parser_failed or parser.parser_failed:
            raise RuntimeTargetError(f"{self.runtime_kind} parser failed during output drain; outcome indeterminate{background}",
                                     termination_confirmed=res.termination_confirmed, worker_exit=worker_exit,
                                     reason="worker_output_invalid", evidence_detail=ag_exit_limit())
        if not stream and stdin_payload is not None and res.stdin_state != "complete":
            raise RuntimeTargetError(
                f"{self.runtime_kind} stdin write incomplete ({res.stdin_state}, "
                f"{res.stdin_bytes_written}/{len(stdin_payload)}){background}",
                termination_confirmed=res.termination_confirmed, evidence_detail=ag_exit_limit())
        raw_text = res.stdout.decode("utf-8", "replace")
        # #536: a launch the provider refused before any work; #503: a validated ag stream that hit
        # a quota before any tool step. Either is a refusal, not an uncertain run.
        refusal: dict[str, Any] | None = self._spec.refusal_before_work(res, self._model)
        if refusal is None and stream:
            refusal = ag.quota_refusal_before_work(res, san)
        # #1226: a provider limit that ended the turn after tool steps: settled as incomplete with the limit class.
        # A denial continuation's second turn stays on the uncertain path (its bypass evidence spans both turns).
        stopped = (ag.quota_stop_after_work(res, san, writable=self._writable, expected_agent=expected_agent,
                                             expected_session=requested_vendor_session)
                   if refusal is None and stream and continuation is None else None)
        if stopped is not None:
            conversation_id = stopped.pop("conversation_id", None)
            stopped.update(termination_confirmed=res.termination_confirmed, worker_exit=worker_exit)
            if bypass_check:
                stopped.update(_ag_bypass_evidence(res.stdout, conversation_id, agy_version, bypass_baseline, san,
                                                   earlier=earlier))
            self._note("quota_stop_detected", pid=res.pid, returncode=res.returncode, reason=stopped["refusal_reason"],
                       reset_time=stopped["reset_time"], termination_confirmed=res.termination_confirmed)
            yield ("incomplete", stopped)
            return
        stdout_text, stream_validation = raw_text, None
        if refusal is None and stream:
            try:
                stdout_text, stream_validation = ag.stream_stdout(res, san, len(stdin_payload or b""), writable=self._writable,
                                                                  expected_session=requested_vendor_session,
                                                                  expected_agent=expected_agent)
            except RuntimeTargetError as e:
                e.worker_exit = worker_exit
                if res.stdout_truncated:
                    e.reason = "worker_output_truncated"
                raise
        if refusal is None and (not parser.has_tool_calls and not parser.has_success
                and not parser.refusal_evidence_incomplete and parser.oversized_count == 0):
            refusal = parser.refusal_event
            if is_ag:
                refusal = ag.read_only_refusal(res, parser.saw_stdout, self._writable)

        if refusal is not None:
            refusal_payload: dict[str, Any] = {
                "outcome": "NOT_EXECUTED",
                "reason": refusal["reason"],
                "message": refusal.get("message", ""),
                "reset_time": refusal.get("reset_time"),
                "termination_confirmed": res.termination_confirmed,
                "worker_exit": worker_exit,
            }
            if refusal["reason"] in ("quota_exhausted", "usage_limit"):
                refusal_payload["provider_limit"] = refusal.get("provider_limit") or {
                    "reason": refusal["reason"], "reset_time": refusal.get("reset_time"),
                }
            self._note("refusal_detected", pid=res.pid, returncode=res.returncode,
                       reason=refusal["reason"], reset_time=refusal.get("reset_time"),
                       termination_confirmed=res.termination_confirmed)
            yield ("refusal", refusal_payload)
            return

        limit_evidence = ag_exit_limit() if is_ag and not stream else parser.terminal_limit_evidence()
        if limit_evidence and (limit := limit_evidence["provider_limit"]):
            reset = limit["reset_time"]
            if reset and reset != common.provider_text(reset, san, common.TERMINAL_SUMMARY_CHARS):
                limit_evidence["provider_limit"] = {**limit, "reset_time": None}
        if res.returncode != 0:
            excerpt = common.provider_excerpt(self._spec.exit_excerpt_source(res), san)
            cause = self._spec.stop_cause(parser.terminal_error_summary or "") or self._spec.stop_cause(excerpt)
            if parser.terminal_error_summary:
                term_err = common.provider_text(parser.terminal_error_summary, san, common.TERMINAL_SUMMARY_CHARS)
                if term_err and term_err not in excerpt:
                    excerpt = common.provider_text(f"{term_err} | {excerpt}" if excerpt else term_err, san, common.EXCERPT_CHARS)
            raise RuntimeTargetError(f"{self.runtime_kind} exited {res.returncode}{f' ({cause})' if cause else ''}: " + excerpt + background,
                                     termination_confirmed=res.termination_confirmed, worker_exit=worker_exit,
                                     reason="worker_exit_error", evidence_detail=limit_evidence)
        use_incremental_reply = res.stdout_truncated or parser.truncated or parser.oversized_count > 0
        answer_parser = parser
        if not stream and not use_incremental_reply:
            answer_parser = parse_provider_events(self._spec, res.stdout)
        try:
            text = self._spec.parse(stdout_text) if stream else answer_parser.parse()
        except ValueError as e:
            err_msg = str(e)
            if parser.terminal_error_summary:
                term_err = common.provider_text(parser.terminal_error_summary, san, common.TERMINAL_SUMMARY_CHARS)
                cause = self._spec.stop_cause(parser.terminal_error_summary)
                if cause:  # a transport break or a content stop is a precise cause, not unparseable output
                    raise RuntimeTargetError(common.provider_text(f"{self.runtime_kind} stopped: {cause} (provider text: {term_err}){background}",
                                                                  san, common.EXCERPT_CHARS),
                                             termination_confirmed=res.termination_confirmed, worker_exit=worker_exit,
                                             evidence_detail=limit_evidence) from e
                if term_err and term_err not in err_msg:
                    err_msg = f"{err_msg} ({term_err})"
            message = common.provider_text(f"unparseable {self.runtime_kind} output: {err_msg}{background}", san)
            if not stream and (names := answer_parser.unknown_event_types):
                message += common.provider_text(f" (unknown_event_types: {', '.join(names)})", san, None)
            raise RuntimeTargetError(message,
                                     termination_confirmed=res.termination_confirmed, worker_exit=worker_exit,
                                     reason="worker_output_truncated" if worker_exit["stdout_truncated"] else "worker_output_invalid",
                                     evidence_detail=limit_evidence) from e
        if structured:
            # #979: prefer the schema-validated verdict; otherwise keep the reply text for the text parser.
            frame = None if use_incremental_reply else verdict_frame(self._spec.structured_reply(stdout_text, text))
            self._note("structured_verdict", source="structured" if frame is not None else "text")
            text = frame if frame is not None else text
        cleaned_response = self._san.clean(text)
        try:
            cleaned_response.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise RuntimeTargetError("reply contains invalid Unicode", termination_confirmed=res.termination_confirmed,
                                     worker_exit=worker_exit, reason="worker_output_invalid") from exc
        # Stream mode validates its authoritative result in stream_stdout and
        # does not feed the argv/JSONL parser.
        payload: dict[str, Any] = {
            "response": cleaned_response,
            "worker_exit": worker_exit,
            **reply_evidence(terminal=True, answer_loss=not stream and answer_parser.answer_loss),
        }
        if payload["reply_complete"] is False and (issue := answer_parser.reply_issue) is not None:
            payload["reply_issue"] = issue
        if not stream and answer_parser.unknown_event_types:
            payload["unknown_event_types"] = answer_parser.unknown_event_types  # why the reply was withheld (#1154)
        if scratch_evidence:
            payload["test_scratch"] = scratch_evidence
        if rules_evidence:
            payload["execpolicy_rules"] = rules_evidence
        if self._account is not None:
            payload["env_scrubbed"] = list(self.env_scrubbed)
        if not cleaned_response.strip():
            payload["empty_response"] = True
            payload["task_effects"] = "unverified"
        if is_ag:
            denied = (ag.denied_action_names(stdout_text) if stream or not use_incremental_reply else
                      ag.denied_actions_from_result(parser.ag_results[-1] if parser.ag_results else None))
            if denied:
                payload["denied_actions"] = denied
            if payload.get("empty_response") and "command" in denied:
                detail = json.loads(stdout_text).get("ag_command_denial") if stream else None
                payload["ag_command_denial"] = detail or ag.COMMAND_DENIAL_UNKNOWN
        elif is_cc:
            model = answer_parser.cc_answering_model()
            if model is not None and san.clean(model) == model:
                payload["answering_model"] = model
            # Redact first, then cut to 120 chars; surfaced even with reply text so allow-rule mismatches are never silent (#303).
            # The incrementally parsed final result survives stdout truncation (the retained window may have evicted it).
            cc_result = parser.cc_results[-1] if parser.cc_results else None
            cc_denied = [san.clean(d, cc.CC_DENIAL_CHARS) for d in cc.cc_result_denials(cc_result)]
            if cc_denied:
                payload["denied_actions"] = cc_denied
                # #997: `roots` holds every --add-dir and, for a writable ask, the per-ask scratch.
                if outside := cc.cc_denials_outside_roots(cc_result, lambda d: san.clean(d, cc.CC_DENIAL_CHARS),
                                                          str(self._workspace), [str(root) for root in roots]):
                    payload["denied_outside_roots"] = outside
        elif answer_parser.cx_denials:
            payload["denied_actions"] = list(dict.fromkeys(
                common.provider_excerpt(action.encode("utf-8", "replace"), san, 120) for action in answer_parser.cx_denials
            ))
        if res.output_truncated or parser.truncated:
            payload["output_truncated"] = True
        if stream:
            usage = self._spec.parse_usage(stdout_text)
            vendor_session_id = self._spec.parse_session_id(stdout_text)
        else:
            usage = answer_parser.parse_usage()
            vendor_session_id = None if answer_parser.turn_attribution_lost else answer_parser.parse_session_id()
        if requested_vendor_session is not None and vendor_session_id is None:
            raise RuntimeTargetError(f"{self.runtime_kind} could not confirm the requested resume session",
                                     termination_confirmed=res.termination_confirmed)
        if requested_vendor_session is not None and vendor_session_id != requested_vendor_session:
            raise RuntimeTargetError(f"{self.runtime_kind} returned a different session from the requested resume",
                                     termination_confirmed=res.termination_confirmed)
        if (sys.platform == self._spec.command_start_failure_platform and vendor_session_id
                and (cause := answer_parser.sandbox_start_failure())):
            message = CX_SANDBOX_START_MESSAGE.format(cause)
            if self._writable:
                raise RuntimeTargetError(message, reason=CX_SANDBOX_START_FAILED, worker_exit=worker_exit,
                                         termination_confirmed=res.termination_confirmed)
            yield ("incomplete", dict(code=CX_SANDBOX_START_FAILED, message=message, response=cleaned_response[:4096],
                                      worker_exit=worker_exit, termination_confirmed=res.termination_confirmed))
            return
        if parser.oversized_count:
            payload["oversized_event_count"] = parser.oversized_count
        if display_truncated:
            payload["display_truncated"] = True
        if usage is not None:
            payload["usage"] = usage
        from peerhub.extensions.adapters.telemetry import parse_provider_usage
        from peerhub.extensions.usage_normalization import unknown_usage
        payload["provider_telemetry"] = (
            unknown_usage("output_incomplete") if res.stdout_truncated or parser.truncated or answer_parser.turn_attribution_lost
            else parse_provider_usage(self.runtime_kind, stdout_text))
        if stream_validation is not None:  # decision D3 (#369): delivered, but usage is not derived from such a stream
            payload.pop("usage", None)
            payload["provider_telemetry"] = unknown_usage(stream_validation["reason"])
            payload["ag_stream_validation"] = stream_validation
        if vendor_session_id is not None and self.resumable:
            payload["vendor_session"] = {"id": vendor_session_id, "source": self._spec.session_source}
        # Parsed once, reused by a denial continuation. Every ag stream turn is parsed, --sandbox or not (#1209).
        turn_facts = _parse_turn(res.stdout, bool(res.stdout_truncated or parser.truncated)) if is_ag and stream else None
        prior_facts = continuation.bypass_facts if continuation is not None else None
        if bypass_check:
            payload.update(_ag_bypass_evidence(res.stdout, vendor_session_id, agy_version, bypass_baseline, san,
                                               facts=turn_facts, prior=prior_facts, earlier=earlier))
        if is_ag and stream:  # #1209: the Bridge hands this back to the conversation's later asks
            payload[ag_bypass.MEMORY_FIELD] = _turn_memory(turn_facts, prior_facts, continuation is not None,
                                                           payload.get("ag_bypass_check"))
        if (continuation is None and settings_path is not None and decision is not None and vendor_session_id is not None
                and workspace_clean
                and (self.workspace_activity is None or res.tree_exited)
                and payload.get("empty_response") and payload.get("denied_actions")):
            follow_up = _AgContinuation(ag.denial_follow_up(payload), vendor_session_id,
                                        decision, settings_path, proc.deadline, scratch, bypass_baseline,
                                        turn_facts, earlier)
            try:
                with closing(self._deliver_turn(external_session_id, record, [], publish_launch, ask_resources,
                                                is_ag=True, is_cc=False, continuation=follow_up)) as events:
                    for event in events:
                        if event[0] == "terminal":
                            answer = event[1]
                            answer["denied_actions"] = list(dict.fromkeys(payload["denied_actions"] + answer.get("denied_actions", [])))
                            first_detail = payload.get("ag_command_denial")
                            if first_detail and (first_detail != ag.COMMAND_DENIAL_UNKNOWN or "ag_command_denial" not in answer):
                                answer["ag_command_denial"] = first_detail
                            # #1147: a bypass in either turn counts; an unverified check in either turn wins.
                            if (check := ag_bypass.merge(payload.get("ag_bypass_check"), answer.get("ag_bypass_check"))) is not None:
                                answer["ag_bypass_check"] = check
                            if bypassed := list(dict.fromkeys([*payload.get("ag_sandbox_bypass", []),
                                                               *answer.get("ag_sandbox_bypass", [])])):
                                answer["ag_sandbox_bypass"] = bypassed
                            # It is unverified whether resumed ag counters are cumulative.
                            answer.pop("usage", None)
                            answer["provider_telemetry"] = unknown_usage("denial_continuation")
                            yield ("terminal", answer)
                            return
                        if event[0] == "refusal":  # only a proven pre-work refusal reaches this path
                            break
                        yield event
                        if event[0] == "timeout":
                            return
            except PrespawnError as exc:
                if self.workspace_activity is not None:
                    self.workspace_tree_exited = res.tree_exited
                self._note("denial_continuation_not_started", reason=san.clean(str(exc), common.EXCERPT_CHARS))
        yield ("terminal", payload)
