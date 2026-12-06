"""Handle-relative Windows storage for single-use batch chain evidence."""
from __future__ import annotations

import ctypes as c
import re
import sys
import uuid
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as w
from pathlib import Path, PureWindowsPath


class ChainAlreadyUsed(ValueError):
    def __init__(self) -> None:
        super().__init__("chain ID already used; inspect saved evidence")


class _UnicodeString(c.Structure):
    _fields_ = [("length", w.USHORT), ("capacity", w.USHORT), ("buffer", w.LPWSTR)]


class _ObjectAttributes(c.Structure):
    _fields_ = [("length", w.ULONG), ("root", w.HANDLE), ("name", c.POINTER(_UnicodeString)),
                ("attributes", w.ULONG), ("descriptor", w.LPVOID), ("qos", w.LPVOID)]


class _IoStatus(c.Structure):
    _fields_ = [("status", w.LPVOID), ("information", c.c_size_t)]


class _FileIdentity(c.Structure):
    _fields_ = [("volume", c.c_uint64), ("file", c.c_ubyte * 16)]


class _FileStandard(c.Structure):
    _fields_ = [("allocation", c.c_int64), ("size", c.c_int64), ("links", w.DWORD),
                ("delete_pending", w.BYTE), ("directory", w.BYTE)]


class _Rename(c.Structure):
    _fields_ = [("replace", w.BOOL), ("root", w.HANDLE), ("length", w.DWORD), ("name", c.c_wchar * 1)]


_DIRECTORY = 0x00000001
_NON_DIRECTORY = 0x00000040
_SYNCHRONOUS = 0x00000020
_OPEN_REPARSE_POINT = 0x00200000
_NO_REPARSE_CASE_INSENSITIVE = 0x00001040
_SHARE_READ_WRITE = 3
_DIR_READ = 0x001000A0  # synchronize, read attributes, traverse
_ADD_FILE = 0x00000002
_ADD_SUBDIRECTORY = 0x00000004
_FILE_WRITE_DELETE = 0x00110002  # synchronize, delete/rename, write data
_OPEN, _CREATE, _OPEN_IF = 1, 2, 3


def _components(path: str) -> tuple[str, tuple[str, ...]]:
    winpath = PureWindowsPath(path)
    parts = winpath.parts[1:]
    if not re.fullmatch(r"[A-Za-z]:\\", winpath.anchor) or not parts or any(
        re.search(r'[<>:"|?*\x00-\x1f]', part) or part.endswith((".", " "))
        or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])",
                        part.partition(".")[0].rstrip())
        for part in parts
    ):
        raise ValueError("unsafe chain store path")
    return winpath.anchor, parts


class _Handles:
    def __init__(self, stack: ExitStack) -> None:
        self.stack = stack
        self.kernel = c.WinDLL("kernel32", use_last_error=True)
        self.nt = c.WinDLL("ntdll")
        self.kernel.CreateFileW.restype = w.HANDLE
        self.nt.NtCreateFile.restype = w.LONG
        self.nt.NtSetInformationFile.restype = w.LONG

    def root(self, anchor: str) -> int:
        drive = c.create_unicode_buffer(1024)
        if (self.kernel.GetDriveTypeW(anchor) not in (2, 3)  # removable or fixed local volume
                or not self.kernel.QueryDosDeviceW(anchor[:2], drive, len(drive))
                or not re.fullmatch(r"\\Device\\HarddiskVolume[0-9]+", drive.value, re.IGNORECASE)):
            raise OSError("cannot establish a local chain storage volume")
        handle = self.kernel.CreateFileW("\\\\?\\" + anchor, _DIR_READ, _SHARE_READ_WRITE, None, 3,
                                         0x02200000, None)  # backup semantics, open reparse point
        if handle in (None, w.HANDLE(-1).value):
            raise c.WinError(c.get_last_error())
        self.stack.callback(self.close, handle)
        opened = c.create_unicode_buffer(1024)
        length = self.kernel.GetFinalPathNameByHandleW(w.HANDLE(handle), opened, len(opened), 2)
        if not 0 < length < len(opened) or opened.value.rstrip("\\").casefold() != drive.value.casefold():
            raise OSError("chain storage drive root does not match its local volume")
        return int(handle)

    def close(self, handle: int) -> None:
        self.kernel.CloseHandle(w.HANDLE(handle))

    def open(self, parent: int, name: str, access: int, mode: int, *, directory: bool = True,
             share: int = _SHARE_READ_WRITE) -> int:
        buffer = c.create_unicode_buffer(name)
        size = len(name.encode("utf-16-le"))
        nt_name = _UnicodeString(size, c.sizeof(buffer), c.cast(buffer, w.LPWSTR))
        attributes = _ObjectAttributes(c.sizeof(_ObjectAttributes), parent, c.pointer(nt_name),
                                       _NO_REPARSE_CASE_INSENSITIVE, None, None)
        handle = w.HANDLE()
        status = self.nt.NtCreateFile(c.byref(handle), access, c.byref(attributes), c.byref(_IoStatus()),
                                      None, 0, share, mode,
                                      (_DIRECTORY if directory else _NON_DIRECTORY) | _SYNCHRONOUS | _OPEN_REPARSE_POINT,
                                      None, 0)
        if status < 0 or handle.value is None:
            raise c.WinError(self.nt.RtlNtStatusToDosError(status))
        return int(handle.value)

    def identity(self, handle: int) -> tuple[int, bytes]:
        tags = (w.DWORD * 2)()
        if not self.kernel.GetFileInformationByHandleEx(w.HANDLE(handle), 9, c.byref(tags), c.sizeof(tags)):
            raise c.WinError(c.get_last_error())
        if tags[0] & 0x400:
            raise OSError("chain storage cannot use a reparse point")
        info = _FileIdentity()
        if not self.kernel.GetFileInformationByHandleEx(w.HANDLE(handle), 18, c.byref(info), c.sizeof(info)):
            raise c.WinError(c.get_last_error())
        return info.volume, bytes(info.file)

    def verify_entry(self, parent: int, name: str, handle: int) -> None:
        entry = self.open(parent, name, _DIR_READ, _OPEN)
        try:
            volume, identity = self.identity(handle)
            if self.identity(entry) != (volume, identity) or self.identity(parent)[0] != volume:
                raise OSError("chain storage directory changed identity")
            self.verify_name(handle, name)
        finally:
            self.close(entry)

    def verify_name(self, handle: int, name: str) -> None:
        buffer = c.create_unicode_buffer(32768)
        size = self.kernel.GetFinalPathNameByHandleW(w.HANDLE(handle), buffer, len(buffer), 2)
        if not 0 < size < len(buffer) or buffer.value.rsplit("\\", 1)[-1].casefold() != name.casefold():
            raise OSError("chain storage cannot use an alternate path name")

    def verify_store(self, parent: int, name: str) -> None:
        try:
            handle = self.open(parent, name, 0x00100080, _OPEN, directory=False)
        except FileNotFoundError:
            return
        self.stack.callback(self.close, handle)
        if self.identity(handle)[0] != self.identity(parent)[0]:
            raise OSError("chain store is on a different volume")
        self.verify_name(handle, name)
        info = _FileStandard()
        if not self.kernel.GetFileInformationByHandleEx(w.HANDLE(handle), 1, c.byref(info), c.sizeof(info)):
            raise c.WinError(c.get_last_error())
        if info.links != 1:
            raise OSError("chain store cannot have multiple hard links")


class ChainEvidence:
    def __init__(self, handles: _Handles, parent: int, name: str, handle: int) -> None:
        self.handles = handles
        self.parent = parent
        self.name = name
        self.handle = handle

    def publish(self, name: str, data: bytes) -> None:
        """Flush a new file, then publish it relative to the held claim without replacing anything."""
        h = self.handles
        h.verify_entry(self.parent, self.name, self.handle)
        temp = h.open(self.handle, f"{uuid.uuid4().hex}.tmp", _FILE_WRITE_DELETE, _CREATE, directory=False, share=0)
        try:
            written = w.DWORD()
            if (not h.kernel.WriteFile(w.HANDLE(temp), data, len(data), c.byref(written), None)
                    or written.value != len(data) or not h.kernel.FlushFileBuffers(w.HANDLE(temp))):
                raise c.WinError(c.get_last_error())
            filename = name.encode("utf-16-le")
            offset = _Rename.name.offset
            buffer = c.create_string_buffer(max(c.sizeof(_Rename), offset + len(filename)))
            header = _Rename.from_buffer(buffer)
            header.root = self.handle
            header.length = len(filename)
            c.memmove(c.addressof(buffer) + offset, filename, len(filename))
            status = h.nt.NtSetInformationFile(w.HANDLE(temp), c.byref(_IoStatus()), buffer, len(buffer), 10)
            if status < 0:
                raise c.WinError(h.nt.RtlNtStatusToDosError(status))
        finally:
            h.close(temp)


@contextmanager
def claim_chain(db: str, digest: str) -> Generator[ChainEvidence]:
    if sys.platform != "win32":
        raise ValueError("batch --chain execution requires Windows")
    # Only relative paths are expanded. Validate names before a resolve could hide aliases or `..`.
    path = PureWindowsPath(db)
    anchor, parts = _components(str(Path.cwd() / db) if not path.anchor else db)
    with ExitStack() as stack:
        h = _Handles(stack)
        parent = h.root(anchor)
        for index, name in enumerate(parts[:-1], 1):
            access = _DIR_READ | (_ADD_SUBDIRECTORY if index == len(parts) - 1 else 0)
            child = h.open(parent, name, access, _OPEN)
            stack.callback(h.close, child)
            h.verify_entry(parent, name, child)
            parent = child
        h.verify_store(parent, parts[-1])
        claims_name = f"{parts[-1]}.chains"
        claims = h.open(parent, claims_name, _DIR_READ | _ADD_SUBDIRECTORY, _OPEN_IF)
        stack.callback(h.close, claims)
        h.verify_entry(parent, claims_name, claims)
        try:
            claim = h.open(claims, digest, _DIR_READ | _ADD_FILE, _CREATE)
        except FileExistsError as exc:
            raise ChainAlreadyUsed() from exc
        stack.callback(h.close, claim)
        yield ChainEvidence(h, claims, digest, claim)
