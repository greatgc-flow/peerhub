"""Windows security helpers for host checks (#1213): private Low-labelled scratch folders, DACL writer checks and the
protected read of a file the owner wrote (also the folder list of `peerhub download`, #987).

Windows only; the functions that read or write access rights raise OSError elsewhere. No admin right or privilege is used: a folder is created with its
security descriptor in one call (no window with an inherited DACL), and a Low label below the caller's own level needs
none.
"""
from __future__ import annotations

import ctypes
import ntpath
import os
import shutil
import stat
import sys
from collections.abc import Callable, Sequence
from ctypes import wintypes
from pathlib import Path

from peerhub.extensions.adapters.exclusive_root import held, link_free_entry, on_local_drive

SYSTEM_SID = "S-1-5-18"
ADMINISTRATORS_SID = "S-1-5-32-544"
TRUSTED_INSTALLER_SID = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
OWNER_RIGHTS_SID = "S-1-3-4"
_OWNER_SI, _DACL_SI, _LABEL_SI = 0x1, 0x4, 0x10
_TOKEN_QUERY, _TOKEN_USER = 0x8, 1
_INHERIT_ONLY_ACE = 0x08
_ACCESS_ALLOWED, _ACCESS_DENIED = 0, 1
# Rights that change a file's content, a folder's entries, or who may do so.
_FILE_WRITE = 0x2 | 0x4 | 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x10000000 | 0x40000000
# Rights on an ancestor folder that can remove, rename or re-own what lies under it.
_ANCESTOR_WRITE = 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x10000000


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]


class _AclSizeInformation(ctypes.Structure):
    _fields_ = [("AceCount", wintypes.DWORD), ("AclBytesInUse", wintypes.DWORD), ("AclBytesFree", wintypes.DWORD)]


def _require_windows() -> None:
    if sys.platform != "win32":
        raise OSError(0, "Windows security descriptors are unavailable on this platform")


def _dlls() -> tuple[ctypes.CDLL, ctypes.CDLL]:
    _require_windows()
    advapi = getattr(ctypes, "WinDLL")("advapi32", use_last_error=True)
    kernel = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    return advapi, kernel


def _error(api: str) -> OSError:
    code: int = getattr(ctypes, "get_last_error")()
    return OSError(0, f"{api} failed (WinError {code})", None, code)


def _sid_text(advapi: ctypes.CDLL, kernel: ctypes.CDLL, sid: int | None) -> str:
    text = ctypes.c_wchar_p()
    if not sid or not advapi.ConvertSidToStringSidW(ctypes.c_void_p(sid), ctypes.byref(text)):
        raise _error("ConvertSidToStringSidW")
    try:
        return text.value or ""
    finally:
        kernel.LocalFree(text)


def account_text(sid: str) -> str:
    """`sid` with the account name this computer knows for it: `S-1-1-0 (Everyone)`; only `sid` when it knows none."""
    advapi, kernel = _dlls()
    advapi.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi.LookupAccountSidW.argtypes = [
        wintypes.LPCWSTR, ctypes.c_void_p, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_int)]
    binary = ctypes.c_void_p()
    if not advapi.ConvertStringSidToSidW(sid, ctypes.byref(binary)):
        return sid
    try:
        name, domain = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
        if not advapi.LookupAccountSidW(None, binary, name, wintypes.DWORD(256), domain, wintypes.DWORD(256), ctypes.c_int()):
            return sid
        return f"{sid} ({domain.value}\\{name.value})" if domain.value else f"{sid} ({name.value})"
    finally:
        kernel.LocalFree(binary)


def current_user_sid() -> str:
    """The token user SID of this process."""
    advapi, kernel = _dlls()
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                           ctypes.POINTER(wintypes.DWORD)]
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        raise _error("OpenProcessToken")
    try:
        size = wintypes.DWORD()
        advapi.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(max(size.value, ctypes.sizeof(_SidAndAttributes)))
        if not advapi.GetTokenInformation(token, _TOKEN_USER, buffer, len(buffer), ctypes.byref(size)):
            raise _error("GetTokenInformation")
        return _sid_text(advapi, kernel, _SidAndAttributes.from_buffer(buffer).Sid)
    finally:
        kernel.CloseHandle(token)


def trusted_sids() -> frozenset[str]:
    """Who may write the user configuration that is read here: this user, SYSTEM, Administrators and TrustedInstaller."""
    return frozenset({current_user_sid(), SYSTEM_SID, ADMINISTRATORS_SID, TRUSTED_INSTALLER_SID})


def private_descriptor_sddl(user_sid: str, *, low: bool) -> str:
    """A protected DACL for the user, SYSTEM and Administrators; with `low`, a Low no-write-up label children inherit."""
    dacl = f"D:P(A;OICI;FA;;;{user_sid})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
    return dacl + ("S:(ML;OICI;NW;;;LW)" if low else "")


def create_private_dir(path: Path, *, low: bool) -> None:
    """Create `path` (its parent must exist) with `private_descriptor_sddl` applied by CreateDirectoryW itself."""
    advapi, kernel = _dlls()
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.ULONG)]
    kernel.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
    kernel.CreateDirectoryW.restype = wintypes.BOOL
    descriptor = ctypes.c_void_p()
    sddl = private_descriptor_sddl(current_user_sid(), low=low)
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), None):
        raise _error("ConvertStringSecurityDescriptorToSecurityDescriptorW")
    try:
        attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor.value, False)
        if not kernel.CreateDirectoryW(str(path), ctypes.byref(attributes)):
            raise _error("CreateDirectoryW")
    finally:
        kernel.LocalFree(descriptor)


def descriptor_sddl(path: Path, *, label: bool = True) -> str:
    """The DACL (and label) of `path` as SDDL, read without following a final link."""
    advapi, _ = _dlls()
    info = _DACL_SI | (_LABEL_SI if label else 0)
    advapi.GetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_wchar_p), ctypes.c_void_p]
    size = wintypes.DWORD()
    advapi.GetFileSecurityW(str(path), info, None, 0, ctypes.byref(size))
    buffer = ctypes.create_string_buffer(max(size.value, 1))
    if not advapi.GetFileSecurityW(str(path), info, buffer, len(buffer), ctypes.byref(size)):
        raise _error("GetFileSecurityW")
    return _descriptor_text(ctypes.cast(buffer, ctypes.c_void_p), info)


def _descriptor_text(descriptor: ctypes.c_void_p, info: int) -> str:
    advapi, kernel = _dlls()
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_wchar_p), ctypes.c_void_p]
    text = ctypes.c_wchar_p()
    if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, info, ctypes.byref(text), None):
        raise _error("ConvertSecurityDescriptorToStringSecurityDescriptorW")
    try:
        return text.value or ""
    finally:
        kernel.LocalFree(text)


def canonical_sddl(sddl: str) -> str:
    """`sddl` as Windows renders it back (SIDs with an alias, such as the built-in Administrator account `LA`, are
    shown by the alias), so it compares equal with a descriptor read from disk."""
    advapi, kernel = _dlls()
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.ULONG)]
    descriptor = ctypes.c_void_p()
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), None):
        raise _error("ConvertStringSecurityDescriptorToSecurityDescriptorW")
    try:
        return _descriptor_text(descriptor, _DACL_SI | _LABEL_SI)
    finally:
        kernel.LocalFree(descriptor)


def is_private_low_dir(path: Path) -> bool:
    return is_private_dir(path, low=True)


def is_private_dir(path: Path, *, low: bool) -> bool:
    """Check the protected private DACL and, for Low scratch, the inherited Low label."""
    try:
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
        text = descriptor_sddl(path, label=low)
        expected = canonical_sddl(private_descriptor_sddl(current_user_sid(), low=low))
    except OSError:
        return False
    return _split_sddl(text) == _split_sddl(expected)


def _split_sddl(text: str) -> tuple[bool, str, str]:
    """(DACL protected, DACL ACEs, label ACEs) of a `D:...S:...` string; other control flags (AI, AR) are ignored."""
    dacl, _, label = text.partition("S:")
    dacl_flags, _, dacl_aces = dacl.removeprefix("D:").partition("(")
    return "P" in dacl_flags, "(" + dacl_aces if dacl_aces else "", label[label.find("("):] if "(" in label else ""


def untrusted_writers(path: Path, *, ancestor: bool = False, trusted: frozenset[str] | None = None) -> list[str]:
    """SIDs other than `trusted` that own `path` or hold an allow ACE with a write right on it (an ancestor folder: a
    right that can delete, rename or re-own its entries). An unknown ACE type or a NULL DACL counts as `*`."""
    advapi, kernel = _dlls()
    trusted = trusted if trusted is not None else trusted_sids()
    advapi.GetNamedSecurityInfoW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD,
                                             ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                                             ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                                             ctypes.POINTER(ctypes.c_void_p)]
    advapi.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi.GetAclInformation.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_int]
    advapi.GetAce.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    owner, dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    code = advapi.GetNamedSecurityInfoW(str(path), 1, _OWNER_SI | _DACL_SI, ctypes.byref(owner), None,
                                        ctypes.byref(dacl), None, ctypes.byref(descriptor))  # SE_FILE_OBJECT
    if code:
        raise OSError(0, f"GetNamedSecurityInfoW failed (WinError {code})", None, code)
    try:
        found: list[str] = []
        owner_sid = _sid_text(advapi, kernel, owner.value)
        if owner_sid not in trusted:
            found.append(owner_sid)
        if not dacl.value:
            return [*found, "*"]
        size = _AclSizeInformation()
        if not advapi.GetAclInformation(dacl, ctypes.byref(size), ctypes.sizeof(size), 2):  # AclSizeInformation
            raise _error("GetAclInformation")
        mask = _ANCESTOR_WRITE if ancestor else _FILE_WRITE
        for index in range(size.AceCount):
            ace = ctypes.c_void_p()
            if not advapi.GetAce(dacl, index, ctypes.byref(ace)):
                raise _error("GetAce")
            address = ace.value or 0
            ace_type, flags = ctypes.c_ubyte.from_address(address).value, ctypes.c_ubyte.from_address(address + 1).value
            if ace_type == _ACCESS_DENIED or flags & _INHERIT_ONLY_ACE:
                continue
            if ace_type != _ACCESS_ALLOWED:
                found.append("*")
                continue
            rights = ctypes.c_uint32.from_address(address + 4).value
            sid = _sid_text(advapi, kernel, address + 8)
            if sid == OWNER_RIGHTS_SID and owner_sid in trusted:
                continue
            if rights & mask and sid not in trusted:
                found.append(sid)
        return list(dict.fromkeys(found))
    finally:
        kernel.LocalFree(descriptor)


def writable_by_others(path: Path, *, folder: bool = False,
                       trusted: frozenset[str] | None = None) -> list[tuple[Path, str]]:
    """`untrusted_writers` for `path`, the folder holding it (unless `folder`: `path` is the folder), and (with the
    ancestor mask) every folder above."""
    trusted = trusted if trusted is not None else trusted_sids()
    holder = path if folder else path.parent
    entries = (holder,) if folder else (path, holder)
    return [(entry, sid) for entry in (*entries, *holder.parents)
            for sid in untrusted_writers(entry, ancestor=entry not in entries, trusted=trusted)]


def has_link_component(path: Path) -> bool:
    """Whether `path` or any folder above it is a symbolic link, junction or other reparse point."""
    try:
        return link_free_entry(path) is None
    except FileNotFoundError:
        return False


def inside(path: Path, roots: Sequence[Path]) -> bool:
    """Whether `path` is one of `roots` or below one; True when that cannot be told."""
    try:
        resolved = Path(os.path.normcase(path.resolve()))
    except OSError:
        return True
    for root in roots:
        try:
            if resolved.is_relative_to(Path(os.path.normcase(root.resolve()))):
                return True
        except OSError:
            return True
    return False


def _open_protected(name: str, flags: int) -> int:
    import _winapi
    import msvcrt

    # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT.
    handle = _winapi.CreateFile(name, 0x80000000, 1, 0, 3, 0x00200000, 0)
    try:
        return msvcrt.open_osfhandle(handle, flags)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise


def read_protected(path: Path, refuse: Callable[[str, str], Exception], writable_roots: Sequence[Path] = (), *,
                   max_bytes: int) -> bytes:
    """Read once from the checked file while it and its folder are pinned against replacement."""
    _require_windows()
    if (not path.is_absolute() or any(part == ".." or ntpath.isreserved(part) for part in path.parts[1:])
            or not on_local_drive(path)):
        raise refuse("unsafe", f"{path} must be an absolute local file path")
    folder = path.parent
    link = f"{path} or a folder above it is a link or junction"
    changed = f"{path} changed while it was opened"
    try:
        parent = link_free_entry(folder)
        if parent is None:
            raise refuse("unsafe", link)
        if not stat.S_ISDIR(parent.st_mode):
            raise refuse("unsafe", f"{folder} is not a folder")
        before = path.lstat()
    except FileNotFoundError:
        raise refuse("missing", f"{path} does not exist") from None
    except OSError as exc:
        raise refuse("unsafe", f"cannot read {path}: {exc}") from None
    try:
        with held(folder):
            entry = link_free_entry(path)
            if entry is None:
                raise refuse("unsafe", link)
            if not os.path.samestat(parent, folder.lstat()) or not os.path.samestat(before, entry):
                raise refuse("unsafe", changed)
            if not stat.S_ISREG(entry.st_mode):
                raise refuse("unsafe", f"{path} is not a regular file")
            with open(path, "rb", opener=_open_protected) as handle:
                opened = os.fstat(handle.fileno())
                current = link_free_entry(path)
                if current is None or not os.path.samestat(entry, opened) or not os.path.samestat(current, opened):
                    raise refuse("unsafe", changed)
                if inside(path, writable_roots):
                    raise refuse("unsafe", f"{path} lies under a writable root of this ask")
                try:
                    writers = writable_by_others(path)
                except OSError as exc:
                    raise refuse("unsafe", f"cannot read the access list of {path}: {exc}") from None
                if writers:
                    by_path: dict[Path, list[str]] = {}
                    for writer_path, sid in writers:
                        by_path.setdefault(writer_path, []).append(sid)
                    details: list[str] = []
                    for writer_path, sids in list(by_path.items())[:3]:
                        accounts = list(dict.fromkeys(sids))
                        shown = ", ".join(account_text(sid) for sid in accounts[:3])
                        if len(accounts) > 3:
                            omitted = len(accounts) - 3
                            shown += f" ({omitted} more account{'s' if omitted != 1 else ''})"
                        details.append(f"{writer_path} is writable by {shown}")
                    if len(by_path) > 3:
                        omitted = len(by_path) - 3
                        details.append(f"{omitted} more path{'s' if omitted != 1 else ''}")
                    raise refuse("writable", f"{'; '.join(details)}; remove that right, or set PEERHUB_CONFIG_HOME "
                                             "to a folder that no other account can change, nor any folder above it")
                data = handle.read(max_bytes + 1)
    except OSError as exc:
        raise refuse("unsafe", f"cannot read {path}: {exc}") from None
    if len(data) > max_bytes:
        raise refuse("invalid", f"{path} is larger than {max_bytes} bytes")
    return data


def remove_tree(path: Path) -> bool:
    """Delete a scratch folder made by `create_private_dir`; links inside are removed, never followed. True when gone."""
    def clear_read_only(function: object, name: str, _exc: object) -> None:
        try:
            os.chmod(name, stat.S_IWRITE)
            if os.path.isdir(name) and not os.path.islink(name):
                os.rmdir(name)
            else:
                os.unlink(name)
        except OSError:
            pass

    if not os.path.lexists(path):
        return True
    shutil.rmtree(path, onexc=clear_read_only)
    return not os.path.lexists(path)
