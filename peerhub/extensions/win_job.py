"""Win32 Job Objects for quota probes and supervised asks."""

from __future__ import annotations

import ctypes
import os
import re
import struct
import subprocess
import sys
import time
from contextlib import suppress
from ctypes import wintypes
from typing import Callable

CREATE_SUSPENDED = 0x00000004
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_JOB_TERMINATION_EXIT_CODE = 1


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IoCounters(ctypes.Structure):
    # Windows declares all six IO_COUNTERS fields as ULONGLONG on both architectures.
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _AccountingInformation(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_int64),
        ("TotalKernelTime", ctypes.c_int64),
        ("ThisPeriodTotalUserTime", ctypes.c_int64),
        ("ThisPeriodTotalKernelTime", ctypes.c_int64),
        ("TotalPageFaultCount", wintypes.DWORD),
        ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD),
    ]


class ProbeResumeError(OSError):
    """The probe could not be started safely."""


def resolve_resume_process() -> Callable[[int], None]:
    try:
        resume = getattr(ctypes, "WinDLL")("ntdll").NtResumeProcess
        resume.argtypes = [wintypes.HANDLE]
        resume.restype = ctypes.c_long  # NTSTATUS
    except (AttributeError, OSError) as exc:
        raise ProbeResumeError(f"NtResumeProcess unavailable ({exc})") from exc

    def resume_process(process_handle: int) -> None:
        try:
            status: int = resume(process_handle)
        except (OSError, ctypes.ArgumentError) as exc:
            raise ProbeResumeError(f"NtResumeProcess failed ({exc})") from exc
        if status != 0:
            raise ProbeResumeError(f"NtResumeProcess failed (NTSTATUS 0x{ctypes.c_uint32(status).value:08X})")

    return resume_process


def _last_error(api: str) -> OSError:
    code: int = getattr(ctypes, "get_last_error")()
    return OSError(0, f"{api} failed (WinError {code})", None, code)


def is_ask_job_name(name: str) -> bool:
    return re.fullmatch(r"Local\\PeerHubAsk-[0-9a-f]{32}", name) is not None


def open_ask_job(name: str) -> Job | None:
    if not is_ask_job_name(name):
        raise ValueError("invalid ask Job Object name")
    if sys.platform != "win32":
        return None
    try:
        return Job(name=name)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 2:  # ERROR_FILE_NOT_FOUND
            raise
        return None


class Job:
    """A non-inheritable job assigned to an existing process handle."""

    def __init__(self, process_handle: int | None = None, *, name: str | None = None) -> None:
        kernel: ctypes.CDLL = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
        create = kernel.CreateJobObjectW
        create.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        create.restype = wintypes.HANDLE
        set_info = kernel.SetInformationJobObject
        set_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        set_info.restype = wintypes.BOOL
        assign = kernel.AssignProcessToJobObject
        assign.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        assign.restype = wintypes.BOOL
        self._kernel = kernel
        self._terminate = kernel.TerminateJobObject
        self._terminate.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self._terminate.restype = wintypes.BOOL
        self._close = kernel.CloseHandle
        self._close.argtypes = [wintypes.HANDLE]
        self._close.restype = wintypes.BOOL

        if process_handle is None:
            open_job = kernel.OpenJobObjectW
            open_job.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
            open_job.restype = wintypes.HANDLE
            handle: int | None = open_job(0x000C, False, name)  # JOB_OBJECT_QUERY | JOB_OBJECT_TERMINATE
            if not handle:
                raise _last_error("OpenJobObjectW")
            self._handle = handle
            return
        handle = create(None, name)
        if not handle:
            raise _last_error("CreateJobObjectW")
        self._handle = handle
        try:
            if name is not None:
                if getattr(ctypes, "get_last_error")() == 183:  # ERROR_ALREADY_EXISTS
                    raise _last_error("CreateJobObjectW")
            else:
                limits = _ExtendedLimitInformation()
                limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                if not set_info(handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)):
                    raise _last_error("SetInformationJobObject")
            if not assign(handle, process_handle):
                raise _last_error("AssignProcessToJobObject")
        except BaseException:
            with suppress(Exception):
                self._close(handle)
            raise

    def active(self) -> bool:
        info = _AccountingInformation()
        query = self._kernel.QueryInformationJobObject
        query.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID]
        query.restype = wintypes.BOOL
        if not query(self._handle, 1, ctypes.byref(info), ctypes.sizeof(info), None):
            raise _last_error("QueryInformationJobObject")
        return bool(info.ActiveProcesses)

    def duplicate_into(self, process_handle: int) -> int:
        """Give the launch gate a handle for as long as its provider tree remains."""
        current = self._kernel.GetCurrentProcess
        current.argtypes = []
        current.restype = wintypes.HANDLE
        duplicate = self._kernel.DuplicateHandle
        duplicate.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
                              ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        duplicate.restype = wintypes.BOOL
        target = wintypes.HANDLE()
        if not duplicate(current(), self._handle, process_handle, ctypes.byref(target), 0, False, 2):
            raise _last_error("DuplicateHandle")
        handle = target.value
        if handle is None:
            raise OSError("DuplicateHandle returned an empty job handle")
        return handle

    def contains(self, pid: int) -> bool | None:
        """Whether `pid` is a member of this job; None when the process cannot be queried. Read-only."""
        return _process_in_job(pid, self._handle)

    def terminate(self) -> bool:
        return bool(self._terminate(self._handle, _JOB_TERMINATION_EXIT_CODE))

    def close(self) -> None:
        self._close(self._handle)

    def terminate_and_close(self) -> None:
        try:
            with suppress(Exception):
                self._terminate(self._handle, _JOB_TERMINATION_EXIT_CODE)
        finally:
            with suppress(Exception):
                self._close(self._handle)


def _process_in_job(pid: int, job_handle: int | None) -> bool | None:
    """IsProcessInJob for `pid` (any job when `job_handle` is None); None off Windows or when it cannot be queried."""
    if sys.platform != "win32":
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_process = kernel.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    in_job = kernel.IsProcessInJob
    in_job.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    in_job.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    process = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return None
    try:
        result = wintypes.BOOL()
        return bool(result.value) if in_job(process, job_handle, ctypes.byref(result)) else None
    finally:
        close(process)


def process_in_any_job(pid: int) -> bool | None:
    """Whether `pid` runs inside any Job Object (e.g. a child whose breakaway was refused). Read-only."""
    return _process_in_job(pid, None)


def _job_has_provider_members(handle: int) -> bool:
    """The gate can exit once only it and Windows' console host remain."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    query = kernel.QueryInformationJobObject
    query.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID]
    query.restype = wintypes.BOOL
    open_process = kernel.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    image = kernel.QueryFullProcessImageNameW
    image.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    image.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    system_dir = ctypes.create_unicode_buffer(32768)
    kernel.GetSystemDirectoryW(system_dir, len(system_dir))
    console_host = os.path.normcase(os.path.join(system_dir.value, "conhost.exe"))
    accounting = _AccountingInformation()
    if not query(handle, 1, ctypes.byref(accounting), ctypes.sizeof(accounting), None):
        raise _last_error("QueryInformationJobObject")
    if accounting.ActiveProcesses <= 1:
        return False
    members = ctypes.create_string_buffer(8 + ctypes.sizeof(ctypes.c_size_t) * accounting.ActiveProcesses)
    if not query(handle, 3, members, len(members), None):  # JobObjectBasicProcessIdList
        if ctypes.get_last_error() == 234:  # Job membership grew between the two reads.
            return True
        raise _last_error("QueryInformationJobObject")
    _, count = struct.unpack_from("=II", members.raw)
    for pid in struct.unpack_from(f"@{count}P", members.raw, 8):
        if pid == os.getpid():
            continue
        process = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            return True
        try:
            path = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(path))
            if not image(process, 0, path, ctypes.byref(size)) or os.path.normcase(path.value) != console_host:
                return True
        finally:
            close(process)
    return False


def _run_launch_gate() -> None:
    import msvcrt

    gate, status = (msvcrt.open_osfhandle(int(handle), os.O_BINARY) for handle in sys.argv[1:3])
    for fd in (gate, status):
        os.set_inheritable(fd, False)
    approval = os.read(gate, 32)
    if not approval:
        raise SystemExit(125)
    suspended = approval.startswith(b"s")
    job_handle = int(approval.removeprefix(b"s"))
    try:
        flags = subprocess.CREATE_NO_WINDOW | (CREATE_SUSPENDED if suspended else 0)
        resume = resolve_resume_process() if suspended else None
        child = subprocess.Popen(sys.argv[3:], stdin=0, stdout=1, stderr=2, creationflags=flags)
        if resume is not None:
            try:
                os.write(status, b"ready")
                if os.read(gate, 1) != b"1":
                    raise SystemExit(125)
                resume(int(getattr(child, "_handle")))
            except BaseException:
                child.kill()
                child.wait()
                raise
    except OSError as exc:
        os.write(status, str(exc.strerror or exc).encode("utf-8", "replace")[:1024])
        raise SystemExit(126) from None
    finally:
        os.close(gate)
        os.close(status)
    code = child.wait()
    while _job_has_provider_members(job_handle):
        time.sleep(0.05)
    raise SystemExit(code)


if __name__ == "__main__":
    _run_launch_gate()
