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


LOW_INTEGRITY_SID = "S-1-16-4096"
_TOKEN_QUERY, _TOKEN_DUPLICATE, _TOKEN_ASSIGN_PRIMARY, _TOKEN_ADJUST_DEFAULT = 0x0008, 0x0002, 0x0001, 0x0080
_TOKEN_INTEGRITY_LEVEL = 25
_SE_GROUP_INTEGRITY = 0x20
_EXTENDED_STARTUPINFO_PRESENT, _CREATE_UNICODE_ENVIRONMENT, _CREATE_NO_WINDOW = 0x00080000, 0x00000400, 0x08000000
_STARTF_USESTDHANDLES = 0x00000100
_PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class _StartupInfo(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]


class _StartupInfoEx(ctypes.Structure):
    _fields_ = [("StartupInfo", _StartupInfo), ("lpAttributeList", ctypes.c_void_p)]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


def token_integrity_sid(token: int) -> str:
    """The mandatory integrity SID (`S-1-16-...`) of an open token handle with TOKEN_QUERY access."""
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    info = advapi.GetTokenInformation
    info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    info.restype = wintypes.BOOL
    to_text = advapi.ConvertSidToStringSidW
    to_text.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    to_text.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    size = wintypes.DWORD()
    info(token, _TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size))
    buffer = ctypes.create_string_buffer(max(size.value, ctypes.sizeof(_SidAndAttributes)))
    if not info(token, _TOKEN_INTEGRITY_LEVEL, buffer, len(buffer), ctypes.byref(size)):
        raise _last_error("GetTokenInformation")
    text = ctypes.c_wchar_p()
    if not to_text(_SidAndAttributes.from_buffer(buffer).Sid, ctypes.byref(text)):
        raise _last_error("ConvertSidToStringSidW")
    try:
        return text.value or ""
    finally:
        kernel.LocalFree(text)


def process_integrity_sid(process_handle: int) -> str:
    """The integrity SID of a process handle opened with PROCESS_QUERY_LIMITED_INFORMATION."""
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_token = advapi.OpenProcessToken
    open_token.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    open_token.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    token = wintypes.HANDLE()
    if not open_token(process_handle, _TOKEN_QUERY, ctypes.byref(token)):
        raise _last_error("OpenProcessToken")
    try:
        return token_integrity_sid(token.value or 0)
    finally:
        kernel.CloseHandle(token)


class LowIntegrityChild:
    """#1213: a suspended child created by CreateProcessAsUserW from a duplicate of this process's token lowered to Low
    mandatory integrity. It inherits only the three standard handles (PROC_THREAD_ATTRIBUTE_HANDLE_LIST) and the
    caller's Job membership; the caller resumes it only after `integrity` confirmed the child's own token."""

    def __init__(self, argv: list[str]) -> None:
        if not argv or not os.path.isabs(argv[0]):
            raise OSError(0, "a Low-integrity launch needs an absolute program path")
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel = kernel
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel.GetStdHandle.restype = wintypes.HANDLE
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                                             ctypes.POINTER(ctypes.c_size_t)]
        kernel.InitializeProcThreadAttributeList.restype = wintypes.BOOL
        kernel.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                                     ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
        kernel.UpdateProcThreadAttribute.restype = wintypes.BOOL
        kernel.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
        kernel.ResumeThread.argtypes = [wintypes.HANDLE]
        kernel.ResumeThread.restype = wintypes.DWORD
        kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        advapi.DuplicateTokenEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                            ctypes.POINTER(wintypes.HANDLE)]
        advapi.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        advapi.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
        advapi.GetLengthSid.argtypes = [ctypes.c_void_p]
        advapi.GetLengthSid.restype = wintypes.DWORD
        advapi.CreateProcessAsUserW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p,
                                                ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p,
                                                wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p]
        self.process = self._thread = 0
        source = wintypes.HANDLE()
        access = _TOKEN_DUPLICATE | _TOKEN_QUERY | _TOKEN_ASSIGN_PRIMARY | _TOKEN_ADJUST_DEFAULT
        if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), access, ctypes.byref(source)):
            raise _last_error("OpenProcessToken")
        token = wintypes.HANDLE()
        try:
            if not advapi.DuplicateTokenEx(source, access, None, 2, 1, ctypes.byref(token)):  # impersonation, primary
                raise _last_error("DuplicateTokenEx")
        finally:
            kernel.CloseHandle(source)
        attributes = None
        try:
            sid = ctypes.c_void_p()
            if not advapi.ConvertStringSidToSidW(LOW_INTEGRITY_SID, ctypes.byref(sid)):
                raise _last_error("ConvertStringSidToSidW")
            try:
                label = _SidAndAttributes(sid.value, _SE_GROUP_INTEGRITY)
                if not advapi.SetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, ctypes.byref(label),
                                                  ctypes.sizeof(label) + advapi.GetLengthSid(sid)):
                    raise _last_error("SetTokenInformation")
            finally:
                kernel.LocalFree(sid)
            # STD_INPUT_HANDLE, STD_OUTPUT_HANDLE, STD_ERROR_HANDLE: the gate's pipes from PeerHub.
            std_in, std_out, std_err = (kernel.GetStdHandle(std & 0xFFFFFFFF) or 0 for std in (-10, -11, -12))
            handles = list(dict.fromkeys(h for h in (std_in, std_out, std_err) if h and h != ctypes.c_void_p(-1).value))
            for value in handles:
                os.set_handle_inheritable(value, True)
            size = ctypes.c_size_t()
            kernel.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
            attributes = ctypes.create_string_buffer(size.value)
            if not kernel.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)):
                raise _last_error("InitializeProcThreadAttributeList")
            handle_array = (wintypes.HANDLE * max(1, len(handles)))(*handles)
            if handles and not kernel.UpdateProcThreadAttribute(attributes, 0, _PROC_THREAD_ATTRIBUTE_HANDLE_LIST, handle_array,
                                                                ctypes.sizeof(wintypes.HANDLE) * len(handles), None, None):
                raise _last_error("UpdateProcThreadAttribute")
            startup = _StartupInfoEx()
            startup.StartupInfo.cb = ctypes.sizeof(_StartupInfoEx)
            startup.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
            startup.StartupInfo.hStdInput, startup.StartupInfo.hStdOutput, startup.StartupInfo.hStdError = std_in, std_out, std_err
            startup.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
            entries = sorted(((name, value) for name, value in os.environ.items() if name and "=" not in name),
                             key=lambda item: item[0].upper())
            environment = ctypes.create_unicode_buffer("".join(f"{name}={value}\0" for name, value in entries) + "\0")
            command = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
            info = _ProcessInformation()
            flags = CREATE_SUSPENDED | _CREATE_NO_WINDOW | _CREATE_UNICODE_ENVIRONMENT | _EXTENDED_STARTUPINFO_PRESENT
            if not advapi.CreateProcessAsUserW(token, argv[0], command, None, None, bool(handles), flags, environment,
                                               os.getcwd(), ctypes.byref(startup), ctypes.byref(info)):
                raise _last_error("CreateProcessAsUserW")
            self.process, self._thread = info.hProcess or 0, info.hThread or 0
        finally:
            if attributes is not None:
                kernel.DeleteProcThreadAttributeList(attributes)
            kernel.CloseHandle(token)

    def integrity(self) -> str:
        """The integrity SID read from the child's own token (not from the request)."""
        return process_integrity_sid(self.process)

    def resume(self) -> None:
        if self._kernel.ResumeThread(self._thread) == 0xFFFFFFFF:
            raise _last_error("ResumeThread")

    def kill(self) -> None:
        self._kernel.TerminateProcess(self.process, _JOB_TERMINATION_EXIT_CODE)

    def wait(self) -> int:
        self._kernel.WaitForSingleObject(self.process, 0xFFFFFFFF)
        code = wintypes.DWORD()
        if not self._kernel.GetExitCodeProcess(self.process, ctypes.byref(code)):
            raise _last_error("GetExitCodeProcess")
        return code.value

    def close(self) -> None:
        for handle in (self._thread, self.process):
            if handle:
                self._kernel.CloseHandle(handle)
        self.process = self._thread = 0


def _run_launch_gate() -> None:
    import msvcrt

    gate, status, exit_fd = (msvcrt.open_osfhandle(int(handle), os.O_BINARY) for handle in sys.argv[1:4])
    for fd in (gate, status, exit_fd):
        os.set_inheritable(fd, False)
    with os.fdopen(exit_fd, "wb", buffering=0) as child_exit:
        approval = os.read(gate, 32)
        if not approval:
            raise SystemExit(125)
        job_handle = int(approval[1:] if approval.startswith((b"l", b"s")) else approval)
        argv = sys.argv[4:]
        if approval.startswith(b"l"):  # #1213: suspended at Low integrity
            code = _run_low_integrity(argv, gate, status)
        else:
            code = _run_provider(argv, gate, status, suspended=approval.startswith(b"s"))
        try:
            child_exit.write(b"x")
        except OSError:
            pass  # Keep supervising the job if PeerHub closed its reader.
    while _job_has_provider_members(job_handle):
        time.sleep(0.05)
    raise SystemExit(code)


def _run_provider(argv: list[str], gate: int, status: int, *, suspended: bool) -> int:
    try:
        flags = subprocess.CREATE_NO_WINDOW | (CREATE_SUSPENDED if suspended else 0)
        resume = resolve_resume_process() if suspended else None
        child = subprocess.Popen(argv, stdin=0, stdout=1, stderr=2, creationflags=flags)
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
    return child.wait()


def _run_low_integrity(argv: list[str], gate: int, status: int) -> int:
    """Create the child suspended at Low integrity, report `ready low` only after its own token says Low, and resume it
    on the second approval. Any other answer or failure kills the child before it ran."""
    child: LowIntegrityChild | None = None
    try:
        try:
            child = LowIntegrityChild(argv)
            observed = child.integrity()
            if observed != LOW_INTEGRITY_SID:
                raise OSError(0, f"the child token reports integrity {observed}, not Low")
            os.write(status, b"ready low")
            if os.read(gate, 1) != b"1":
                raise SystemExit(125)
            child.resume()
        except BaseException:
            if child is not None:
                child.kill()
                child.wait()
                child.close()
            raise
    except OSError as exc:
        os.write(status, str(exc.strerror or exc).encode("utf-8", "replace")[:1024])
        raise SystemExit(126) from None
    finally:
        os.close(gate)
        os.close(status)
    try:
        return child.wait()
    finally:
        child.close()


if __name__ == "__main__":
    _run_launch_gate()
