"""R-adapter-boundary: shared code names no provider; the allowlist of existing leaks can only shrink.

Each AI CLI's peculiarities are handled in its adapter, and shared code uses one common adapter interface
(`ProviderSpec`, `provider_traits`). This test walks every `peerhub/**/*.py` with `ast` (except the per-provider modules and the
vocabulary `core/peer_kinds.py`) and finds the places that branch on a provider id:

  compare       `kind == "ag"`, `kind in ("ca", "oa", "ga")`, `"cc" != kind`
  match         `case "cx":`
  dict-key      a dict literal keyed by an id (a provider table)
  iter-literal  `for kind in ("cc", "cx", "ag")`, also in comprehensions
  prefix        `.startswith("ag.")` or `.endswith("cx:")` (a profile-id prefix)
  subscript     `SPECS["cc"]`
  module-const  a module-level `NAME = "ag"` (an id hidden behind a constant)

A finding is keyed `relpath::qualname::rule` (no line number, so unrelated edits do not churn it). The allowlist file holds the
allowed count per key. A new key or a higher count fails; a lower count fails too ("shrink the allowlist"), so the list only
shrinks. To shrink after removing a branch run `test_freeze_shrinks_the_allowlist` (see its docstring; it refuses to add or
raise anything). An id that is not a provider (a variable compared to "ga" meaning something else) is
cleared with `# provider-ok: <reason>` on a line of the expression; the escapes are counted and capped by `escape_budget`.
Not caught (known): ids inside regex or message strings, `getattr`-derived names and f-string-built keys.
"""
from __future__ import annotations

import ast
import json
import os
import re
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
ALLOWLIST = Path(__file__).with_name("provider_branch_allowlist.json")
EXEMPT = frozenset({  # the per-provider modules and the vocabulary itself
    "peerhub/extensions/adapters/ag.py", "peerhub/extensions/adapters/ag_transport.py", "peerhub/extensions/adapters/cc.py",
    "peerhub/extensions/adapters/cx.py", "peerhub/extensions/adapters/api.py", "peerhub/extensions/quota_probes/agy.py",
    "peerhub/extensions/quota_probes/claude.py", "peerhub/extensions/quota_probes/codex.py", "peerhub/core/peer_kinds.py",
})
ESCAPE = re.compile(r"#\s*provider-ok:\s*(\S.*)")
PREFIX = re.compile(r"^(ag|cc|cx|ca|oa|ga)[.:]")
_COLLECTORS = frozenset({"frozenset", "set", "tuple", "list"})
COMPOSITION_ROOTS = frozenset({  # modules whose job is to list the providers: exempt from the `import` rule only
    "peerhub/extensions/adapters/registry.py", "peerhub/extensions/quota_probes/__init__.py",
})
PROVIDER_IMPORTS = {
    # The launch checks inspect evidence defined by these two adapters.
    "peerhub/extensions/launch_probe.py": frozenset({"peerhub.extensions.adapters.ag", "peerhub.extensions.adapters.cc"}),
}


def _ids() -> frozenset[str]:
    from peerhub.core.peer_kinds import BUILTIN_PEER_KINDS, CLI_PEER_ALIASES

    return frozenset({*BUILTIN_PEER_KINDS, *CLI_PEER_ALIASES.values(), "antigravity"})


def _is_id(node: ast.AST | None, ids: frozenset[str]) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in ids


def _has_id(node: ast.AST, ids: frozenset[str]) -> bool:
    return _is_id(node, ids) or (isinstance(node, (ast.Tuple, ast.List, ast.Set)) and any(_is_id(e, ids) for e in node.elts))


def _id_collection(node: ast.AST | None, ids: frozenset[str]) -> bool:
    """A literal holding provider ids: `"ag"`, `("cc", "cx")`, `[...]`, `{...}`, `frozenset({...})`, `tuple((...))`."""
    if node is None:
        return False
    if _has_id(node, ids):
        return True
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _COLLECTORS
            and bool(node.args) and _id_collection(node.args[0], ids))


def _module_names(tree: ast.Module, ids: frozenset[str]) -> frozenset[str]:
    """Names bound at module level to a provider id or a collection of them (an id hidden behind a constant)."""
    names: set[str] = set()
    for stmt in tree.body:
        targets, value = (stmt.targets, stmt.value) if isinstance(stmt, ast.Assign) else (
            ([stmt.target], stmt.value) if isinstance(stmt, ast.AnnAssign) else ([], None))
        if _id_collection(value, ids):
            names.update(target.id for target in targets if isinstance(target, ast.Name))
    return frozenset(names)


def _provider_modules() -> frozenset[str]:
    """Dotted names of the modules of ONE provider (cc, cx, ag and their probes). `api.py` serves every API peer and
    `peer_kinds.py` is the vocabulary: importing them names no provider."""
    return frozenset(path.removesuffix(".py").replace("/", ".") for path in EXEMPT
                     if not path.endswith(("peer_kinds.py", "adapters/api.py")))


def _prefixed(node: ast.AST) -> bool:
    values = node.elts if isinstance(node, ast.Tuple) else [node]
    return any(isinstance(v, ast.Constant) and isinstance(v.value, str) and PREFIX.match(v.value) for v in values)


class _Scanner(ast.NodeVisitor):
    def __init__(self, relpath: str, lines: list[str], ids: frozenset[str], names: frozenset[str] = frozenset()) -> None:
        self.relpath, self.lines, self.ids, self.names = relpath, lines, ids, names  # names: module constants holding ids
        self.provider_modules = _provider_modules()
        self.scope: list[str] = []
        self.found: Counter[str] = Counter()
        self.escapes: list[str] = []

    def _hit(self, rule: str, node: ast.AST) -> None:
        start, end = getattr(node, "lineno", 1), getattr(node, "end_lineno", None) or getattr(node, "lineno", 1)
        for line in self.lines[start - 1:end]:
            if (m := ESCAPE.search(line)) is not None:
                self.escapes.append(f"{self.relpath}:{start}: {m.group(1).strip()}")
                return
        self.found[f"{self.relpath}::{'.'.join(self.scope) or '<module>'}::{rule}"] += 1

    def _scoped(self, node: ast.AST, name: str) -> None:
        self.scope.append(name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._scoped(node, node.name)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.scope.append(node.name)  # annotations are not branches: visit the body and the defaults only
        for child in [*node.args.defaults, *[d for d in node.args.kw_defaults if d is not None], *node.body]:
            self.visit(child)
        self.scope.pop()

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def _names_id(self, node: ast.AST) -> bool:
        """An id literal, or a module constant that holds ids (`_CLAUDE = "cc"`, `POLICY_ONLY = frozenset({"ag"})`)."""
        return _has_id(node, self.ids) or (isinstance(node, ast.Name) and node.id in self.names)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if not self.scope and _id_collection(node.value, self.ids):
            self._hit("module-const", node)
        if node.value is not None:  # the annotation is skipped
            self.visit(node.value)

    def visit_Compare(self, node: ast.Compare) -> None:
        if any(isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)) for op in node.ops) and any(
                self._names_id(operand) for operand in (node.left, *node.comparators)):
            self._hit("compare", node)
        self.generic_visit(node)

    def _import(self, modules: list[str], node: ast.AST) -> None:
        allowed = PROVIDER_IMPORTS.get(self.relpath, frozenset())
        if self.relpath not in COMPOSITION_ROOTS and any(
            module in self.provider_modules and module not in allowed for module in modules
        ):
            self._hit("import", node)

    def visit_Import(self, node: ast.Import) -> None:
        self._import([alias.name for alias in node.names], node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        base = node.module or ""
        if node.level:  # a relative import: resolve against this file's package
            package = self.relpath.removesuffix(".py").split("/")[:-node.level]
            base = ".".join([*package, *([node.module] if node.module else [])])
        self._import([base, *[f"{base}.{alias.name}" for alias in node.names]], node)

    def visit_MatchValue(self, node: ast.MatchValue) -> None:
        if _is_id(node.value, self.ids):
            self._hit("match", node)
        self.generic_visit(node)

    def visit_Dict(self, node: ast.Dict) -> None:
        if any(_is_id(key, self.ids) for key in node.keys):
            self._hit("dict-key", node)
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        if self._names_id(node.iter):
            self._hit("iter-literal", node.iter)
        self.generic_visit(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        if self._names_id(node.iter):
            self._hit("iter-literal", node.iter)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if (isinstance(node.func, ast.Attribute) and node.func.attr in ("startswith", "endswith")
                and node.args and _prefixed(node.args[0])):
            self._hit("prefix", node)
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if _is_id(node.slice, self.ids):
            self._hit("subscript", node)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        if not self.scope and _id_collection(node.value, self.ids):
            self._hit("module-const", node)
        self.generic_visit(node)


def scan_source(relpath: str, source: str, ids: frozenset[str] | None = None) -> tuple[Counter[str], list[str]]:
    tree, known = ast.parse(source), ids or _ids()
    scanner = _Scanner(relpath, source.splitlines(), known, _module_names(tree, known))
    scanner.visit(tree)
    return scanner.found, scanner.escapes


def scan_tree(root: Path = ROOT) -> tuple[Counter[str], list[str]]:
    ids = _ids()
    found: Counter[str] = Counter()
    escapes: list[str] = []
    for path in sorted((root / "peerhub").rglob("*.py")):
        relpath = path.relative_to(root).as_posix()
        if relpath in EXEMPT:
            continue
        counts, used = scan_source(relpath, path.read_text(encoding="utf-8"), ids)
        found.update(counts)
        escapes += used
    return found, escapes


def _grown(found: Counter[str], old: dict[str, int]) -> list[str]:
    """The keys a freeze would add or raise: a key absent from the allowlist counts as 0, never as unlimited."""
    return sorted(key for key in found if found[key] > old.get(key, 0))


def _freeze_refusals(found: Counter[str], escapes: int, allowlist: dict | None, mode: str) -> list[str]:
    """Why a freeze must not write: `init` is only for a missing allowlist; with one present every mode refuses to add a
    key, raise a count or raise the escape budget."""
    if allowlist is None:
        return [] if mode == "init" else ["no allowlist exists: the very first freeze is PEERHUB_RATCHET_FREEZE=init"]
    refusals = [f"{key} would grow" for key in _grown(found, allowlist["leaks"])]
    if escapes > allowlist["escape_budget"]:
        refusals.append(f"escape_budget {allowlist['escape_budget']} would rise to {escapes}")
    if mode == "init":
        refusals.append("init is only for a missing allowlist")
    return refusals


def _load() -> dict:
    return json.loads(ALLOWLIST.read_text(encoding="utf-8"))


def test_shared_code_names_no_provider_beyond_the_allowlist() -> None:
    found, escapes = scan_tree()
    allowed = _load()
    leaks = allowed["leaks"]
    new = sorted(f"{key} x{count}" for key, count in found.items() if key not in leaks)
    raised = sorted(f"{key}: {found[key]} > {leaks[key]}" for key in leaks if found.get(key, 0) > leaks[key])
    assert not new and not raised, (
        "shared code names a provider (R-adapter-boundary: absorb it in the adapter, ask a ProviderSpec fact instead, "
        f"or clear a non-provider id with `# provider-ok: reason`): {new + raised}")
    shrunk = sorted(f"{key}: {found.get(key, 0)} < {leaks[key]}" for key in leaks if found.get(key, 0) < leaks[key])
    assert not shrunk, f"shrink the allowlist (PEERHUB_RATCHET_FREEZE=1, test_freeze_shrinks_the_allowlist): {shrunk}"
    assert len(escapes) <= allowed["escape_budget"], f"`# provider-ok` escapes {len(escapes)} > budget: {escapes}"
    assert len(escapes) >= allowed["escape_budget"], f"lower escape_budget to {len(escapes)}"


def test_the_allowlist_is_sorted_and_holds_real_counts() -> None:
    leaks = _load()["leaks"]
    assert list(leaks) == sorted(leaks)
    assert all(isinstance(n, int) and n > 0 for n in leaks.values())


def test_the_ratchet_sees_each_kind_of_provider_branch() -> None:
    ids = frozenset({"ag", "cc", "cx", "ca", "oa", "ga", "agy"})
    source = '''
KIND = "ag"
def f(kind, profile, specs):
    if kind == "ag": pass
    if kind in ("ca", "oa", "ga"): pass
    if "cc" != kind: pass
    table = {"cx": 1}
    for k in ("cc", "cx"): pass
    names = [k for k in ["ag"]]
    profile.startswith("ag.")
    profile.endswith(("x", "cx:"))
    specs["cc"]
    match kind:
        case "cx": pass
    ok = kind == "ga"  # provider-ok: a column name, not a peer
    kind == "other"
    profile.startswith("agent")
    name: dict["cc", int] = {}
'''
    found, escapes = scan_source("x.py", source, ids)
    rules: Counter[str] = Counter()
    for key, count in found.items():
        rules[key.split("::")[2]] += count
    assert rules == {"module-const": 1, "compare": 3, "dict-key": 1, "iter-literal": 2, "prefix": 2, "subscript": 1, "match": 1}
    assert found["x.py::f::compare"] == 3 and found["x.py::<module>::module-const"] == 1
    assert escapes == ["x.py:15: a column name, not a peer"]


def _rules(found: Counter[str]) -> Counter[str]:
    rules: Counter[str] = Counter()
    for key, count in found.items():
        rules[key.split("::")[2]] += count
    return rules


def test_the_ratchet_sees_ids_behind_typed_constants_collections_and_provider_imports() -> None:
    ids = frozenset({"ag", "cc", "cx", "ca", "oa", "ga", "agy"})
    source = '''
from peerhub.extensions.adapters import cc
import peerhub.extensions.adapters.ag
from .cx import CxSpec
from peerhub.extensions.adapters.api import API_TARGETS
_CLAUDE_KIND: str = "cc"
POLICY_ONLY = frozenset({"ag", "cc"})
LISTED: tuple[str, ...] = ("cx", "ag")
OTHER = ("alpha", "beta")
def command_tail(kind):
    if kind == _CLAUDE_KIND:
        return ["--verbose"]
    if kind in POLICY_ONLY or "x" in OTHER:
        return []
    for k in LISTED:
        pass
    from peerhub.extensions.adapters.cc import HEADLESS_NOTE
'''
    found, _ = scan_source("peerhub/extensions/adapters/shared.py", source, ids)
    assert _rules(found) == {"module-const": 3, "compare": 2, "iter-literal": 1, "import": 4}
    assert found["peerhub/extensions/adapters/shared.py::command_tail::compare"] == 2
    assert found["peerhub/extensions/adapters/shared.py::command_tail::import"] == 1
    root, _ = scan_source("peerhub/extensions/adapters/registry.py", "from peerhub.extensions.adapters import ag, cc, cx\n", ids)
    assert not root  # a composition root lists the providers by design


def test_launch_probe_can_import_only_the_specific_adapters_it_uses() -> None:
    path = "peerhub/extensions/launch_probe.py"
    source = "from peerhub.extensions.adapters import ag, cc, cx\n"
    found, _ = scan_source(path, source, frozenset({"ag", "cc", "cx"}))
    assert found == {f"{path}::<module>::import": 1}


def test_the_freeze_never_admits_a_key_absent_from_the_allowlist() -> None:
    assert _grown(Counter({"a::f::compare": 1}), {}) == ["a::f::compare"]  # absent = old count 0
    assert _grown(Counter({"a::f::compare": 2}), {"a::f::compare": 1}) == ["a::f::compare"]
    assert _grown(Counter({"a::f::compare": 1}), {"a::f::compare": 1, "b::g::match": 2}) == []


def test_freeze_modes_never_grow_an_existing_allowlist() -> None:
    present = {"leaks": {"a::f::compare": 1}, "escape_budget": 1}
    grown = Counter({"a::f::compare": 1, "b::g::match": 1})
    for mode in ("1", "init"):
        assert any("b::g::match" in r for r in _freeze_refusals(grown, 1, present, mode))
        assert any("escape_budget" in r for r in _freeze_refusals(Counter({"a::f::compare": 1}), 2, present, mode))
    assert _freeze_refusals(Counter({"a::f::compare": 1}), 1, present, "init")  # init with a file present
    assert _freeze_refusals(Counter({"a::f::compare": 1}), 0, present, "1") == []  # a shrink is allowed
    assert _freeze_refusals(grown, 1, None, "init") == []  # the first freeze
    assert _freeze_refusals(grown, 1, None, "1")  # a missing allowlist needs init


def test_a_new_provider_joins_the_ratchet_through_the_vocabulary() -> None:
    from peerhub.core.peer_kinds import BUILTIN_PEER_KINDS

    assert set(BUILTIN_PEER_KINDS) <= _ids() and {"claude", "codex", "agy", "antigravity"} <= _ids()


@pytest.mark.skipif(not os.environ.get("PEERHUB_RATCHET_FREEZE"), reason="set PEERHUB_RATCHET_FREEZE=1 to shrink the allowlist")
def test_freeze_shrinks_the_allowlist() -> None:
    """`PEERHUB_RATCHET_FREEZE=1 python -m pytest tests/communication/package/test_provider_branch_ratchet.py -k freeze` rewrites
    the allowlist to the current counts. It refuses to add a key or raise a count: a key absent from the allowlist counts
    as 0 (`=init` is for the very first freeze only)."""
    found, escapes = scan_tree()
    refusals = _freeze_refusals(found, len(escapes), _load() if ALLOWLIST.exists() else None, os.environ["PEERHUB_RATCHET_FREEZE"])
    assert not refusals, f"refusing to freeze: {refusals}"
    ALLOWLIST.write_text(json.dumps({"leaks": dict(sorted(found.items())), "escape_budget": len(escapes)}, indent=2) + "\n",
                         encoding="utf-8")
