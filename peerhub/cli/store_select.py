"""Which database file a CLI call uses, and why.

Order: explicit --db > PEERHUB_DB (when allowed) > a discovered workspace store > the default path.
Discovery looks for `.peerhub/core.db` in the current directory, then every parent.
On a miss, Git's main worktree and its parents are searched (workspace_root:
main root only). An implicit default is only a diagnostic path; CLI store
consumers must refuse to create it.
"""

from __future__ import annotations

import os
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from peerhub._worktree import main_worktree_from_files
from peerhub.core.git_program import git_program, run_trusted_git

DEFAULT_DB_PATH = ".peerhub/core.db"


def find_legacy_store(cwd: Path | None = None) -> Path | None:
    """Detect an existing legacy store under <cwd>/peerhub if present."""
    base = (cwd or Path.cwd()).resolve()
    for candidate in (
        base / "peerhub" / "core.db",
        base / "peerhub" / DEFAULT_DB_PATH,
    ):
        if candidate.is_file():
            return candidate.resolve()
    return None


def report_missing_store(
    path: str | Path,
    *,
    json_output: bool = False,
    cwd: Path | None = None,
    selected: bool | None = None,
    source: str | None = None,
) -> bool:
    """Refuse absent stores before opening storage or invoking any provider."""
    if Path(path).is_file():
        return False
    path = Path(path).resolve()
    message = f"database not found: {path}"
    is_selected = selected if selected is not None else (path != Path(DEFAULT_DB_PATH).resolve())
    resolved_source = source or ("explicit" if is_selected else "default")
    hint = ('run from the main checkout or select the intended store with --db PATH / PEERHUB_DB; '
            f'to create a store: peerhub --db "{path}" peer register --peer local --name local')
    legacy = find_legacy_store(cwd) if not is_selected else None
    legacy_note = (f'; Ignored legacy store: {legacy} (no longer auto-discovered). Use --db "{legacy}" to keep using it; stores of other schema versions are refused as usual.' if legacy else "")
    print(f"[store_missing] UNAVAILABLE: {message} (source: {resolved_source}){legacy_note}; next: {hint}", file=sys.stderr)
    if json_output:
        print(json.dumps({"status": "UNAVAILABLE", "error": message}, ensure_ascii=True))
    return True



def escape_controls(text: str) -> str:
    """Escape non-printable control characters while keeping printable whitespace verbatim."""
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in text)


def env_override_note(path: str, source: str | None, *, env: Mapping[str, str] | None = None,
                      cwd: Path | None = None) -> str:
    """One line naming both stores when an explicit --db overrides a PEERHUB_DB that points elsewhere (#338)."""
    env = os.environ if env is None else env
    raw = env.get("PEERHUB_DB")
    if source != "explicit" or not raw:
        return ""
    other = ((cwd or Path.cwd()).resolve() / raw).resolve()
    if os.path.normcase(str(other)) == os.path.normcase(str(Path(path).resolve())):
        return ""
    return f"note: reading --db {escape_controls(path)}; PEERHUB_DB points to {escape_controls(str(other))} (ignored)"


def hidden_store(path: str, source: str | None) -> str | None:
    """Hint: the other store discovery would find without PEERHUB_DB (#1341). Starts no process, opens no store."""
    if source != "env":
        return None
    try:
        other = select_store(DEFAULT_DB_PATH, use_env=False, allow_process=False)
        if other.source == "discovered" and not os.path.samefile(other.path, path):
            return other.path
    except OSError:
        pass
    return None


@dataclass(frozen=True)
class StoreSelection:
    path: str
    source: str  # env | explicit | discovered | default


def _main_worktree(base: Path) -> Path | None:
    """Ask the innermost Git repository for a verifiable main worktree."""
    def git(location: tuple[str, ...], *args: str) -> str:
        done = run_trusted_git(location, *args, timeout=2, program=program)  # #1236: repository config runs nothing
        if done.returncode != 0:
            raise subprocess.CalledProcessError(done.returncode, args[0])
        return done.stdout.decode("utf-8")

    try:
        program = git_program((base,))  # #1233: by absolute path, never a git inside the folder being read
        common = git(("-C", str(base)), "rev-parse", "--path-format=absolute", "--git-common-dir").rstrip("\r\n")
        if not common or not Path(common).is_absolute() or not Path(common).is_dir():
            return None
        listing = git(("--git-dir", common), "worktree", "list", "--porcelain", "-z")
        # Git lists the main worktree first. NUL framing preserves spaces and Unicode.
        fields = listing.split("\0\0", 1)[0].split("\0")
        if not fields[0].startswith("worktree ") or "bare" in fields:
            return None
        root = Path(fields[0][len("worktree "):])
        if not root.is_absolute() or not root.is_dir():
            return None
        # With --separate-git-dir Git may report the metadata directory itself.
        # Never search upward from that directory as though it were a checkout.
        marker = root / ".git"
        if marker.is_file():
            pointer = marker.read_text(encoding="utf-8").strip()
            if not pointer.startswith("gitdir: "):
                return None
            marker = root / pointer[len("gitdir: "):]
        return root.resolve() if marker.resolve() == Path(common).resolve() else None
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
        return None


def select_store(configured_path: str, *, use_env: bool = True, discover: bool = True, workspace_root: Path | None = None,
                 env: Mapping[str, str] | None = None, cwd: Path | None = None, allow_process: bool = True) -> StoreSelection:
    env = os.environ if env is None else env
    base = (cwd or Path.cwd()).resolve()
    if configured_path != DEFAULT_DB_PATH or not discover:
        return StoreSelection(str((base / configured_path).resolve()), "explicit")
    if use_env and "PEERHUB_DB" in env:
        return StoreSelection(str((base / env["PEERHUB_DB"]).resolve()), "env")
    if workspace_root is not None:
        roots = [workspace_root.resolve()]
    else:
        current = (cwd or Path.cwd()).resolve()
        roots = [current, *current.parents]
    for root in roots:
        candidate = root / DEFAULT_DB_PATH
        if candidate.is_file():
            return StoreSelection(str(candidate), "discovered")
    find_main = _main_worktree if allow_process else main_worktree_from_files
    search_root = roots[0]
    # Config discovery can inherit through a future workspace. A store still requires an existing search root.
    main_root = find_main(search_root) if allow_process or search_root.is_dir() else None
    if main_root is not None and main_root not in roots:
        fallback_roots = [main_root] if workspace_root is not None else [main_root, *main_root.parents]
        for root in fallback_roots:
            candidate = root / DEFAULT_DB_PATH
            if candidate.is_file():
                return StoreSelection(str(candidate), "discovered")
    if workspace_root is not None:
        return StoreSelection(str((workspace_root / DEFAULT_DB_PATH).resolve()), "default")
    return StoreSelection(str(base / configured_path), "default")
