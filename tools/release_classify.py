"""Classify cumulative release changes using committed trees and packaged defaults."""
from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from peerhub.extensions.adapters.profiles import (
    BINDING_KEYS, CARD_KEYS, list_profiles_from_layers, model_pools_from_layers,
    profile_pool_mapping, validate_profile_layer,
)
from tools.release_receipt import canonical_json, diff_digest, is_commit_sha
from tools.render_model_profiles import _blocks, _replace_block

_DEFAULTS = b"peerhub/config_data/model-defaults.toml"
_PROFILE_DOCS = b"docs/model-profiles/"
_EVIDENCE = _PROFILE_DOCS + b"probe-evidence.json"
_LESSONS = b"peerhub/config_data/lessons.toml"
_LESSONS_VIEW = b"docs/lessons.md"
_BINDING_FIXTURE = b"tests/communication/adapters/test_model_profiles_manifest.py"
_REQUIREMENTS = "docs/requirements.md"
_BOOKKEEPING = {b"peerhub/_version.py", b"CHANGELOG.md", b"NOW.md", b"docs/STATUS.md"}
_CONTROLS = (b".github/", b"ci/", b"tools/ci_", b"tools/release_", b"docs/m1_impl/", b"docs/m1_spec/")
_RELEASE_TOOLS = {b"tools/cli_snapshot.py", b"tools/lint_changelog.py", b"tools/live_gate.py",
                  b"tools/traceability.py", b"tools/verify_release_artifacts.py"}
_SAFETY_PATHS = (
    b"peerhub/core/", b"peerhub/extensions/adapters/", b"peerhub/extensions/bridge",
    b"peerhub/extensions/approval.py", b"peerhub/extensions/authoritative.py", b"peerhub/extensions/backup.py",
    b"peerhub/extensions/billing", b"peerhub/extensions/boundary.py", b"peerhub/extensions/diag_permissions.py",
    b"peerhub/extensions/delivery_projection_rebuild.py", b"peerhub/extensions/dispatch_policy.py",
    b"peerhub/extensions/observation.py", b"peerhub/extensions/process_tree.py",
    b"peerhub/extensions/schema_guard.py", b"peerhub/extensions/sqlite_tx.py", b"peerhub/extensions/win_job.py",
    b"peerhub/cli/core_cmd.py", b"peerhub/cli/observation_cmd.py", b"peerhub/cli/store_select.py",
    b"peerhub/cli/update.py",
)
_CLASSIFIER = {b"tools/release_classify.py", b"tools/release_receipt.py"}
_METADATA = {b"README.md", b"LICENSE", b"MANIFEST.in", b"pyproject.toml", b"setup.py", b"setup.cfg",
             b".gitattributes", b".gitmodules", b"uv.lock"}
_REGULAR = {"000000", "100644", "100755"}
_RISK = {"risk:full", "guide-impact"}
_SUBSYSTEMS = {
    b"peerhub/cli/monitor.py": b"monitor",
    b"peerhub/cli/monitor_legend.py": b"monitor",
    b"peerhub/cli/diag_cmd.py": b"diag",
}
_LEGEND_TEXT = {"MONITOR_LEGEND", "POOL_LEGEND", "POOL_STATE_LEGEND", "POOL_MARGIN_LEGEND"}
_BOUNDARY_CALLS = {"execute", "executemany", "executescript", "connect", "read_snapshot", "select_store", "Popen",
                   "open_readonly_store", "refresh_monitor_quota"}
_MUTATING_MONITOR_HANDLERS = {"run_monitor_command", "run_monitor_repair"}
_BOUNDARY_IMPORTS = {"sqlite3", "subprocess", "peerhub.core", "peerhub.cli.store_select",
                     "peerhub.cli.monitor_refresh", "peerhub.extensions.adapters"}
_MAINTAINER_TOOLS = {b"tools/model_ping.py", b"tools/profile_evidence.py", b"tools/profile_refresh.py",
                     b"tools/render_model_profiles.py"}
_CLI_PROFILES = {"ag", "cc", "cx"}
_PROFILE_KEYS = {*BINDING_KEYS, *CARD_KEYS, "alias_of", "effort_override", "pools", "pools_source", "checked", "source"}
_SEAT_KEYS = {"suggest", "measurement", "top_tier", "fallback"}
_DATA_KEYS = {"defaults_revision", "observed_at", "observed_versions", "exact_model_pools", "profiles", "retired_profiles"}
_PIN = re.compile(r"`(tests/[^:`]+\.py)::([A-Za-z_]\w*(?:::[A-Za-z_]\w*)?)`")
_RAW_ENTRY = re.compile(rb":([0-7]{6}) ([0-7]{6}) ([0-9a-f]{40}) ([0-9a-f]{40}) [ADMT]")


@dataclass(frozen=True)
class ReleaseRecord:
    tag: str
    sha: str
    published_at: str | None
    draft: bool = False


class ClassificationBase(NamedTuple):
    tag: str
    sha: str


def _publication(value: str) -> datetime:
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() is None:
        raise ValueError("release publication time needs a UTC offset")
    return timestamp


def classification_base(
    history: Sequence[ReleaseRecord], *, tag: str, published_at: str | None = None,
) -> ClassificationBase:
    """Return the immutable predecessor tag and resolved SHA to persist at intake."""
    published = [row for row in history if not row.draft and row.published_at is not None]
    current = [row for row in published if row.tag == tag]
    if len(current) > 1:
        raise ValueError("release history contains multiple publications of the current tag")
    if current:
        cut_time = current[0].published_at
        if cut_time is not None and published_at is not None and _publication(cut_time) != _publication(published_at):
            raise ValueError("release publication time differs from history")
        published_at = cut_time
    cutoff = _publication(published_at) if published_at is not None else None
    eligible: list[tuple[datetime, ReleaseRecord]] = []
    for row in published:
        if row.tag == tag or row.published_at is None:
            continue
        when = _publication(row.published_at)
        if cutoff is None or when < cutoff:
            eligible.append((when, row))
    if not eligible:
        raise ValueError(f"no published predecessor for {tag}")
    latest = max(when for when, _ in eligible)
    previous = {(row.tag, row.sha) for when, row in eligible if when == latest}
    if len(previous) != 1:
        raise ValueError(f"ambiguous predecessor publication time for {tag}")
    base_tag, sha = previous.pop()
    if not base_tag or not is_commit_sha(sha):
        raise ValueError("predecessor release needs a tag and resolved commit SHA")
    return ClassificationBase(base_tag, sha)


@dataclass(frozen=True)
class DiffEntry:
    path: bytes
    old_mode: str
    old_oid: str
    new_mode: str
    new_oid: str
    old_content: bytes | None = None
    new_content: bytes | None = None
    pins: tuple[str, ...] = ()
    # Unchanged committed profile inputs needed to validate generated views.
    profile_defaults: bytes | None = None
    profile_evidence: bytes | None = None


def _git(root: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "--no-replace-objects", *args], cwd=root, capture_output=True, check=False,
    )
    if result.returncode:
        raise ValueError(f"cannot read Git {args[0]}: {result.stderr.decode('utf-8', errors='replace').strip()}")
    return result.stdout


def _blob(root: Path, mode: str, oid: str) -> bytes | None:
    if mode in {"000000", "160000"}:
        return None
    return _git(root, "cat-file", "blob", oid)


def _tree_blob(root: Path, sha: str, path: str) -> bytes:
    record = _git(root, "ls-tree", "-z", sha, "--", path)
    prefix, _, name = record.partition(b"\t")
    if name != path.encode() + b"\0" or not re.fullmatch(rb"100(?:644|755) blob [0-9a-f]{40}", prefix):
        raise ValueError(f"cannot read committed {path} at {sha}")
    return _git(root, "cat-file", "blob", prefix.split()[-1].decode("ascii"))


def _pins(registry: bytes) -> dict[bytes, dict[str, set[str]]]:
    pins: dict[bytes, dict[str, set[str]]] = {}
    for line in registry.decode("utf-8").splitlines():
        if not line.startswith("| R"):
            continue
        requirement = line.split("|")[1].strip()
        for path, name in _PIN.findall(line):
            pins.setdefault(path.encode("utf-8"), {}).setdefault(name, set()).add(requirement)
    return pins


def _test_source(content: bytes | None) -> dict[str, tuple[str, ...]]:
    if content is None:
        return {}
    lines = content.decode("utf-8-sig").splitlines()
    module = ast.parse(content)
    found: dict[str, tuple[str, ...]] = {}
    for node in module.body:
        members = node.body if isinstance(node, ast.ClassDef) else [node]
        for member in members:
            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                first = min((part.lineno for part in member.decorator_list), default=member.lineno)
                name = f"{node.name}::{member.name}" if isinstance(node, ast.ClassDef) else member.name
                found[name] = tuple(lines[first - 1:member.end_lineno])
    return found


def _changed_pins(entry: DiffEntry, pins: dict[str, set[str]]) -> tuple[str, ...]:
    if not pins:
        return ()
    try:
        old, new = _test_source(entry.old_content), _test_source(entry.new_content)
    except (SyntaxError, UnicodeError, ValueError):
        return tuple(sorted({pin for group in pins.values() for pin in group}))
    return tuple(sorted({pin for name, group in pins.items()
                         if name not in old or name not in new or old[name] != new[name] for pin in group}))


def read_diff(root: Path, base: str, head: str) -> tuple[DiffEntry, ...]:
    """Read the cumulative diff from committed objects, with renames split into two paths."""
    if not is_commit_sha(base) or not is_commit_sha(head):
        raise ValueError("diff requires full resolved commit SHAs")
    raw = _git(root, "diff-tree", "--no-commit-id", "--raw", "-r", "-z", "--no-renames", "--no-abbrev",
               "--ignore-submodules=none", base, head, "--")
    if raw and not raw.endswith(b"\0"):
        raise ValueError("unterminated Git tree diff")
    fields = raw.split(b"\0")[:-1]
    if len(fields) % 2:
        raise ValueError("invalid Git tree diff fields")

    pins: dict[bytes, dict[str, set[str]]] = {}
    if any(path.startswith(b"tests/") and path.endswith(b".py") for path in fields[1::2]):
        for sha in dict.fromkeys((base, head)):
            for path, functions in _pins(_tree_blob(root, sha, _REQUIREMENTS)).items():
                path_pins = pins.setdefault(path, {})
                for name, group in functions.items():
                    path_pins.setdefault(name, set()).update(group)

    entries: list[DiffEntry] = []
    for header, path in zip(fields[::2], fields[1::2], strict=True):
        match = _RAW_ENTRY.fullmatch(header)
        if match is None or not path:
            raise ValueError("invalid Git tree diff entry")
        old_mode, new_mode, old_oid, new_oid = (value.decode("ascii") for value in match.groups())
        entry = DiffEntry(path, old_mode, old_oid, new_mode, new_oid,
                          _blob(root, old_mode, old_oid), _blob(root, new_mode, new_oid))
        entries.append(replace(entry, pins=_changed_pins(entry, pins.get(path, {}))))

    if any(_profile_path(entry.path) for entry in entries):
        changed = {entry.path for entry in entries}
        defaults = None if _DEFAULTS in changed else _tree_blob(root, head, _DEFAULTS.decode())
        evidence = None if _EVIDENCE in changed else _tree_blob(root, head, _EVIDENCE.decode())
        entries = [replace(entry, profile_defaults=defaults, profile_evidence=evidence)
                   if _profile_path(entry.path) else entry for entry in entries]
    return tuple(entries)


def _profile_path(path: bytes) -> bool:
    return path == _DEFAULTS or path == _EVIDENCE or path == _PROFILE_DOCS + b"README.md" or bool(
        re.fullmatch(rb"docs/model-profiles/live-check-\d{4}-\d\d-\d\d\.md", path),
    )


@dataclass(frozen=True)
class ProfilePromotion:
    digest: str
    effective: dict[str, dict[str, Any]]
    metadata: dict[str, dict[str, Any]]
    tier: int


def _changed_keys(old: dict[str, Any], new: dict[str, Any]) -> set[str]:
    # Type changes matter even when Python compares the values equal (for example true and 1).
    return {key for key in old.keys() | new.keys() if key not in old or key not in new
            or canonical_json(old[key]) != canonical_json(new[key])}


def _effective(defaults: dict[str, Any]) -> dict[str, Any]:
    layers = [("packaged", defaults)]
    registry = model_pools_from_layers(layers)
    bindings = {}
    for row in list_profiles_from_layers(layers, include_meta=True, include_pool_source=True):
        pools, verified = profile_pool_mapping(row["fields"], registry)
        bindings[row["profile"]] = {**row, "effective_pools": pools, "pools_verified": verified}
    return bindings


def _binding_fixture_syntax(content: bytes | None, resolved: dict[str, Any]) -> str:
    if content is None:
        raise ValueError("expected binding fixture is missing")
    tree = ast.parse(content)
    tests = [node for node in tree.body if isinstance(node, ast.FunctionDef)
             and node.name == "test_owner_decision_resolves_the_exact_cli_bindings"]
    if len(tests) != 1:
        raise ValueError("expected binding test is missing or duplicated")
    assignments = [node for node in tests[0].body if isinstance(node, ast.Assign)
                   and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                   and node.targets[0].id == "expected"]
    if len(assignments) != 1 or not isinstance(assignments[0].value, ast.Dict):
        raise ValueError("expected binding matrix needs a literal dictionary")
    matrix = assignments[0].value
    expected = {name: (row["fields"]["model"]["value"], row["fields"]["effort"]["value"])
                for name, row in resolved.items() if name.partition(".")[0] in _CLI_PROFILES}
    if ast.literal_eval(matrix) != expected or len(matrix.keys) != len(expected):
        raise ValueError("expected bindings differ from packaged resolution")
    assignments[0].value = ast.Constant(value=None)
    return ast.dump(tree)


def _profile_tier(before: dict[str, Any], after: dict[str, Any]) -> int:
    top = _changed_keys(before, after)
    if top - _DATA_KEYS:
        return 3
    old: dict[str, dict[str, Any]] = before.get("profiles", {})
    new: dict[str, dict[str, Any]] = after.get("profiles", {})
    changed = _changed_keys(old, new)
    tier = 2 if old.keys() != new.keys() or "retired_profiles" in top else 1
    for name in changed:
        fields = _changed_keys(old.get(name, {}), new.get(name, {}))
        if fields - (_PROFILE_KEYS | _SEAT_KEYS):
            return 3
        if name.partition(".")[0] not in _CLI_PROFILES or fields & _SEAT_KEYS:
            tier = 2
    for key in ("observed_versions", "exact_model_pools"):
        old_table: dict[str, Any] = before.get(key, {})
        new_table: dict[str, Any] = after.get(key, {})
        changes = _changed_keys(old_table, new_table)
        if key == "observed_versions" and (
            changes - _CLI_PROFILES or any(not isinstance(new_table.get(peer), str) for peer in changes)
        ):
            return 3
        if key == "exact_model_pools" and any(
            _changed_keys(old_table.get(model, {}), new_table.get(model, {})) - {"pools", "pools_source"}
            for model in changes
        ):
            return 3
    return tier


def _evidence(raw: bytes | None) -> dict[str, Any]:
    if raw is None:
        raise ValueError("profile evidence is missing")
    data = json.loads(raw.decode("utf-8"))
    if (not isinstance(data, dict) or data.keys() != {"schema_version", "attempts", "archive"}
            or type(data["schema_version"]) is not int or data["schema_version"] != 1
            or not isinstance(data["attempts"], list) or not isinstance(data["archive"], list)):
        raise ValueError("invalid profile evidence")
    return data


def _verify_views(entries: dict[bytes, DiffEntry], before: dict[str, Any], after: dict[str, Any]) -> None:
    evidence_entry = entries.get(_EVIDENCE)
    views = [entry for path, entry in entries.items() if path not in {_DEFAULTS, _EVIDENCE}]
    if evidence_entry is not None:
        prior, evidence = _evidence(evidence_entry.old_content), _evidence(evidence_entry.new_content)
        for key in ("archive", "attempts"):
            if evidence[key][:len(prior[key])] != prior[key]:
                raise ValueError("profile evidence must preserve prior attempts")
    else:
        retained = next(iter(entries.values())).profile_evidence
        if retained is None and not views:
            return
        prior = evidence = _evidence(retained)
    blocks = _blocks(after, evidence)
    old_blocks = _blocks(before, prior)
    for entry in views:
        path = entry.path.removeprefix(_PROFILE_DOCS).decode("utf-8")
        if entry.old_content is None or entry.new_content is None or path not in blocks:
            raise ValueError("unrecognized generated profile view")
        old, new = (raw.decode("utf-8").replace("\r\n", "\n") for raw in (entry.old_content, entry.new_content))
        expected = old
        for section, body in blocks[path].items():
            expected = _replace_block(expected, section, body)
        if new != expected:
            raise ValueError("profile view includes changes outside generated output")
    for path, sections in blocks.items():
        if sections != old_blocks.get(path) and _PROFILE_DOCS + path.encode() not in entries:
            raise ValueError("changed profile output is missing its generated view")


def profile_promotion(diff: Sequence[DiffEntry]) -> ProfilePromotion | None:
    """Derive an approval target from the clean, resolved packaged before/after values."""
    data = {entry.path: entry for entry in diff if _profile_path(entry.path)}
    if not data or any(
        not (_profile_path(entry.path) or entry.path == _BINDING_FIXTURE or _bookkeeping(entry))
        or entry.pins or _unsafe_mode(entry) for entry in diff
    ):
        return None
    defaults = data.get(_DEFAULTS)
    if defaults is not None:
        previous, proposed = defaults.old_content, defaults.new_content
    else:
        previous = proposed = next(iter(data.values())).profile_defaults
    if previous is None or proposed is None:
        return None
    try:
        before, after = (validate_profile_layer(tomllib.loads(raw.decode("utf-8")), "packaged")
                         for raw in (previous, proposed))
        tier = _profile_tier(before, after)
        if tier == 3:
            return None
        old, new = _effective(before), _effective(after)
        fixture = next((entry for entry in diff if entry.path == _BINDING_FIXTURE), None)
        if fixture is not None and _binding_fixture_syntax(fixture.old_content, old) != _binding_fixture_syntax(
            fixture.new_content, new,
        ):
            return None
        effective = {name: {"before": old.get(name), "after": new.get(name)} for name in sorted(_changed_keys(old, new))}
        metadata = {key: {"before": before.get(key), "after": after.get(key)}
                    for key in sorted(_changed_keys(before, after) - {"profiles"})}
        if any(name.partition(".")[0] not in _CLI_PROFILES for name in effective):
            tier = 2
        _verify_views(data, before, after)
        digest = hashlib.sha256(canonical_json(
            {"diff_digest": diff_digest(diff), "effective": effective, "metadata": metadata},
        )).hexdigest()
    except (KeyError, TypeError, ValueError, AttributeError, SyntaxError):
        return None
    return ProfilePromotion(digest, effective, metadata, tier)


def _unsafe_mode(entry: DiffEntry) -> bool:
    return (entry.old_mode not in _REGULAR or entry.new_mode not in _REGULAR
            or (entry.old_mode != entry.new_mode and "000000" not in (entry.old_mode, entry.new_mode))
            or "100755" in (entry.old_mode, entry.new_mode) and "000000" in (entry.old_mode, entry.new_mode))


def _bookkeeping(entry: DiffEntry) -> bool:
    if _unsafe_mode(entry):
        return False
    if entry.path != b"peerhub/_version.py":
        return entry.path in _BOOKKEEPING
    if entry.old_content is None or entry.new_content is None:
        return False
    version = rb"(?m)^(__version__ = )(['\"])[0-9]+\.[0-9]+\.[0-9]+(?:[a-z0-9.]*)\2$"
    old, old_count = re.subn(version, rb"\1VERSION", entry.old_content)
    new, new_count = re.subn(version, rb"\1VERSION", entry.new_content)
    return old_count == new_count == 1 and old == new


def _control(path: bytes) -> bool:
    return (path.startswith(_CONTROLS) or path in _RELEASE_TOOLS
            or path.rsplit(b"/", 1)[-1].lower() == b"conftest.py"
            or path.startswith(b"tests/") and path.rsplit(b"/", 1)[-1] in {b"__init__.py", b"helpers.py"}
            or path in _MAINTAINER_TOOLS
            or path in {_REQUIREMENTS.encode(), b"docs/release-workflow.md",
                        b"tests/communication/package/owner_requirements.json"}
            or bool(re.fullmatch(rb"docs/m[23]/.*catalog.*\.json", path)))


def _repo_only(path: bytes) -> bool:
    return (_control(path) or path.startswith(b"tests/") or path in {b"AGENTS.md", b"CONTRIBUTING.md"}
            or path.startswith(b"docs/") and path.endswith(b".md") and not path.startswith(_PROFILE_DOCS))


def _display_syntax(content: bytes, path: bytes) -> tuple[str, tuple[str, ...]]:
    tree = ast.parse(content)
    strings: list[ast.AST] = []
    if path == b"peerhub/cli/monitor_legend.py":
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                if isinstance(target, ast.Name) and target.id in _LEGEND_TEXT:
                    strings.extend(ast.walk(node.value))
    elif path == b"peerhub/cli/monitor.py":
        for node in ast.walk(tree):
            if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
                continue
            call = node.value
            if isinstance(call.func, ast.Name) and call.func.id == "print" and not call.keywords:
                strings.extend(call.args)
    displays = []
    for node in strings:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            displays.append(node.value)
            node.value = ""
    return ast.dump(tree), tuple(displays)


def _wording_only(entry: DiffEntry) -> bool:
    if entry.old_content is None or entry.new_content is None:
        return False
    try:
        old, before = _display_syntax(entry.old_content, entry.path)
        new, after = _display_syntax(entry.new_content, entry.path)
        return old == new and before != after
    except (SyntaxError, ValueError):
        return False


def _boundary_syntax(content: bytes) -> tuple[str, ...]:
    observed = []
    for node in ast.walk(ast.parse(content)):
        if isinstance(node, ast.Call):
            symbol = node.func
            name = symbol.attr if isinstance(symbol, ast.Attribute) else symbol.id if isinstance(symbol, ast.Name) else ""
            if name in _BOUNDARY_CALLS:
                observed.append(ast.dump(node))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = [name.name for name in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            if any(module == prefix or module.startswith(prefix + ".")
                   for module in modules for prefix in _BOUNDARY_IMPORTS):
                observed.append(ast.dump(node))
    return tuple(observed)


def _boundary_changed(entry: DiffEntry) -> bool:
    if entry.old_content is None or entry.new_content is None:
        return True
    try:
        return _boundary_syntax(entry.old_content) != _boundary_syntax(entry.new_content)
    except (SyntaxError, ValueError):
        return True


def _lesson_wording(entries: Sequence[DiffEntry]) -> bool:
    by_path = {entry.path: entry for entry in entries}
    source = by_path[_LESSONS]
    if source.old_content is None or source.new_content is None:
        return False
    try:
        old, new = (tomllib.loads(raw.decode("utf-8")) for raw in (source.old_content, source.new_content))
        if old.keys() != new.keys() or old.keys() != {"lessons"}:
            return False
        changes: dict[str, tuple[str, str]] = {}
        for before, after in zip(old["lessons"], new["lessons"], strict=True):
            if before == after:
                continue
            prior, current = before.get("symptom"), after.get("symptom")
            if (_changed_keys(before, after) != {"symptom"} or not isinstance(prior, str)
                    or not isinstance(current, str) or not current or "\n" in prior or "\n" in current):
                return False
            changes[before["id"]] = (prior, current)
        view = by_path.get(_LESSONS_VIEW)
        if view is None or view.old_content is None or view.new_content is None:
            return False
        expected = view.old_content.decode("utf-8").replace("\r\n", "\n")
        for lesson_id, (prior, current) in changes.items():
            pattern = rf"(?m)(^## [^\n]+ \(`{re.escape(lesson_id)}`\)\n(?:(?!## )[^\n]*\n)*?^- Symptom: ){re.escape(prior)}$"
            expected, count = re.subn(pattern, lambda match: match[1] + current, expected)
            if count != 1:
                return False
        return bool(changes) and expected == view.new_content.decode("utf-8").replace("\r\n", "\n")
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _focused_test(path: bytes, stem: bytes) -> bool:
    filename = path.rsplit(b"/", 1)[-1]
    return path.startswith(b"tests/") and bool(re.fullmatch(rb"test_" + stem + rb"(?:_[a-z0-9_]+)?\.py", filename))


@dataclass(frozen=True)
class Classification:
    track: str
    tier: int
    reasons: tuple[str, ...]
    pins: tuple[str, ...]
    main_health: str
    required_checks: tuple[str, ...]
    guarded: bool = False


def _floor(
    diff: Sequence[DiffEntry], labels: Sequence[str],
) -> tuple[str, int, tuple[str, ...], bool, ProfilePromotion | None]:
    changed = [entry for entry in diff if not _bookkeeping(entry)]
    if any(entry.path in _CLASSIFIER for entry in changed):
        return "code", 3, ("classifier or receipt control changed",), False, None
    guarded = bool(_RISK.intersection(labels)) or any(entry.pins or _control(entry.path) for entry in diff)
    if all(not _unsafe_mode(entry) and (_repo_only(entry.path) or entry.path == b"README.md"
                                      or entry.path.startswith(b"docs/") and entry.path.endswith(b".md")
                                      and not entry.path.startswith(_PROFILE_DOCS))
           for entry in changed):
        return "repository-only", 0, ("guarded repository change" if guarded else "repository-only paths",), guarded, None
    data = [entry for entry in changed if _profile_path(entry.path)]
    code = [entry for entry in changed if entry not in data and not _repo_only(entry.path)]
    track = "profile-data" if data and not code else "code"
    if guarded:
        return track, 3, ("risk label, release control, or requirement pin changed",), False, None
    if any(_unsafe_mode(entry) or entry.path in _METADATA for entry in changed):
        return track, 3, ("distribution metadata or file mode changed",), False, None
    if data:
        promotion = profile_promotion(diff)
        if promotion is None:
            return track, 3, ("mixed or unverified profile scope",), False, None
        return track, promotion.tier, ("isolated packaged profile data",), False, promotion
    if len(code) == 1 and code[0].path == _LESSONS and all(
        entry.path in {_LESSONS, _LESSONS_VIEW} or _focused_test(entry.path, b"guide") for entry in changed
    ) and _lesson_wording(changed):
        return track, 1, ("allowlisted lesson wording changed",), False, None
    subsystems = {_SUBSYSTEMS.get(entry.path) for entry in code}
    if len(subsystems) == 1 and (stem := subsystems.pop()) is not None and all(
        entry.path in _SUBSYSTEMS or _focused_test(entry.path, stem) for entry in changed
    ):
        if len(code) == 1 and _wording_only(code[0]):
            return track, 1, ("allowlisted display literals changed",), False, None
        if not any(_boundary_changed(entry) for entry in code):
            return track, 2, ("one mapped subsystem changed",), False, None
        return track, 3, ("storage, probe, or process boundary changed",), False, None
    return track, 3, ("multiple subsystems or unknown scope",), False, None


def floor_tier(diff: Sequence[DiffEntry], labels: Sequence[str]) -> int:
    return _floor(diff, labels)[1]


def requires_second_review(diff: Sequence[DiffEntry], labels: Sequence[str]) -> bool:
    return "risk:full" in labels or any(
        _control(entry.path) or entry.path in _METADATA - {b"README.md"}
        or entry.path.startswith(_SAFETY_PATHS) or _unsafe_mode(entry)
        or entry.path in _SUBSYSTEMS and _boundary_changed(entry)
        or entry.path == b"peerhub/cli/monitor.py" and _monitor_handlers_changed(entry)
        for entry in diff
    )


def _monitor_handlers_changed(entry: DiffEntry) -> bool:
    if entry.old_content is None or entry.new_content is None:
        return True
    try:
        before, after = (
            tuple(ast.dump(node) for node in ast.parse(content).body
                  if isinstance(node, ast.FunctionDef) and node.name in _MUTATING_MONITOR_HANDLERS)
            for content in (entry.old_content, entry.new_content)
        )
    except (SyntaxError, ValueError):
        return True
    return before != after


def classify(
    diff: Sequence[DiffEntry], labels: Sequence[str], *, main_health: str, promotion_approval: str | None = None,
) -> Classification:
    track, tier, reasons, guarded, promotion = _floor(diff, labels)
    if tier == 1 and promotion is not None and promotion_approval != promotion.digest:
        tier = 3
        reasons += ("clean packaged delta lacks matching owner approval",)
    pins = tuple(sorted({pin for entry in diff for pin in entry.pins}))
    health = main_health if main_health in ("green", "red") else "unknown"
    if tier == 0:
        checks = ("affected-tests", "independent-review", "pr-ci")
    else:
        checks = ("full-local-suite" if tier == 3 else "focused-tests", "pyright", "cli-snapshot",
                  "independent-review", "pr-ci", "candidate-matrix", "g3", "publish", "closeout")
    if requires_second_review(diff, labels):
        checks += ("second-review",)
    if health != "green":
        reasons += (f"main CI health is {health}",)
    return Classification(track, tier, reasons, pins, health, checks, guarded)
