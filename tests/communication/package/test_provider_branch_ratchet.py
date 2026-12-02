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


def _ids() -> frozenset[str]:
    from peerhub.core.peer_kinds import BUILTIN_PEER_KINDS, CLI_PEER_ALIASES

    return frozenset({*BUILTIN_PEER_KINDS, *CLI_PEER_ALIASES.values(), "antigravity"})


def _is_id(node: ast.AST | None, ids: frozenset[str]) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in ids


def _has_id(node: ast.AST, ids: frozenset[str]) -> bool:
    return _is_id(node, ids) or (isinstance(node, (ast.Tuple, ast.List, ast.Set)) and any(_is_id(e, ids) for e in node.elts))


def _prefixed(node: ast.AST) -> bool:
    values = node.elts if isinstance(node, ast.Tuple) else [node]
    return any(isinstance(v, ast.Constant) and isinstance(v.value, str) and PREFIX.match(v.value) for v in values)


class _Scanner(ast.NodeVisitor):
    def __init__(self, relpath: str, lines: list[str], ids: frozenset[str]) -> None:
        self.relpath, self.lines, self.ids = relpath, lines, ids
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

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:  # the annotation is skipped
            self.visit(node.value)

    def visit_Compare(self, node: ast.Compare) -> None:
        if any(isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)) for op in node.ops) and any(
                _has_id(operand, self.ids) for operand in (node.left, *node.comparators)):
            self._hit("compare", node)
        self.generic_visit(node)

    def visit_MatchValue(self, node: ast.MatchValue) -> None:
        if _is_id(node.value, self.ids):
            self._hit("match", node)
        self.generic_visit(node)

    def visit_Dict(self, node: ast.Dict) -> None:
        if any(_is_id(key, self.ids) for key in node.keys):
            self._hit("dict-key", node)
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        if _has_id(node.iter, self.ids):
            self._hit("iter-literal", node.iter)
        self.generic_visit(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        if _has_id(node.iter, self.ids):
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
        if not self.scope and _is_id(node.value, self.ids):
            self._hit("module-const", node)
        self.generic_visit(node)


def scan_source(relpath: str, source: str, ids: frozenset[str] | None = None) -> tuple[Counter[str], list[str]]:
    scanner = _Scanner(relpath, source.splitlines(), ids or _ids())
    scanner.visit(ast.parse(source))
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


def test_a_new_provider_joins_the_ratchet_through_the_vocabulary() -> None:
    from peerhub.core.peer_kinds import BUILTIN_PEER_KINDS

    assert set(BUILTIN_PEER_KINDS) <= _ids() and {"claude", "codex", "agy", "antigravity"} <= _ids()


@pytest.mark.skipif(not os.environ.get("PEERHUB_RATCHET_FREEZE"), reason="set PEERHUB_RATCHET_FREEZE=1 to shrink the allowlist")
def test_freeze_shrinks_the_allowlist() -> None:
    """`PEERHUB_RATCHET_FREEZE=1 python -m pytest tests/communication/package/test_provider_branch_ratchet.py -k freeze` rewrites
    the allowlist to the current counts. It refuses to add a key or raise a count (`=init` is for the very first freeze)."""
    found, escapes = scan_tree()
    old = _load()["leaks"] if os.environ["PEERHUB_RATCHET_FREEZE"] != "init" else {}
    grown = sorted(key for key in found if found[key] > old.get(key, 10**9))
    assert not grown, f"refusing to add or raise allowlist entries: {grown}"
    ALLOWLIST.write_text(json.dumps({"leaks": dict(sorted(found.items())), "escape_budget": len(escapes)}, indent=2) + "\n",
                         encoding="utf-8")
