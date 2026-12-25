"""User-level Claude Code `settings.json` install/uninstall/status for `peerhub statusline`."""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import sys
import sysconfig
import tempfile
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT

_OUR_COMMAND_RE = re.compile(
    r"(?:(?P<bare>(?:[A-Za-z]:)?/[A-Za-z0-9_./:~\-]+)|(?:& )?'(?P<quoted>(?:[A-Za-z]:)?/[^']+)')"
    r" statusline --peerhub-entry --glyphs unicode(?: --max-lines [1-9][0-9]*)?"
)
_BARE_PATH_RE = re.compile(r"[A-Za-z0-9_./:~\-]+")
_UTF8_BOM = b"\xef\xbb\xbf"


class SettingsError(Exception):
    """Raised when settings.json cannot be safely read, parsed, or spliced."""


def user_settings_path(env: Mapping[str, str] | None = None) -> Path:
    """Return `$CLAUDE_CONFIG_DIR/settings.json` else `~/.claude/settings.json`."""
    source = os.environ if env is None else env
    config_dir = source.get("CLAUDE_CONFIG_DIR")
    if config_dir:
        return Path(config_dir) / "settings.json"
    return Path.home() / ".claude" / "settings.json"


def _git_bash_exists(env: Mapping[str, str], which_fn: Callable[[str], str | None]) -> bool:
    override = env.get("CLAUDE_CODE_GIT_BASH_PATH")
    if override and Path(override).is_file():
        return True
    git = which_fn("git")
    roots = list(Path(git).resolve().parents[:3]) if git else []
    roots.extend(Path(root) / "Git" for name in ("ProgramFiles", "ProgramFiles(x86)") if (root := env.get(name)))
    if local := env.get("LOCALAPPDATA"):
        roots.append(Path(local) / "Programs" / "Git")
    return any((root / "bin" / "bash.exe").is_file() for root in roots)


def _installed_launcher() -> str | None:
    invoked = Path(sys.argv[0])
    if invoked.name.lower() in {"peerhub", "peerhub.exe"} and invoked.is_file():
        return str(invoked)
    return shutil.which("peerhub", path=sysconfig.get_path("scripts"))


def build_statusline_entry(
    *,
    launcher: Path,
    max_lines: int | None = None,
    existing: Mapping[str, Any] | None = None,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Record the absolute launcher and preserve any extra keys from the existing entry."""
    path = launcher.absolute().as_posix()
    if "'" in path:
        raise SettingsError("peerhub launcher path contains a single quote")
    token = path
    if not _BARE_PATH_RE.fullmatch(path):
        token = f"'{path}'"
        if (sys.platform if platform is None else platform) == "win32" and not _git_bash_exists(
            os.environ if env is None else env, which_fn or shutil.which
        ):
            token = f"& {token}"
    command = f"{token} statusline --peerhub-entry --glyphs unicode"
    if max_lines is not None:
        command += f" --max-lines {max_lines}"
    entry = dict(existing) if existing else {}
    entry["type"] = "command"
    entry["command"] = command
    return entry


def _our_launcher(entry: object) -> str | None:
    if not isinstance(entry, dict):
        return None
    mapping = cast(dict[str, Any], entry)
    if mapping.get("type") != "command":
        return None
    command = mapping.get("command")
    if not isinstance(command, str):
        return None
    match = _OUR_COMMAND_RE.fullmatch(command)
    return (match["bare"] or match["quoted"]) if match else None


def is_our_entry(entry: object) -> bool:
    """Match the entire installed command, including its ownership marker."""
    return _our_launcher(entry) is not None


def _parse_top_level_object(raw_bytes: bytes) -> tuple[dict[str, Any], bool, str]:
    """Parse JSON bytes as a top-level object, rejecting duplicate `statusLine` keys."""
    has_bom = raw_bytes.startswith(_UTF8_BOM)
    body = raw_bytes[len(_UTF8_BOM):] if has_bom else raw_bytes
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SettingsError(f"invalid UTF-8: {exc}") from exc

    duplicate_key = False

    def object_pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        nonlocal duplicate_key
        out: dict[str, Any] = {}
        for key, value in pairs:
            out[key] = value
        # The outermost object is decoded last, so this holds its answer: a nested duplicate is not ours to judge.
        duplicate_key = sum(key == "statusLine" for key, _ in pairs) > 1
        return out

    def invalid_constant(value: str) -> None:
        raise ValueError(f"invalid JSON constant {value}")

    try:
        loaded = json.loads(text, object_pairs_hook=object_pairs_hook, parse_constant=invalid_constant)
    except (ValueError, RecursionError) as exc:
        raise SettingsError(f"invalid JSON: {exc}") from exc
    if not isinstance(loaded, dict):
        raise SettingsError("top-level JSON value must be an object")
    if duplicate_key:
        raise SettingsError("duplicate statusLine key in settings.json")
    return cast(dict[str, Any], loaded), has_bom, text


def _detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _detect_indent(text: str) -> str:
    match = re.search(r'\r?\n([ \t]+)"', text)
    return match.group(1) if match else "  "


def _skip_ws(text: str, pos: int) -> int:
    while pos < len(text) and text[pos] in " \t\r\n":
        pos += 1
    return pos


def _scan_top_level_members(text: str) -> tuple[int, list[tuple[str, int, int]]]:
    """Return the opening brace and the key and byte span of each member."""
    decoder = json.JSONDecoder()
    open_brace = _skip_ws(text, 0)
    if open_brace >= len(text) or text[open_brace] != "{":
        raise SettingsError("top-level JSON value must be an object")
    pos = _skip_ws(text, open_brace + 1)
    members: list[tuple[str, int, int]] = []
    if pos < len(text) and text[pos] == "}":
        return open_brace, members
    while pos < len(text):
        key_start = pos
        key, after_key = decoder.raw_decode(text, pos)
        if not isinstance(key, str):
            raise SettingsError("expected JSON string key")
        colon = _skip_ws(text, after_key)
        if colon >= len(text) or text[colon] != ":":
            raise SettingsError("expected ':' after object key")
        val_start = _skip_ws(text, colon + 1)
        _, val_end = decoder.raw_decode(text, val_start)
        members.append((key, key_start, val_end))
        after_val = _skip_ws(text, val_end)
        if after_val >= len(text):
            raise SettingsError("unterminated JSON object")
        if text[after_val] == ",":
            pos = _skip_ws(text, after_val + 1)
            continue
        if text[after_val] == "}":
            return open_brace, members
        raise SettingsError("expected ',' or '}' in JSON object")
    raise SettingsError("unterminated JSON object")


def splice_statusline(raw_bytes: bytes, new_entry: Mapping[str, Any] | None) -> bytes:
    """Edit only the `statusLine` member bytes, preserving all other bytes of `raw_bytes`."""
    old_obj, has_bom, text = _parse_top_level_object(raw_bytes)
    open_brace, members = _scan_top_level_members(text)
    newline = _detect_newline(text)
    indent = _detect_indent(text)

    match_index = next((i for i, m in enumerate(members) if m[0] == "statusLine"), None)
    entry_json = json.dumps(dict(new_entry), ensure_ascii=False) if new_entry is not None else ""

    if new_entry is None:
        if match_index is None:
            return raw_bytes
        _, key_start, val_end = members[match_index]
        if len(members) == 1:
            new_text = text[:key_start] + text[val_end:]
        elif match_index == len(members) - 1:
            prev_val_end = members[match_index - 1][2]
            comma_pos = text.find(",", prev_val_end, key_start)
            new_text = text[:comma_pos] + text[val_end:]
        else:
            next_key_start = members[match_index + 1][1]
            new_text = text[:key_start] + text[next_key_start:]
    elif match_index is not None:
        _, key_start, val_end = members[match_index]
        decoder = json.JSONDecoder()
        _, after_key = decoder.raw_decode(text, key_start)
        colon = _skip_ws(text, after_key)
        val_start = _skip_ws(text, colon + 1)
        new_text = text[:val_start] + entry_json + text[val_end:]
    else:
        member_text = f'"statusLine": {entry_json}'
        if not members:
            new_text = f"{text[:open_brace + 1]}{member_text}{text[open_brace + 1:]}"
        else:
            _, _, last_val_end = members[-1]
            if "\n" in text:
                new_text = f"{text[:last_val_end]},{newline}{indent}{member_text}{text[last_val_end:]}"
            else:
                new_text = f"{text[:last_val_end]}, {member_text}{text[last_val_end:]}"

    result_bytes = (_UTF8_BOM if has_bom else b"") + new_text.encode("utf-8")
    new_obj, _, _ = _parse_top_level_object(result_bytes)
    expected = dict(old_obj)
    if new_entry is None:
        expected.pop("statusLine", None)
    else:
        expected["statusLine"] = dict(new_entry)
    if new_obj != expected:
        raise SettingsError("spliced JSON did not match expected object change")
    return result_bytes


def _read_settings(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _write_with_backup(
    settings_path: Path,
    old_bytes: bytes | None,
    new_bytes: bytes,
    now_fn: Callable[[], datetime],
) -> tuple[bool, str]:
    try:
        target = settings_path.resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, f"cannot prepare settings directory for {settings_path}: {exc}"

    orig_mode: int | None = None
    if old_bytes is not None:
        try:
            orig_mode = stat.S_IMODE(target.stat().st_mode)
        except OSError:
            orig_mode = None

    # Stage the backup (exclusive create, 0o600 then original mode) and temp file BEFORE the final re-read.
    backup: Path | None = None
    backup_msg = ""
    if old_bytes is not None:
        stamp = now_fn().strftime("%Y%m%dT%H%M%S%f")
        backup = target.with_name(f"{target.name}.bak-{stamp}")
        try:
            b_fd = os.open(str(backup), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError as exc:
            return False, f"cannot create backup {backup}: {exc}"
        try:
            with os.fdopen(b_fd, "wb") as handle:
                handle.write(old_bytes)
                handle.flush()
            if orig_mode is not None:
                os.chmod(backup, orig_mode)
            backup_msg = f" (backup: {backup})"
        except OSError as exc:
            try:
                backup.unlink(missing_ok=True)
            except OSError:
                pass
            return False, f"cannot write backup {backup}: {exc}"

    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=str(target.parent))
    except OSError as exc:
        if backup is not None:
            try:
                backup.unlink(missing_ok=True)
            except OSError:
                pass
        return False, f"cannot stage temporary file for {settings_path}: {exc}"

    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(new_bytes)
            handle.flush()
        if orig_mode is not None:
            os.chmod(tmp_path, orig_mode)
    except OSError as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        if backup is not None:
            try:
                backup.unlink(missing_ok=True)
            except OSError:
                pass
        return False, f"cannot write {settings_path}: {exc}"

    # Final re-read right before publishing so the only unguarded window is the publish itself.
    try:
        current = _read_settings(target)
    except OSError as exc:
        try:
            tmp_path.unlink(missing_ok=True)
            if backup is not None:
                backup.unlink(missing_ok=True)
        except OSError:
            pass
        return False, f"cannot read {settings_path}: {exc}"
    if current != old_bytes:
        try:
            tmp_path.unlink(missing_ok=True)
            if backup is not None:
                backup.unlink(missing_ok=True)
        except OSError:
            pass
        return False, f"{settings_path} changed during update; run the command again"

    try:
        if old_bytes is None:
            # Publish complete file without overwriting one created concurrently.
            try:
                if sys.platform == "win32":
                    os.rename(tmp_path, target)
                else:
                    os.link(tmp_path, target)
                    tmp_path.unlink(missing_ok=True)
            except FileExistsError:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                return False, f"{settings_path} changed during update; run the command again"
        else:
            os.replace(tmp_path, target)
    except OSError as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False, f"cannot write {settings_path}: {exc}"
    return True, backup_msg


def install_statusline(
    settings_path: Path,
    *,
    max_lines: int | None = None,
    force: bool = False,
    dry_run: bool = False,
    now_fn: Callable[[], datetime] = datetime.now,
    which_fn: Callable[[str], str | None] | None = None,
) -> tuple[int, str]:
    """Install or update `statusLine` in the user-level Claude `settings.json`."""
    try:
        old_bytes = _read_settings(settings_path)
        old_obj = _parse_top_level_object(old_bytes)[0] if old_bytes is not None else {}
    except (OSError, SettingsError) as exc:
        return INVALID_ARGUMENTS_EXIT, f"refused: {settings_path}: {exc}"

    existing = old_obj.get("statusLine")
    if "statusLine" in old_obj and not is_our_entry(existing) and not force:
        return INVALID_ARGUMENTS_EXIT, f"refused: foreign statusLine entry in {settings_path} (use --force to replace)"

    existing_map = cast(Mapping[str, Any], existing) if is_our_entry(existing) else None
    try:
        launcher = _installed_launcher() if which_fn is None else which_fn("peerhub")
        if launcher is None:
            raise SettingsError("cannot find this installation's peerhub launcher")
        new_entry = build_statusline_entry(launcher=Path(launcher), max_lines=max_lines, existing=existing_map,
                                           which_fn=which_fn)
    except (OSError, SettingsError) as exc:
        return INVALID_ARGUMENTS_EXIT, f"refused: {exc}"
    if existing == new_entry:
        return 0, f"already installed in {settings_path}"

    base_bytes = old_bytes if old_bytes is not None else b"{\n}\n"
    try:
        new_bytes = splice_statusline(base_bytes, new_entry)
    except SettingsError as exc:
        return INVALID_ARGUMENTS_EXIT, f"refused: {settings_path}: {exc}"

    if dry_run:
        return 0, (
            f"dry-run: {settings_path}\n"
            f"old statusLine: {json.dumps(existing) if 'statusLine' in old_obj else 'none'}\n"
            f"new statusLine: {json.dumps(new_entry)}"
        )

    ok, detail = _write_with_backup(settings_path, old_bytes, new_bytes, now_fn)
    if not ok:
        return INVALID_ARGUMENTS_EXIT, f"refused: {detail}"
    return 0, f"installed statusLine in {settings_path}{detail}"


def uninstall_statusline(
    settings_path: Path,
    *,
    dry_run: bool = False,
    now_fn: Callable[[], datetime] = datetime.now,
) -> tuple[int, str]:
    """Remove our `statusLine` entry from the user-level Claude `settings.json`."""
    try:
        old_bytes = _read_settings(settings_path)
        if old_bytes is None:
            return 0, f"not installed in {settings_path}"
        old_obj = _parse_top_level_object(old_bytes)[0]
    except (OSError, SettingsError) as exc:
        return INVALID_ARGUMENTS_EXIT, f"refused: {settings_path}: {exc}"

    if "statusLine" not in old_obj:
        return 0, f"not installed in {settings_path}"
    existing = old_obj["statusLine"]
    if not is_our_entry(existing):
        return INVALID_ARGUMENTS_EXIT, f"refused: foreign statusLine entry in {settings_path}"

    try:
        new_bytes = splice_statusline(old_bytes, None)
    except SettingsError as exc:
        return INVALID_ARGUMENTS_EXIT, f"refused: {settings_path}: {exc}"

    if dry_run:
        return 0, (
            f"dry-run: {settings_path}\n"
            f"old statusLine: {json.dumps(existing)}\n"
            "new statusLine: none"
        )

    ok, detail = _write_with_backup(settings_path, old_bytes, new_bytes, now_fn)
    if not ok:
        return INVALID_ARGUMENTS_EXIT, f"refused: {detail}"
    return 0, f"removed statusLine from {settings_path}{detail}"


def statusline_status(settings_path: Path, *, cwd: Path | None = None) -> tuple[int, str]:
    """Report the user-level statusLine state and note any overriding project files."""
    rc = 0
    detail: list[str] = []
    try:
        raw = _read_settings(settings_path)
        obj = _parse_top_level_object(raw)[0] if raw is not None else {}
    except (OSError, SettingsError):
        state = "unreadable"
        rc = INVALID_ARGUMENTS_EXIT
    else:
        if "statusLine" not in obj:
            state = "not installed"
        elif launcher := _our_launcher(obj["statusLine"]):
            state = "installed"
            detail.append(obj["statusLine"]["command"])
            if Path(launcher).exists():
                detail.append("launcher exists")
            else:
                detail.append("launcher missing. Run peerhub statusline install again.")
        else:
            state = "foreign entry"

    lines = [f"{settings_path}: {state}", *detail]
    base = cwd or Path.cwd()
    for name in ("settings.local.json", "settings.json"):
        candidate = base / ".claude" / name
        try:
            obj = _parse_top_level_object(candidate.read_bytes())[0]
        except (OSError, SettingsError):
            continue
        if "statusLine" in obj:
            lines.append(f"override: {candidate} sets statusLine")
            break
    return rc, "\n".join(lines)
