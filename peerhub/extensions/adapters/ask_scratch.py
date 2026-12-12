"""Per-invocation scratch allocation and cleanup after worker exit."""
from __future__ import annotations

import ctypes
import ntpath
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from pathlib import Path
from uuid import uuid4

from peerhub.extensions.win_job import Job, open_ask_job


def _literal_path(path: Path) -> Path:
    # Names created by Windows native APIs can contain trailing dots/spaces.
    # Preserve the directory entry's spelling when opening it for deletion.
    name = str(path)
    if name.startswith("\\\\?\\"):
        return path
    if name.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + name[2:])
    return Path("\\\\?\\" + name)


@contextmanager
def _pin_entry(path: Path, *, delete: bool = False) -> Generator[tuple[ctypes.CDLL, int]]:
    """Open the entry itself and deny rename/replacement while inspecting its name."""
    kernel: ctypes.CDLL = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    open_entry = kernel.CreateFileW
    open_entry.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    open_entry.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    # Metadata-only opens do not participate in Windows share checks.
    access = 0x80 | (0x10000 if delete else 1)  # READ_ATTRIBUTES | DELETE or LIST_DIRECTORY
    # FILE_SHARE_READ, OPEN_EXISTING, BACKUP_SEMANTICS | OPEN_REPARSE_POINT.
    handle = open_entry(str(path), access, 1, None, 3, 0x02200000, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        raise OSError("cannot pin scratch entry")
    try:
        yield kernel, handle
    finally:
        close(handle)


def _entry_attributes(kernel: ctypes.CDLL, handle: int) -> int:
    query = kernel.GetFileInformationByHandleEx
    query.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    query.restype = wintypes.BOOL
    attributes_and_tag = (wintypes.DWORD * 2)()
    if not query(handle, 9, ctypes.byref(attributes_and_tag), ctypes.sizeof(attributes_and_tag)):
        raise OSError("cannot query scratch attributes")  # FileAttributeTagInfo
    return attributes_and_tag[0]


def _real_directory(attributes: int) -> bool:
    return bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY) and not bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _directory_info(path: Path, pin: tuple[ctypes.CDLL, int]) -> os.stat_result:
    if not _real_directory(_entry_attributes(*pin)):
        raise ValueError("scratch path contains a reparse point or non-directory")
    return path.lstat()


def _checkout_roots(workspace: Path) -> set[Path]:
    workspace = workspace.resolve(strict=True)
    roots = {workspace}
    checked: set[Path] = set()
    git_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    for start in (workspace, Path(__file__).resolve().parent):
        for directory in (start, *start.parents):
            try:
                (directory / ".git").lstat()
            except FileNotFoundError:
                continue
            if directory in checked:
                continue
            checked.add(directory)
            result = subprocess.run(
                ["git", "-C", str(directory), "worktree", "list", "--porcelain", "-z"],
                env=git_env, capture_output=True, check=True, timeout=5,
            )
            worktrees = [Path(entry.removeprefix("worktree ")) for entry in
                         result.stdout.decode("utf-8").split("\0") if entry.startswith("worktree ")]
            if not worktrees or any(not tree.is_absolute() for tree in worktrees):
                raise ValueError("cannot verify Git worktree paths")
            roots.add(directory)
            roots.update(tree.resolve() for tree in worktrees)
    return roots


def _identity(info: os.stat_result) -> tuple[int, int, int]:
    return info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", info.st_ctime_ns)


def _outside_workspaces(parent: Path, roots: tuple[Path, ...]) -> None:
    if (any(parent.is_relative_to(root) for root in roots)
            or any(os.path.lexists(directory / ".git") for directory in (parent, *parent.parents))):
        raise ValueError("scratch parent is inside a checkout or an added root")


def allocate_ask_scratch(
    stack: ExitStack, workspace: Path, roots: tuple[str, ...], note: Callable[..., None], *,
    parent: Path | None = None,
) -> AskScratch:
    parent = parent if parent is not None else Path(tempfile.gettempdir())
    if not parent.is_absolute() or ".." in parent.parts:
        raise ValueError("scratch parent must be an absolute directory")
    excluded = (*_checkout_roots(workspace), *map(Path, roots))
    with ExitStack() as pins, ExitStack() as child_pin:
        if sys.platform == "win32":
            if parent.anchor.startswith(("\\\\?\\", "\\\\.\\")) or any(
                ntpath.isreserved(part) for part in parent.parts[1:]
            ):
                raise ValueError("scratch parent uses reserved Windows path syntax")
            ancestors: set[tuple[int, int, int]] = set()
            for component in (*reversed(parent.parents), parent):
                pin = pins.enter_context(_pin_entry(component))
                info = _directory_info(component, pin)
                ancestors.add(_identity(info))
            parent = parent.resolve(strict=True)
            for tree in excluded:
                try:
                    if _identity(tree.stat()) in ancestors:
                        raise ValueError("scratch parent aliases a checkout")
                except FileNotFoundError:  # A prunable worktree has no filesystem identity.
                    continue
            _outside_workspaces(parent, excluded)
            child = parent / f"peerhub-ask-{uuid4().hex}"
            child.mkdir()  # Inherit the parent's ACL.
            identity = _identity(_directory_info(child, child_pin.enter_context(_pin_entry(child))))
        else:
            parent = parent.resolve(strict=True)
            _outside_workspaces(parent, excluded)
            child = Path(tempfile.mkdtemp(prefix="peerhub-ask-", dir=parent))
            identity = _identity(child.lstat())
        if not identity[1]:
            raise OSError("scratch filesystem did not supply a stable file ID")
        scratch = AskScratch(child, identity)
        stack.enter_context(pins.pop_all())
        stack.callback(scratch.cleanup, note)
        stack.enter_context(child_pin.pop_all())  # Release the pin before reopening the child for deletion.
        note("scratch_allocated", allocation=child.name)
        return scratch


def _remove_posix_scratch(path: Path, expected: tuple[int, int, int]) -> None:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    if not (shutil.rmtree.avoids_symlink_attacks and nofollow and directory):
        raise OSError("safe scratch removal is unavailable")
    fd = os.open(path.parent, os.O_RDONLY | directory | nofollow)
    try:
        info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        # POSIX ctime changes when the worker writes to the directory.
        if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != expected[:2]:
            raise ValueError("scratch allocation was replaced")
        shutil.rmtree(path.name, dir_fd=fd)
    finally:
        os.close(fd)


def _remove_scratch_entry(path: Path, expected: tuple[int, int, int] | None = None) -> None:
    # Keep the parent pinned during recursion and dispose of each entry by handle.
    # A junction or symlink is opened and deleted as a leaf.
    path = _literal_path(path)
    with _pin_entry(path, delete=True) as (kernel, handle):
        directory = _real_directory(_entry_attributes(kernel, handle))
        if expected is not None and (not directory or _identity(path.lstat()) != expected):
            raise ValueError("scratch allocation was replaced")
        if directory:
            for entry in path.iterdir():
                _remove_scratch_entry(entry)
        dispose = kernel.SetFileInformationByHandle
        dispose.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
        dispose.restype = wintypes.BOOL
        # FileDispositionInfoEx: DELETE | POSIX_SEMANTICS | IGNORE_READONLY_ATTRIBUTE.
        flags = wintypes.DWORD(0x13)
        if not dispose(handle, 21, ctypes.byref(flags), ctypes.sizeof(flags)):
            raise OSError("cannot dispose of scratch entry")


class AskScratch:
    def __init__(self, path: Path, identity: tuple[int, int, int]) -> None:
        self.path = path
        self._identity = identity
        self._jobs: list[Job] = []
        self._uncertain = False

    def track_worker(self, job_name: str | None) -> None:
        # Called before release_launch. Keep a queryable handle even after wait()
        # closes the runtime's handle.
        self._uncertain = True
        if sys.platform != "win32":
            return
        job = open_ask_job(job_name) if job_name else None
        if job is None:
            raise OSError("cannot verify scratch worker job")
        self._jobs.append(job)
        self._uncertain = False

    def worker_exited(self) -> None:
        if sys.platform != "win32":
            self._uncertain = False

    def cleanup(self, note: Callable[..., None]) -> None:
        try:
            try:
                worker_may_be_live = self._uncertain or any(job.active() for job in self._jobs)
            except OSError:
                worker_may_be_live = True
            if worker_may_be_live:
                note("scratch_retained", allocation=self.path.name, reason="worker_liveness")
                return
            if sys.platform == "win32":
                _remove_scratch_entry(self.path, self._identity)
            else:
                _remove_posix_scratch(self.path, self._identity)
        except (OSError, ValueError, RecursionError):
            note("scratch_retained", allocation=self.path.name, reason="identity_or_cleanup")
        else:
            note("scratch_removed", allocation=self.path.name)
        finally:
            for job in self._jobs:
                job.close()
