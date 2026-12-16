"""Process identities, descendants, and termination shared by runtime and observation."""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from peerhub._model_config import NATIVE_KILL_SECONDS

if TYPE_CHECKING:
    from psutil import Process

PROCESS_TREE_KILL_TIMEOUT_SECONDS = NATIVE_KILL_SECONDS


def process_created(pid: int) -> float | None:
    """Return the process start time, or None for an absent or exited process."""
    import psutil

    try:
        process = psutil.Process(pid)
        if sys.platform != "win32" and process.status() == psutil.STATUS_ZOMBIE:
            return None
        return float(process.create_time())
    except psutil.NoSuchProcess:
        return None


def boot_id() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()


def process_identity(pid: int, *, include_zombie: bool = False) -> str | None:
    """Linux PID identity independent of wall-clock corrections. Read errors remain errors."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
    except FileNotFoundError:
        import psutil

        if psutil.pid_exists(pid):
            raise PermissionError(f"cannot read process identity for PID {pid}")
        return None
    fields = stat.rsplit(")", 1)[1].split()  # field 3 follows comm, which may contain ')' and spaces
    if not include_zombie and fields[0] in ("Z", "X"):
        return None
    return f"linux:{boot_id()}:{int(fields[19])}"


def capture_process_identity(pid: int) -> str | None:
    if sys.platform.startswith("linux"):
        try:
            return process_identity(pid)
        except (OSError, ValueError, IndexError):
            pass
    return None


def _is_provider(process: Process) -> bool:
    name = Path(process.name()).stem.lower()
    if name in {"codex", "claude", "agy", "ant"} or name.startswith("codex-"):
        return True
    if name in {"node", "bun"}:
        # npm's Windows .cmd launchers can leave a JavaScript CLI behind.
        return any(Path(arg).name.lower() in {"codex.js", "claude.js"}
                   or "claude-code" in {part.lower() for part in Path(arg).parts}
                   for arg in process.cmdline()[1:2])
    return False


def provider_descendant(wrapper: int, wrapper_created: float | None, provider: int | None,
                        provider_created: float | None, provider_identity: str | None = None) -> bool | None:
    """Check surviving launch descendants. A leaderless POSIX session is ambiguous."""
    import psutil

    if sys.platform != "win32":
        if provider is None:
            return None
        if provider_identity is not None:
            if provider_identity.split(":")[1] != boot_id():
                return False
            leader = process_identity(provider, include_zombie=True)
            if leader is not None and leader != provider_identity:
                return False  # the original session cannot outlive reuse of its leader PID
        else:
            leader = None
        for process in psutil.process_iter():
            try:
                if os.getsid(process.pid) == provider and process.status() != psutil.STATUS_ZOMBIE:
                    if leader is None:
                        return None
                    current = process_identity(provider, include_zombie=True)
                    if current is None:
                        return None
                    return current == leader
            except (psutil.NoSuchProcess, ProcessLookupError):
                continue
            except (psutil.AccessDenied, PermissionError):
                return None
        return False

    parents: dict[int, list[psutil.Process]] = {}
    for process in psutil.process_iter():
        try:
            parents.setdefault(process.ppid(), []).append(process)
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            return None

    roots = {wrapper: wrapper_created}
    if provider is not None:
        roots[provider] = provider_created
    seen = set(roots)
    pending = list(roots.items())
    while pending:
        parent, earliest = pending.pop()
        for process in parents.get(parent, ()):
            if process.pid in seen:
                continue
            seen.add(process.pid)
            try:
                born = process.create_time()
                if earliest is None or born < earliest or not process.is_running():
                    continue
                if parent in roots:
                    # A child of a replacement PID belongs to it if born on or after it.
                    replacement = process_created(parent)
                    if replacement is not None and born >= replacement:
                        continue
                if _is_provider(process) and process.status() != psutil.STATUS_ZOMBIE:
                    return True
                pending.append((process.pid, born))
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied:
                return None
    return False


def kill_process_tree(proc: subprocess.Popen[bytes] | subprocess.Popen[str], *,
                      timeout: float = PROCESS_TREE_KILL_TIMEOUT_SECONDS) -> bool:
    """Return whether the OS accepted a whole-tree kill (exit is observed separately)."""
    try:
        if sys.platform == "win32":
            result = subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                                    capture_output=True, timeout=timeout, check=False)
            if result.returncode == 0:
                return True
            proc.kill()  # best-effort cleanup, but cannot claim whole-tree termination
            return False
        os.killpg(proc.pid, signal.SIGKILL)  # callers create a private session/process group
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def snapshot_descendants(pid: int) -> dict[int, float] | None:
    """Capture identities before signalling, including descendants in other sessions."""
    import psutil

    try:
        leader = psutil.Process(pid)
        children = leader.children(recursive=True)
        if not leader.is_running():
            return None
        return {child.pid: child.create_time() for child in children}
    except (OSError, psutil.Error):
        return None


def descendants_stopped(pid: int, observed: dict[int, float] | None) -> bool:
    """Absence must be observed through identity reads and the owned POSIX group."""
    import psutil

    if observed is None:
        return False
    try:
        if any(process_created(child) == created for child, created in observed.items()):
            return False
        if sys.platform != "win32":
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                return True
            return False
        return True
    except (OSError, psutil.Error):
        return False


def creation_ticks(pid: int) -> int:
    """The creation FILETIME of `pid` as one int (Windows), or -1 when it cannot be read or on another platform."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return -1
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if not k32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                return -1
            return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        finally:
            k32.CloseHandle(handle)

    return -1


_MACHINE_GUID: list[str | None] = []
WINDOWS_IDENTITY = re.compile(r"win:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}):([1-9][0-9]{0,18})")


def machine_guid() -> str | None:
    """This Windows installation's MachineGuid (lowercase), or None when it cannot be read or elsewhere."""
    if not _MACHINE_GUID:
        value = None
        if sys.platform == "win32":
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                                    winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                    raw = winreg.QueryValueEx(key, "MachineGuid")[0]
                value = raw.lower() if isinstance(raw, str) else None
            except OSError:
                pass
        _MACHINE_GUID.append(value)
    return _MACHINE_GUID[0]


def windows_identity(pid: int) -> str | None:
    """`win:<MachineGuid>:<creation FILETIME>`: one machine's kernel creation time for `pid`, or None."""
    guid, ticks = machine_guid(), creation_ticks(pid)
    identity = f"win:{guid}:{ticks}" if guid is not None and ticks > 0 else None
    return identity if identity is not None and WINDOWS_IDENTITY.fullmatch(identity) else None


class DeadlineSession:
    """A private POSIX session verified against its recorded leader identity."""

    def __init__(self, pid: int, created: float | None, identity: str | None) -> None:
        self.pid = pid
        self.created = created
        self.identity = identity

    def _leader_matches(self) -> bool:
        if self.identity is not None:
            return process_identity(self.pid, include_zombie=True) == self.identity
        return self.created is not None and process_created(self.pid) == self.created

    def _members(self) -> list[Process]:
        import psutil

        if self.identity is not None and self.identity.split(":")[1] != boot_id():
            return []
        verified = self._leader_matches()
        members: list[Process] = []
        for process in psutil.process_iter(attrs=["pid"]):
            try:
                if getattr(os, "getsid")(process.pid) == self.pid and process.status() != psutil.STATUS_ZOMBIE:
                    members.append(psutil.Process(process.pid))
            except (ProcessLookupError, psutil.NoSuchProcess):
                continue
            except psutil.AccessDenied as exc:
                raise PermissionError("unable to verify process session membership") from exc
        if members and (not verified or not self._leader_matches()):
            raise OSError("the recorded process session cannot be verified")
        return members

    def active(self) -> bool:
        return bool(self._members())

    def terminate(self) -> bool:
        import psutil

        signalled = False
        # Keep the leader until last so that we can validate the session for each signal.
        for process in sorted(self._members(), key=lambda member: member.pid == self.pid):
            try:
                if not self._leader_matches() or getattr(os, "getsid")(process.pid) != self.pid:
                    continue
                if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
                    fd: int = getattr(os, "pidfd_open")(process.pid)
                    try:
                        if process.is_running() and self._leader_matches() and getattr(os, "getsid")(process.pid) == self.pid:
                            getattr(signal, "pidfd_send_signal")(fd, getattr(signal, "SIGKILL"))
                            signalled = True
                    finally:
                        os.close(fd)
                else:
                    process.kill()  # psutil checks PID plus creation time before signalling
                    signalled = True
            except (ProcessLookupError, psutil.NoSuchProcess):
                continue
            except psutil.AccessDenied as exc:
                raise PermissionError("unable to signal verified process") from exc
        return signalled
