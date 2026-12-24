"""Read-only input folders for a writable ask (#997, `--read-dir`): the refusals and the key a request keeps.

Which peer, platform and CLI version have the option is one adapter fact, `read_dir_support`. A turn gets two rules of
the peer's own, not a sandbox, so a folder is taken only in a form the rules are known to match."""
from __future__ import annotations

import ctypes
import ntpath
import os
import re
import stat
import sys
from collections.abc import Callable, Iterable
from ctypes import wintypes
from pathlib import Path

from peerhub._model_config import config_home
from peerhub.core.workspace import store_scratch_dir
from peerhub.extensions.adapters.exclusive_root import link_free_entry, on_local_drive

_DRIVE = re.compile(r"[A-Za-z]:[\\/]")
# Only what a live run measured. Rules are gitignore patterns, so other punctuation can match another folder. The set
# holds precomposed Hangul syllables only, so every accepted name is also in composed (NFC) form.
_NAME = re.compile("[A-Za-z0-9\uac00-\ud7a3 ._()&,'-]+")
_MAX_UNITS = 247  # the longest folder path Windows creates without long-path support, in UTF-16 code units


class ReadDirRefusal(ValueError):
    """The ask cannot give the peer this input folder; `reason` is the stable code."""

    code = "read_dir_refused"

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(f"read_dir_refused {reason}: {message}")
        self.reason = reason


def supported(facts: object) -> bool:
    """Whether this peer (its spec or workspace facts) has the option on this platform."""
    support: tuple[str, tuple[int, ...]] | None = getattr(facts, "read_dir_support", None)
    return support is not None and sys.platform == support[0]


def check_options(traits: object | None, *, writable: bool, unsupported: str) -> None:
    """The refusals the ask's own options decide. `traits` is None for an unknown peer, which its own error names;
    `unsupported` says which peers have the option."""
    if traits is not None and not supported(traits):
        raise ReadDirRefusal("unsupported_peer", unsupported)
    if not writable:
        raise ReadDirRefusal("not_writable", "a read-only ask reads other folders with --add-dir DIR")


def request_key(given: Iterable[str | Path]) -> tuple[str, ...]:
    """What a request and its session remember of the given folders. It never touches the disk, so a stored result
    replays after a folder is gone."""
    return tuple(sorted({os.path.normcase(os.path.abspath(folder)) for folder in given}))


def _list(path: Path) -> None:
    with os.scandir(path):
        pass


def _real_path(path: Path) -> str:
    return os.path.realpath(path, strict=True)


def _case_sensitive(folder: Path) -> bool:
    """Whether names in `folder` differ by letter case. OSError when Windows does not say."""
    kernel: ctypes.CDLL = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    failure: Callable[[int], OSError] = getattr(ctypes, "WinError")
    last_error: Callable[[], int] = getattr(ctypes, "get_last_error")
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                       wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    query = kernel.GetFileInformationByHandleEx
    query.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    query.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    # FILE_READ_ATTRIBUTES, every share mode, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS (a folder).
    handle = create(str(folder), 0x80, 0x7, None, 3, 0x02000000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise failure(last_error())
    try:
        flags = wintypes.DWORD()
        if not query(handle, 23, ctypes.byref(flags), ctypes.sizeof(flags)):  # FileCaseSensitiveInfo
            raise failure(last_error())
        return bool(flags.value & 0x1)
    finally:
        close(handle)


def plain_name(name: str) -> bool:
    """Whether a file or folder name has only the measured characters and no special meaning on Windows."""
    return _NAME.fullmatch(name) is not None and not ntpath.isreserved(name)


def _path_refusal(message: str) -> ValueError:
    return ReadDirRefusal("path", message)


def plain_folder(given: str, refusal: Callable[[str], ValueError] = _path_refusal) -> Path:
    """The real path of `given`, or what `refusal` makes of the reason. The text is judged first: nothing on disk is
    touched for a text that fails, or for a drive that is not local."""
    def refuse(why: str) -> ValueError:
        return refusal(f"{given} {why}")

    path = Path(given)
    names = path.parts[1:]
    if (not _DRIVE.match(given) or not names or len(str(path).encode("utf-16-le", "surrogatepass")) // 2 > _MAX_UNITS
            or any(name == ".." or not plain_name(name) for name in names)):
        raise refuse("is not a plain local path")
    if not on_local_drive(path):
        raise refuse("is not on a local drive")
    try:
        entry = link_free_entry(path)
        if entry is not None and stat.S_ISDIR(entry.st_mode):
            _list(path)
    except OSError as exc:
        raise refuse("does not exist or cannot be opened") from exc
    if entry is None:
        raise refuse("has a link or junction in it")
    if not stat.S_ISDIR(entry.st_mode):
        raise refuse("is not a folder")
    try:
        real = _real_path(path)
    except OSError as exc:
        raise refuse("does not exist or cannot be opened") from exc
    if os.path.normcase(real) != os.path.normcase(str(path)):
        raise refuse(f"is another name for {real}")
    try:
        differs = any(_case_sensitive(parent) for parent in path.parents)
    except OSError as exc:  # unknown is refused: the rules ignore letter case
        raise refuse("is below a folder where names differ by letter case") from exc
    if differs:
        raise refuse("is below a folder where names differ by letter case")
    return Path(real)


def peerhub_folders(db: Path) -> tuple[tuple[str, Path], ...]:
    """The folders of the store and of PeerHub's settings."""
    # The scratch folder itself too: it can be a link to somewhere the two above do not cover.
    return (("the store folder", db.parent), ("the store folder", store_scratch_dir(db).parent),
            ("the store folder", store_scratch_dir(db)), ("the PeerHub config folder", config_home()))


def protected_folders(*, workspace: str | Path, add_dirs: Iterable[str | Path], temp_parent: Path, db: Path,
                      settings_home: Path | None) -> tuple[tuple[str, Path], ...]:
    """What an input folder may neither contain nor lie in: wanted edits would be refused, or it holds private data."""
    return (("the workspace", Path(workspace)),
            *(("an --add-dir folder", Path(folder)) for folder in add_dirs),
            ("the temp folder", temp_parent), *peerhub_folders(db),
            *((("the settings folder", settings_home),) if settings_home is not None else ()))


def path_within(path: Path, root: Path) -> bool:
    """True when ``path`` is ``root`` itself or inside it, by filesystem identity (links, case aliases, short names)."""
    resolved = path.resolve()
    if resolved.is_relative_to(root.resolve()):
        return True
    try:
        root_stat = os.stat(root)
    except OSError:
        return False
    for ancestor in (resolved, *resolved.parents):
        try:
            if os.path.samestat(os.stat(ancestor), root_stat):
                return True
        except OSError:
            continue  # a store that does not exist yet: its existing ancestors still decide
    return False


def checked_folders(given: Iterable[str], protected: Iterable[tuple[str, Path]]) -> tuple[Path, ...]:
    """The real paths of the input folders as they are now, or ReadDirRefusal `path` or `overlap`."""
    protected = tuple(protected)
    found: list[Path] = []
    for folder in given:
        real = plain_folder(folder)
        for name, other in protected:
            if path_within(other, real):
                raise ReadDirRefusal("overlap",
                                     f"{folder} contains {name} ({other.resolve()}); name a subfolder without it")
            if path_within(real, other):
                raise ReadDirRefusal("overlap",
                                     f"{folder} is inside {name} ({other.resolve()}); use a folder outside it")
        found.append(real)
    return tuple(dict.fromkeys(found))
