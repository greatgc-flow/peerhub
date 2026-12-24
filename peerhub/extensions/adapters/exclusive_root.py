"""One exclusive writable folder for an ask (#1301): which peers enforce it, the static refusals and the hold on the
folder. Provider facts (settings folders, homes, the launch proof) are asked of the spec."""
from __future__ import annotations

import ctypes
import ntpath
import os
import stat
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack
from ctypes import wintypes
from pathlib import Path

import peerhub
from peerhub._model_config import WORKSPACE_SNAPSHOT_SECONDS, config_home
from peerhub.core.peer_kinds import ProviderTraits
from peerhub.core.workspace import store_scratch_dir
from peerhub.extensions.adapters.ask_scratch import (
    AskScratch, _literal_path, _local_windows_drive, _pin_entry,  # pyright: ignore[reportPrivateUsage]
    allocate_root_scratch, temp_parent_without_probe,
)
from peerhub.extensions.adapters.common import ProviderSpec

# Internal per-delivery launch option, never configured: the turn takes the exclusive settings.
OPTION = "exclusive_writable_root"
_TEMP_NAMES = ("PEERHUB_TEST_SCRATCH", "TEMP", "TMP", "TMPDIR")


class ExclusiveRootRefusal(ValueError):
    """The ask cannot promise that writes stay in the folder; `reason` is the stable code."""

    code = "exclusive_root_refused"

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(f"exclusive_root_refused {reason}: {message}")
        self.reason = reason


def supported(traits: ProviderTraits | None) -> bool:
    """Whether this peer enforces the option on this platform."""
    return traits is not None and sys.platform in traits.exclusive_root_platforms


def same_folder(workspace: str | Path, root: str | Path) -> bool:
    """Whether `-w` names the exclusive folder, in any spelling; the ask then uses `root` as its workspace."""
    return Path(workspace).resolve() == Path(root).resolve()


def check_options(traits: ProviderTraits | None, root: str | Path, *, workspace: str | Path | None, writable: bool,
                  add_dirs: Sequence[str | Path], expect_paths: Sequence[str], host_check: str | None) -> None:
    """The refusals the ask's own options decide. `traits` is None for an unknown peer, which its own error names."""
    if traits is not None and not supported(traits):
        raise ExclusiveRootRefusal("unsupported_peer", "this peer cannot enforce one writable folder on this platform")
    if not writable:
        raise ExclusiveRootRefusal("not_writable", "--exclusive-writable-root needs --writable")
    if workspace is not None and not same_folder(workspace, root):
        raise ExclusiveRootRefusal("workspace_differs", "-w must be omitted or name the same folder")
    if add_dirs:
        raise ExclusiveRootRefusal("add_dir", "--add-dir would add a second folder")
    if expect_paths or host_check is not None:
        raise ExclusiveRootRefusal("checks_unavailable", "--expect-paths and --host-check need a Git worktree at the workspace")


def _volume_has_acls(anchor: str) -> bool:
    kernel: ctypes.CDLL = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    query = kernel.GetVolumeInformationW
    query.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID,
                      ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD)
    query.restype = wintypes.BOOL
    flags = wintypes.DWORD()
    return bool(query(anchor, None, 0, None, None, ctypes.byref(flags), None, 0)) and bool(flags.value & 0x8)


def _reparse(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def on_local_drive(path: Path) -> bool:
    return not path.anchor.startswith("\\\\") and _local_windows_drive(path.anchor)


def link_free_entry(path: Path) -> os.stat_result | None:
    """The entry of `path`, or None when a link or junction is in any component. OSError: one cannot be read.
    Nothing is read below the first link: a junction can lead to a network share."""
    for component in reversed(path.parents):
        if _reparse(component.lstat()):
            return None
    entry = path.lstat()
    return None if _reparse(entry) else entry


def in_git_checkout(folder: Path) -> bool:
    """Whether `folder` is the top of a Git checkout or inside one."""
    return any(os.path.lexists(directory / ".git") for directory in (folder, *folder.parents))


def _usable_folder(root: str) -> Path:
    def refuse(why: str) -> ExclusiveRootRefusal:
        return ExclusiveRootRefusal("path", f"{root} {why}")

    path = Path(root)
    if not path.is_absolute() or ".." in path.parts or any(ntpath.isreserved(part) for part in path.parts[1:]):
        raise refuse("is not a plain absolute path")
    if not on_local_drive(path):
        raise refuse("is not on a local drive")
    try:
        entry = link_free_entry(path)
    except OSError as exc:
        raise refuse("does not exist or cannot be read") from exc
    if entry is None:
        raise refuse("has a link or junction in it")
    if not stat.S_ISDIR(entry.st_mode):
        raise refuse("is not a folder")
    path = path.resolve()
    if path == Path(path.anchor):
        raise refuse("is a drive root")
    if not _volume_has_acls(path.anchor):
        raise refuse("is on a volume without access control lists")
    if temp_parent_without_probe().resolve().is_relative_to(path):
        raise refuse("is or contains the temp folder")
    return path


def _program_folders(program: Sequence[str]) -> Iterator[Path]:
    for item in program:
        path = Path(item)
        if not path.is_absolute():  # it would be looked up again at launch, possibly in the folder itself
            raise ExclusiveRootRefusal("protected_path", f"the peer program path {item} is not absolute")
        if path.suffix.lower() in (".cmd", ".bat"):  # it looks up its own program by bare name, also in the folder
            raise ExclusiveRootRefusal("protected_path", f"{item} is a script that starts another program; install "
                                       "Codex with npm so PeerHub can start that program itself")
        if path.is_file():
            path = path.resolve()
            # An npm script runs from its package's bin folder; the whole package is the program.
            yield path.parent.parent if path.suffix == ".js" and path.parent.name == "bin" else path.parent


def _gone(path: str) -> bool:
    """The second look at an entry that was not found: only a name its folder no longer lists is gone."""
    parent, name = os.path.split(path)
    try:
        with os.scandir(parent) as entries:
            return all(entry.name != name for entry in entries)
    except FileNotFoundError:
        return _gone(parent)


def _scan(folder: Path) -> None:
    """Refuse a file that has more names than the walk finds below `folder`: its other name is outside."""
    deadline = time.monotonic() + WORKSPACE_SNAPSHOT_SECONDS
    linked: dict[tuple[int, int], tuple[int, list[str]]] = {}
    # The literal spelling: without it Win32 loses long paths and trailing dots and spaces.
    pending = [str(_literal_path(folder))]
    try:
        while pending:
            current = pending.pop()
            try:
                with os.scandir(current) as entries:
                    paths = sorted(entry.path for entry in entries)
            except FileNotFoundError:
                if _gone(current):
                    continue
                raise
            for path in paths:
                if time.monotonic() > deadline:
                    raise ExclusiveRootRefusal("scan", f"looking for hard links in {folder} takes more than "
                                                       f"{WORKSPACE_SNAPSHOT_SECONDS:g} seconds")
                try:
                    info = os.lstat(path)  # scandir reports no link count on Windows
                except FileNotFoundError:
                    if _gone(path):
                        continue
                    raise
                if stat.S_ISDIR(info.st_mode):
                    if not _reparse(info):
                        pending.append(path)
                elif not stat.S_ISLNK(info.st_mode):
                    if info.st_nlink < 1:  # Windows reports no links for a file it could not open
                        raise ExclusiveRootRefusal("scan", f"cannot open {path} to count its links")
                    if info.st_nlink > 1:
                        linked.setdefault((info.st_dev, info.st_ino), (info.st_nlink, []))[1].append(path)
    except OSError as exc:
        raise ExclusiveRootRefusal("scan", f"cannot walk {folder}: {exc}") from exc
    for links, names in linked.values():
        if links > len(names):
            raise ExclusiveRootRefusal("hard_link", f"{names[0].removeprefix(chr(92) * 2 + '?' + chr(92))} is also a file outside {folder} (a hard link)")


def check(root: str, *, spec: ProviderSpec, env: Mapping[str, str], db: Path, program: Sequence[str]) -> None:
    """The refusals the host decides: the environment the peer gets, the folder and what lies in and around it."""
    if spec.exclusive_root_rules_kept(env):
        raise ExclusiveRootRefusal("keep_rules", "kept allow rules would run commands outside the sandbox")
    folder = _usable_folder(root)
    if in_git_checkout(folder):
        raise ExclusiveRootRefusal("git", f"{root} is inside a Git checkout or is the top of one")
    protected: tuple[tuple[str, Path], ...] = (
        ("the store folder", db.parent), ("the store folder", store_scratch_dir(db).parent),
        ("the PeerHub config folder", config_home()), ("the PeerHub package", Path(peerhub.__file__).parent),
        *(("PeerHub's Python", Path(path)) for path in (sys.prefix, sys.base_prefix, Path(sys.executable).parent)),
        *(("the peer's home", path) for path in spec.exclusive_root_homes(env, folder)),
        *(("the peer program", path) for path in _program_folders(program)),
    )
    for name, path in protected:
        other = path.resolve()
        if other.is_relative_to(folder) or folder.is_relative_to(other):
            raise ExclusiveRootRefusal("protected_path", f"{root} contains or is inside {name} ({other})")
    for name in (".peerhub", *spec.exclusive_root_settings):
        if os.path.lexists(folder / name):
            raise ExclusiveRootRefusal("local_settings", f"{folder / name} exists and a turn could change the next one")
    for path in spec.exclusive_root_system_config(env):
        if os.path.lexists(path):
            raise ExclusiveRootRefusal("system_config", f"{path} exists and its effect was not measured")
    _scan(folder)


def held(root: Path) -> AbstractContextManager[object]:
    """Keep `root` from being renamed, removed or replaced by a link while its content stays writable."""
    return _pin_entry(root, share_write=True)


def prepare(stack: ExitStack, root: str, *, spec: ProviderSpec, env: dict[str, str], db: Path,
            program: Sequence[str], note: Callable[..., None]) -> AskScratch:
    """At delivery: hold the folder so it cannot be swapped, run the refusals again, make the ask's temp folder in it
    and point the peer's temp variables there."""
    if not supported(spec):
        raise ExclusiveRootRefusal("unsupported_peer", "this peer cannot enforce one writable folder on this platform")
    try:
        stack.enter_context(held(Path(root)))
    except OSError as exc:
        raise ExclusiveRootRefusal("path", f"cannot open {root}") from exc
    check(root, spec=spec, env=env, db=db, program=program)
    try:
        scratch = allocate_root_scratch(stack, Path(root).resolve(), note)
    except (OSError, ValueError) as exc:
        raise ExclusiveRootRefusal("path", f"cannot make the temp folder in {root}") from exc
    for name in [name for name in env if name.upper() in (*_TEMP_NAMES, "PEERHUB_TEST_SCRATCH_PARENT")]:
        del env[name]
    env.update(dict.fromkeys(_TEMP_NAMES, str(scratch.path)))
    return scratch
