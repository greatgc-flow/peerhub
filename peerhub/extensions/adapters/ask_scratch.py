"""Per-invocation scratch allocation and cleanup after worker exit."""
from __future__ import annotations

import ctypes
import ntpath
import os
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager, suppress
from ctypes import wintypes
from pathlib import Path
from uuid import uuid4

from peerhub._model_config import NATIVE_EXIT_CONFIRMATION_SECONDS, NATIVE_POLL_SECONDS
from peerhub.core.git_program import git_program, run_trusted_git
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
def _pin_entry(path: Path, *, delete: bool = False, share_write: bool = False) -> Generator[tuple[ctypes.CDLL, int]]:
    """Open the entry itself and deny rename/replacement while inspecting its name. `share_write` keeps a folder's
    content writable: without it nothing inside can be renamed."""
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
    # FILE_SHARE_READ (| FILE_SHARE_WRITE), OPEN_EXISTING, BACKUP_SEMANTICS | OPEN_REPARSE_POINT.
    handle = open_entry(str(path), access, 3 if share_write else 1, None, 3, 0x02200000, None)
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


def _checkout_roots(workspace: Path, added: tuple[Path, ...] = ()) -> set[Path]:
    workspace = workspace.resolve(strict=True)
    roots = {workspace}
    checked: set[Path] = set()
    git: str | None = None
    for start in (workspace, Path(__file__).resolve().parent):
        for directory in (start, *start.parents):
            try:
                (directory / ".git").lstat()
            except FileNotFoundError:
                continue
            if directory in checked:
                continue
            checked.add(directory)
            git = git or git_program((workspace, *added))  # #1233: never a git the workspace or an added root holds
            # #1236: with the repository config unable to start a program
            result = run_trusted_git(("-C", str(directory)), "worktree", "list", "--porcelain", "-z", timeout=5,
                                     program=git)
            if result.returncode != 0:
                raise subprocess.CalledProcessError(result.returncode, "git worktree list", result.stdout, result.stderr)
            worktrees = [Path(entry.removeprefix("worktree ")) for entry in
                         result.stdout.decode("utf-8", "surrogateescape").split("\0") if entry.startswith("worktree ")]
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


def _local_windows_drive(anchor: str) -> bool:
    kernel: ctypes.CDLL = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    drive_type = kernel.GetDriveTypeW
    drive_type.argtypes = (wintypes.LPCWSTR,)
    drive_type.restype = wintypes.UINT
    return drive_type(anchor) in (2, 3, 5, 6)  # Removable, fixed, optical, RAM disk.


def _windows_temp_parent() -> Path:
    # tempfile.gettempdir() tests candidate paths by writing a file. Check the
    # drive first so an environment-supplied network path receives no probe.
    kernel: ctypes.CDLL = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    get_temp_path = kernel.GetTempPathW
    get_temp_path.argtypes = (wintypes.DWORD, wintypes.LPWSTR)
    get_temp_path.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    if not 0 < get_temp_path(len(buffer), buffer) < len(buffer):
        raise OSError("cannot read the Windows scratch parent")
    return Path(buffer.value)


def temp_parent_without_probe() -> Path:
    """Select a temp parent without writing a probe file. On POSIX: the `tempfile.gettempdir()` candidates, in its
    order, skipping one that this user cannot write and search (also a read-only mount)."""
    if sys.platform == "win32":
        return _windows_temp_parent()
    candidates = [os.path.abspath(value) for name in ("TMPDIR", "TEMP", "TMP") if (value := os.environ.get(name))]
    candidates += ["/tmp", "/var/tmp", "/usr/tmp"]
    with suppress(OSError):  # the current folder may be gone
        candidates.append(os.getcwd())
    for candidate in candidates:
        if os.path.isdir(candidate) and os.access(candidate, os.W_OK | os.X_OK):
            return Path(candidate)
    raise OSError("no usable absolute temp directory")


def _excluded_identities(checkouts: set[Path], added: tuple[Path, ...], *,
                         windows: bool = False) -> set[tuple[int, ...]]:
    def identity(path: Path) -> tuple[int, ...]:
        info = path.stat()
        return _identity(info) if windows else (info.st_dev, info.st_ino)

    excluded = {identity(root) for root in added}
    for root in checkouts:
        try:
            excluded.add(identity(root))
        except FileNotFoundError:  # A prunable Git worktree.
            continue
    return excluded


def _posix_directory_flags() -> int:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    if not (nofollow and directory and shutil.rmtree.avoids_symlink_attacks):
        raise OSError("safe scratch removal is unavailable")
    return os.O_RDONLY | directory | nofollow


def _pin_posix_parent(pins: ExitStack, parent: Path, excluded_ids: set[tuple[int, ...]]) -> int:
    flags = _posix_directory_flags()
    # Walk from the filesystem root without following links in any component.
    fd: int | None = None
    for component in (*reversed(parent.parents), parent):
        fd = os.open(component.name if fd is not None else component, flags, dir_fd=fd)
        pins.callback(os.close, fd)
        info = os.fstat(fd)
        # rmdir is name-based. Require trusted ownership and entry replacement
        # rules along the path, including sticky directories such as /tmp.
        if (info.st_uid not in (0, getattr(os, "geteuid")())
                or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)):
            raise ValueError("scratch parent permits untrusted entry replacement")
        if (info.st_dev, info.st_ino) in excluded_ids:
            raise ValueError("scratch parent aliases a checkout or an added root")
        try:
            os.stat(".git", dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise ValueError("scratch parent is inside a checkout")
    assert fd is not None
    return fd


def allocate_ask_scratch(
    stack: ExitStack, workspace: Path, roots: tuple[str, ...], note: Callable[..., None], *,
    parent: Path | None = None,
) -> AskScratch:
    if parent is None:
        parent = temp_parent_without_probe()
    if not parent.is_absolute() or ".." in parent.parts:
        raise ValueError("scratch parent must be an absolute directory")
    workspace = workspace.resolve(strict=True)
    added = tuple((workspace / root).resolve(strict=True) for root in roots)
    checkouts = _checkout_roots(workspace, added)
    excluded = (*checkouts, *added)
    parent_fd = None
    with ExitStack() as pins, ExitStack() as child_pin:
        if sys.platform == "win32":
            if parent.anchor.startswith("\\\\") or not _local_windows_drive(parent.anchor) or any(
                ntpath.isreserved(part) for part in parent.parts[1:]
            ):
                raise ValueError("scratch parent must use a local, non-reserved Windows path")
            ancestors: set[tuple[int, int, int]] = set()
            for component in (*reversed(parent.parents), parent):
                pin = pins.enter_context(_pin_entry(component))
                info = _directory_info(component, pin)
                ancestors.add(_identity(info))
            parent = parent.resolve(strict=True)
            if ancestors.intersection(_excluded_identities(checkouts, added, windows=True)):
                raise ValueError("scratch parent aliases a checkout or an added root")
            _outside_workspaces(parent, excluded)
            child = parent / f"peerhub-ask-{uuid4().hex}"
            child.mkdir()  # Inherit the parent's ACL.
            identity = _identity(_directory_info(child, child_pin.enter_context(_pin_entry(child))))
        else:
            parent = parent.resolve(strict=True)
            _outside_workspaces(parent, excluded)
            parent_fd = _pin_posix_parent(pins, parent, _excluded_identities(checkouts, added))
            child = parent / f"peerhub-ask-{uuid4().hex}"
            os.mkdir(child.name, 0o700, dir_fd=parent_fd)
            fd = os.open(child.name, _posix_directory_flags(), dir_fd=parent_fd)
            pins.callback(os.close, fd)
            identity = _identity(os.fstat(fd))
        if not identity[1]:
            raise OSError("scratch filesystem did not supply a stable file ID")
        scratch = AskScratch(child, identity, parent_fd=parent_fd)
        stack.enter_context(pins.pop_all())
        stack.callback(scratch.cleanup, note)
        stack.enter_context(child_pin.pop_all())  # Release the pin before reopening the child for deletion.
        note("scratch_allocated", allocation=child.name)
        return scratch


def allocate_root_scratch(stack: ExitStack, root: Path, note: Callable[..., None]) -> AskScratch:
    """#1301: an exclusive ask's temp folder, directly below its folder (Windows). A plain mkdir inherits the folder's
    ACL; an owner-only `tempfile` folder would be closed to the sandbox."""
    child = root / f"peerhub-ask-{uuid4().hex}"
    child.mkdir()
    with ExitStack() as child_pin:
        identity = _identity(_directory_info(child, child_pin.enter_context(_pin_entry(child))))
        if not identity[1]:
            raise OSError("scratch filesystem did not supply a stable file ID")
        scratch = AskScratch(child, identity)
        stack.callback(scratch.cleanup, note)
        stack.enter_context(child_pin.pop_all())  # Release the pin before reopening the child for deletion.
    note("scratch_allocated", allocation=child.name)
    return scratch


def _remove_posix_scratch(parent_fd: int, name: str, expected: tuple[int, int, int]) -> None:
    fd = os.open(name, _posix_directory_flags(), dir_fd=parent_fd)
    try:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != expected[:2]:
            raise ValueError("scratch allocation was replaced")
        with os.scandir(fd) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.name, dir_fd=fd)
                else:
                    os.unlink(entry.name, dir_fd=fd)
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        if (info.st_dev, info.st_ino) != expected[:2]:
            raise ValueError("scratch allocation was replaced")
        os.rmdir(name, dir_fd=parent_fd)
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
    def __init__(self, path: Path, identity: tuple[int, int, int], *, parent_fd: int | None = None) -> None:
        self.path = path
        self._identity = identity
        self._parent_fd = parent_fd
        self._jobs: list[Job] = []
        self._uncertain = False

    def validate_for_reuse(self) -> None:
        info = self.path.lstat()
        # On POSIX the directory's ctime can change when a worker uses it.
        identity_fields = 3 if sys.platform == "win32" else 2
        if (not stat.S_ISDIR(info.st_mode) or self.path.resolve(strict=True) != self.path
                or _identity(info)[:identity_fields] != self._identity[:identity_fields]):
            raise ValueError("scratch allocation was replaced")

    def track_worker(self, job_name: str | None) -> None:
        # Called before release_launch. Keep a queryable handle even after wait()
        # closes the runtime's handle.
        # A POSIX session is escapable via setsid. Keep the allocation once
        # a worker can use it unless we have a containment primitive.
        if sys.platform != "win32":
            self._uncertain = True
            return
        try:
            job = open_ask_job(job_name) if job_name else None
            if job is None:
                raise OSError("cannot verify scratch worker job")
        except (OSError, ValueError):
            self._uncertain = True
            raise
        self._jobs.append(job)

    def cleanup(self, note: Callable[..., None]) -> None:
        try:
            try:
                worker_may_be_live = self._uncertain
                if not worker_may_be_live and self._jobs:
                    # Windows can signal process exit before the Job Object updates its active count.
                    deadline = time.monotonic() + NATIVE_EXIT_CONFIRMATION_SECONDS
                    while any(job.active() for job in self._jobs):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            worker_may_be_live = True
                            break
                        time.sleep(min(NATIVE_POLL_SECONDS, remaining))
            except OSError:
                worker_may_be_live = True
            if worker_may_be_live:
                note("scratch_retained", allocation=self.path.name, reason="worker_liveness")
                return
            if sys.platform == "win32":
                _remove_scratch_entry(self.path, self._identity)
            elif self._parent_fd is not None:
                _remove_posix_scratch(self._parent_fd, self.path.name, self._identity)
            else:
                raise OSError("scratch parent was not pinned")
        except (OSError, ValueError, RecursionError):
            note("scratch_retained", allocation=self.path.name, reason="identity_or_cleanup")
        else:
            note("scratch_removed", allocation=self.path.name)
        finally:
            for job in self._jobs:
                job.close()
