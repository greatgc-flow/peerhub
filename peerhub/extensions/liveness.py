"""Local process liveness for caller badges and abandoned ask detection."""
from __future__ import annotations

import json
import math
import re
import sys
from contextlib import closing
from typing import Callable, Literal, cast

from peerhub.extensions import caller, process_tree
from peerhub.extensions.win_job import open_ask_job

ProcessInfo = Callable[[int], "float | None"]


def _number(value: object) -> float | None:
    if not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


def _pid(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value < 2**32 else None


def _detail(raw: object) -> dict[str, object]:
    value: object = json.loads(raw) if isinstance(raw, str) else None
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _local(host: object, ns: object, this_host: str | None, this_ns: str | None) -> bool:
    return (isinstance(host, str) and bool(host) and host == (this_host if this_host is not None else caller.host_id())
            and isinstance(ns, str) and bool(ns) and ns == (this_ns if this_ns is not None else caller.pid_namespace()))


def _linux_identity(value: object) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"linux:[0-9a-f-]{36}:[0-9]+", value) else None


def windows_host() -> bool:
    return sys.platform == "win32"


def _this_machine(identity: object) -> re.Match[str] | None:
    """A valid recorded `win:<MachineGuid>:<creation FILETIME>` identity whose MachineGuid is this machine's."""
    match = process_tree.WINDOWS_IDENTITY.fullmatch(identity) if isinstance(identity, str) else None
    return match if match is not None and match.group(1) == process_tree.machine_guid() else None


def windows_owner_alive(pid: int, identity: object) -> bool | None:
    """Judge a claim owner by its recorded `win:<MachineGuid>:<creation FILETIME>` identity.

    Only this machine's own reading counts. A later creation time at the PID proves the owner exited and the PID was
    reused. An unreadable, malformed, foreign or earlier reading stays unknown."""
    match = _this_machine(identity)
    if match is None:
        return None
    if process_tree.process_created(pid) is None:
        return False
    recorded, actual = int(match.group(2)), process_tree.creation_ticks(pid)
    if actual <= 0:
        return None
    return True if actual == recorded else False if actual > recorded else None


def _identity_alive(pid: int, created: float | None, stable: str | None, probe: ProcessInfo, *,
                    reused_is_gone: bool = False) -> bool | None:
    if stable is not None:
        return stable.split(":")[1] == process_tree.boot_id() and process_tree.process_identity(pid) == stable
    if created is None:
        return None
    actual = probe(pid)
    if actual is None:
        return False
    if _number(actual) is None:
        return None
    return True if actual == created else False if reused_is_gone else None


def ask_alive(host: object, ns: object, pid: object, created: object, *, this_host: str | None = None,
              this_ns: str | None = None, process_info: ProcessInfo | None = None,
              stable: object = None) -> bool | None:
    """Report the caller badge's liveness, leaving creation time mismatches unknown."""
    try:
        identity, born = _pid(pid), _number(created)
        if identity is not None and _local(host, ns, this_host, this_ns):
            return _identity_alive(identity, born, _linux_identity(stable), process_info or process_tree.process_created)
    except Exception:
        return None
    return None


PROCESSES_DEAD = "gone, processes dead"
ORPHAN_RUNNING = "orphan running"
TreeVerdict = Literal["active", "empty", "unknown"]


def tree_verdict(active: Callable[[], bool] | None) -> TreeVerdict:
    if active is not None:
        try:
            return "active" if active() else "empty"
        except (OSError, ValueError):
            pass
    return "unknown"


def recorded_job_name(detail: object) -> str | None:
    try:
        name = _detail(detail).get("provider_job")
    except ValueError:
        return None
    return name if isinstance(name, str) else None


def claim_wrapper_alive(caller_detail: object, *, reused_is_gone: bool = False,
                        require_creation: bool = False) -> bool | None:
    """Before invocation only the process holding the claim can dispatch."""
    try:
        detail = _detail(caller_detail)
        pid = _pid(detail.get("ask_pid"))
        created = _number(detail.get("ask_created"))
        if (detail.get("v") == 1 and pid is not None and (not require_creation or created is not None)
                and _local(detail.get("host"), detail.get("ns"), None, None)):
            identity = detail.get("ask_identity")
            if not require_creation and windows_host():
                # Only a valid `win:` identity read on the owner's machine may prove death on Windows. A host label
                # can repeat across machines, so legacy or malformed evidence may still prove the owner alive, never dead.
                if isinstance(identity, str) and process_tree.WINDOWS_IDENTITY.fullmatch(identity):
                    return windows_owner_alive(pid, identity)
                legacy = _identity_alive(pid, created, None, process_tree.process_created)
                return True if legacy is True else None
            stable = None if require_creation else _linux_identity(identity)
            return _identity_alive(pid, created, stable, process_tree.process_created, reused_is_gone=reused_is_gone)
    except Exception:
        pass
    return None


def ask_process_state(caller_detail: object, provider_detail: object, *, this_host: str | None = None,
                      this_ns: str | None = None, process_info: ProcessInfo | None = None, require_parent_exit: bool = True
                      ) -> Literal["alive", "gone, processes dead", "orphan running"] | None:
    """Classify the local lease's recorded processes. None means the evidence is incomplete."""
    try:
        detail = _detail(caller_detail)
        if detail.get("v") != 1 or not _local(detail.get("host"), detail.get("ns"), this_host, this_ns):
            return None
        wrapper = _pid(detail.get("ask_pid"))
        if wrapper is None:
            return None
        probe = process_info or process_tree.process_created
        wrapper_created = _number(detail.get("ask_created"))
        started = _detail(provider_detail)
        if (job_name := started.get("provider_job")) is not None and isinstance(job_name, str):
            if wrapper_created is None:
                return None
            wrapper_alive = _identity_alive(wrapper, wrapper_created, None, probe, reused_is_gone=True)
            if wrapper_alive is not False:
                return "alive" if wrapper_alive is True else None
            job = open_ask_job(job_name)
            if job is None:
                return None
            with closing(job):
                verdict = tree_verdict(job.active)
            return ORPHAN_RUNNING if verdict == "active" else PROCESSES_DEAD if verdict == "empty" else None
        parent = _pid(detail.get("caller_pid", wrapper)) if require_parent_exit else wrapper
        if parent is None:
            return None
        wrapper_alive = _identity_alive(wrapper, wrapper_created, _linux_identity(detail.get("ask_identity")), probe)
        parent_alive = (wrapper_alive if parent == wrapper else
                        _identity_alive(parent, _number(detail.get("caller_created")),
                                        _linux_identity(detail.get("caller_identity")), probe))
        if wrapper_alive is True or parent_alive is True:
            return "alive"
        if wrapper_alive is not False or parent_alive is not False:
            return None
        provider = _pid(started.get("provider_pid"))
        provider_created = _number(started.get("provider_created"))
        provider_identity = _linux_identity(started.get("provider_identity"))
        if provider is None:
            return None
        provider_alive = _identity_alive(provider, provider_created, provider_identity, probe)
        if provider_alive is True:
            return ORPHAN_RUNNING
        if provider_alive is None:
            return None
        descendant = process_tree.provider_descendant(wrapper, wrapper_created, provider, provider_created, provider_identity)
        if descendant is True:
            return ORPHAN_RUNNING
        # A Windows host label can repeat across machines: absent PIDs prove exit only on the owner's own machine.
        local = not windows_host() or _this_machine(detail.get("ask_identity")) is not None
        return PROCESSES_DEAD if descendant is False and local else None
    except Exception:  # inaccessible or invalid process evidence cannot justify release
        return None
