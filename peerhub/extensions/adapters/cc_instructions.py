"""Per-run Claude hook capture, isolated from the ask's result and user settings."""
from __future__ import annotations

import json
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from peerhub.core.helper_python import site_forced
from peerhub.extensions import instruction_evidence as cache
from peerhub.extensions.adapters.cc_instruction_hook import MAX_EVENT_BYTES, hook_payload as hook_payload
from peerhub.extensions.adapters.common import executable_fingerprint

CC_METHOD = "InstructionsLoaded"
_DISCOVERY_OPTIONS = frozenset({"setting_sources", "restricted", "disable_claude_mds"})
_MAX_EVENTS = 256


def _sources(options: frozenset[str], writable: bool) -> str:
    """#1034: the `--setting-sources` the launch passes (cc.argv): writable asks load user settings only."""
    return "user" if writable else "project,local" if "setting_sources" in options else "default"


def _scope(base: list[str], cwd: Path, env: Mapping[str, str], options: frozenset[str],
           add_dirs: tuple[str, ...], resumed: bool, writable: bool) -> tuple[Path, tuple[Path, ...]] | None:
    identity = executable_fingerprint(base, env)
    if identity is None:
        return None
    cwd = cache.normalized(cwd)
    home, root = cache.user_home(env), cache.worktree_root(cwd)
    config = cache.normalized(Path(env.get("CLAUDE_CONFIG_DIR") or home / ".claude"))
    settings = [sorted(options & _DISCOVERY_OPTIONS), add_dirs, "resume" if resumed else "fresh",
                _sources(options, writable)]
    location = cache.cache_path("cc", identity, cwd, root, home, config, env, settings, discovery_prefixes=("CLAUDE_",))
    watched = [config / name for name in ("CLAUDE.md", "settings.json", "settings.local.json", ".credentials.json")]
    watched.extend((home / ".claude.json", home / ".claude" / "CLAUDE.md"))
    folders = dict.fromkeys((cwd, *cwd.parents, *map(Path, add_dirs)))
    watched.extend(folder / name for folder in folders for name in (
        "CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".claude/CLAUDE.md",
        ".claude/settings.json", ".claude/settings.local.json", ".claude/rules", ".git",
    ))
    return location, tuple(watched)


def _settings(folder: Path) -> dict[str, object]:
    """The capture hook settings, or none when a ._pth file would make the hook's interpreter run `site` and .pth
    startup code despite -S (#1188): the capture is optional, so it is omitted rather than run unisolated."""
    if site_forced(sys.executable):
        return {}
    script = Path(__file__).with_name("cc_instruction_hook.py").resolve()
    command = {"type": "command", "command": sys.executable, "args": ["-I", "-S", "-B", str(script), str(folder)], "timeout": 2}
    return {"hooks": {CC_METHOD: [{"hooks": [command]}]}}


def _events(folder: Path) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    budget = cache.MAX_EVIDENCE_BYTES
    for path in sorted(folder.glob("*.event"))[:_MAX_EVENTS]:
        try:
            with path.open(encoding="ascii") as stream:
                text = stream.read(min(MAX_EVENT_BYTES, budget) + 1)
            if len(text) > budget or len(text) > MAX_EVENT_BYTES:
                break
            budget -= len(text)
            event: object = json.loads(text)
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(event, dict):
            rows.append(cast(dict[str, object], event))
    return rows


@dataclass
class Capture:
    """One ask's settings directory. Without a hook scope (`location` None) it only carries launch settings."""
    directory: tempfile.TemporaryDirectory[str]
    location: Path | None
    watched: tuple[Path, ...]
    signature: str | None
    started_at: float

    @property
    def args(self) -> list[str]:
        return ["--settings", str(Path(self.directory.name) / "settings.json")]

    def close(self) -> None:
        with suppress(OSError):
            self.directory.cleanup()

    def finish(self, session: str | None) -> None:
        try:
            if self.location is None or session is None or cache.signature(self.watched) != self.signature:
                return
            rows: list[dict[str, object]] = []
            paths: list[Path] = []
            for event in _events(Path(self.directory.name)):
                if event.get("session_id") != session:
                    continue
                row = {key: value for key, value in event.items() if key != "session_id"}
                rows.append(row)
                path = cache.absolute_path(row.get("file_path"))
                if path is not None:
                    paths.append(path)
            cache.save(self.location, self.watched, paths, self.started_at, rows)
        except (OSError, ValueError):
            pass
        finally:
            self.close()


def _hook_scope(base: list[str], cwd: Path, env: Mapping[str, str], options: frozenset[str],
                add_dirs: tuple[str, ...], resumed: bool, writable: bool) -> tuple[Path, tuple[Path, ...], str] | None:
    try:
        scope = _scope(base, cwd, env, options, add_dirs, resumed, writable)
        if scope is None:
            return None
        location, watched = scope
        signature = cache.signature(watched)
        return None if signature is None else (location, watched, signature)
    except (OSError, ValueError, RuntimeError):
        return None


def prepare_capture(base: list[str], cwd: Path, env: Mapping[str, str], options: frozenset[str],
                    add_dirs: tuple[str, ...], *, resumed: bool, clock: Callable[[], float] = time.time,
                    settings: Mapping[str, object] | None = None, writable: bool = False,
                    parent: Path | None = None) -> Capture | None:
    """Write one ask's `--settings` file: `settings` (the launch permissions) plus the hook when its scope is known.
    None when neither applies or the file cannot be written."""
    hook = _hook_scope(base, cwd, env, options, add_dirs, resumed, writable)
    if hook is None and settings is None:
        return None
    directory = None
    try:
        directory = tempfile.TemporaryDirectory() if parent is None else tempfile.TemporaryDirectory(dir=parent)
        folder = Path(directory.name)
        capture = _settings(folder) if hook is not None else {}
        if not capture:
            hook = None  # no capture hook runs, so finish() must not record an empty capture as evidence
            if settings is None:
                directory.cleanup()
                return None
        # Keep the launch hooks (#676: the Bash grant gate) next to the capture hook.
        hooks = {**cast(dict[str, object], (settings or {}).get("hooks") or {}),
                 **cast(dict[str, object], capture.get("hooks") or {})}
        content = {**(settings or {}), **capture, **({"hooks": hooks} if hooks else {})}
        (folder / "settings.json").write_text(json.dumps(content), encoding="ascii")
        location, watched, signature = hook if hook is not None else (None, (), None)
        return Capture(directory, location, watched, signature, clock())
    except (OSError, ValueError, RuntimeError):
        if directory is not None:
            with suppress(OSError):
                directory.cleanup()
        return None


def read_capture(base: list[str], cwd: Path, env: Mapping[str, str], options: frozenset[str],
                 *, clock: Callable[[], float] = time.time) -> tuple[float | None, object, str | None]:
    scope = _scope(base, cwd, env, options, (), False, False)  # diagnostics report what a read-only ask loads
    if scope is None:
        return None, None, "could not identify Claude CLI version"
    location, watched = scope
    return cache.load(location, watched, clock())
