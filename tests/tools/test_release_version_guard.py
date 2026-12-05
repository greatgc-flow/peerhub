"""Reject fixed versions in release calls that exercise the source checkout."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SEMVER = re.compile(r"v?[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?", re.ASCII)
FLOW = "tools.release_flow"
NOTES = "tools.release_notes"
CLI_MODULES = {FLOW, NOTES, "tools.release_ci"}
SUBPROCESS_CALLS = {f"subprocess.{name}" for name in ("run", "check_call", "check_output", "Popen")}
ROOT_SYMBOLS = {f"{FLOW}.ROOT", "tests.communication.harness.pkg_env.REPO"}
EXCEPTIONS = {
    ("tests/communication/e2e/test_cli_guide.py", "test_0_25_0_changelog_records_the_freeze_rule", "0.25.0"):
        "The freeze rule belongs to this historical changelog section.",
    ("tests/communication/e2e/test_cli_guide.py", "test_0_25_0_changelog_names_each_m1_change", "0.25.0"):
        "These M1 changes belong to this historical changelog section.",
    ("tests/communication/package/test_ci_local.py", "test_release_run_retires_ci_first_option", "0.30.5"):
        "The synthetic argv is rejected by argparse before the checkout is used.",
}

type Value = str | int | Path | tuple[Value, ...] | None


def argument(call: ast.Call, position: int | None, name: str) -> ast.expr | None:
    return next((kw.value for kw in call.keywords if kw.arg == name),
                call.args[position] if position is not None and position < len(call.args) else None)


def cli_version(argv: tuple[Value, ...]) -> Value:
    for index, token in enumerate(argv):
        if token == "--version":
            return argv[index + 1] if index + 1 < len(argv) else None
        if isinstance(token, str) and token.startswith("--version="):
            return token.removeprefix("--version=")
    return None


class VersionCalls(ast.NodeVisitor):
    """Resolve simple bindings within each scope without importing scanned modules."""

    def __init__(self, filename: Path, repo: Path) -> None:
        self.repo = repo
        self.filename = filename.relative_to(repo).as_posix()
        self.bindings: dict[str, Value] = {"__file__": filename}
        self.case = ""
        self.violations: list[str] = []

    def symbol(self, name: str) -> Path | str:
        return self.repo if name in ROOT_SYMBOLS else name

    def value(self, node: ast.expr | None) -> Value:
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, int)):
            return node.value
        if isinstance(node, ast.Name):
            return self.bindings.get(node.id)
        if isinstance(node, (ast.List, ast.Tuple)):
            items: list[Value] = []
            for item in node.elts:
                if isinstance(item, ast.Starred):
                    expanded = self.value(item.value)
                    if not isinstance(expanded, tuple):
                        return None
                    items.extend(expanded)
                else:
                    items.append(self.value(item))
            return tuple(items)
        if isinstance(node, ast.Attribute):
            base = self.value(node.value)
            if isinstance(base, Path) and node.attr == "parent":
                return base.parent
            if isinstance(base, str):
                return self.symbol(f"{base}.{node.attr}")
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "parents":
            base, index = self.value(node.value.value), self.value(node.slice)
            if isinstance(base, Path) and isinstance(index, int) and 0 <= index < len(base.parents):
                return base.parents[index]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            base, child = self.value(node.left), self.value(node.right)
            if isinstance(base, Path) and isinstance(child, str):
                return base / child
        if isinstance(node, ast.Call):
            if self.value(node.func) == "pathlib.Path.cwd":
                return self.repo
            if self.value(node.func) == "pathlib.Path" and node.args:
                part = self.value(node.args[0])
                if isinstance(part, (Path, str)) and len(node.args) == 1:
                    return Path(part)
            if isinstance(node.func, ast.Attribute):
                base = self.value(node.func.value)
                if isinstance(base, Path) and node.func.attr in {"absolute", "resolve"}:
                    return self.repo / base
                if base in {Path("CHANGELOG.md"), self.repo / "CHANGELOG.md"} and node.func.attr == "read_text":
                    return self.repo / "CHANGELOG.md"
        return None

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            top = alias.name.split(".")[0]
            self.bindings[alias.asname or top] = alias.name if alias.asname else top

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            self.bindings[alias.asname or alias.name] = self.symbol(f"{node.module}.{alias.name}")

    def visit_Assign(self, node: ast.Assign) -> None:
        self.generic_visit(node)
        value = self.value(node.value)
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.bindings[target.id] = value

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.generic_visit(node)
        if isinstance(node.target, ast.Name):
            self.bindings[node.target.id] = self.value(node.value)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        enclosing, previous_case = self.bindings, self.case
        self.bindings, self.case = enclosing.copy(), node.name
        args = node.args
        for param in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
            if param is not None:
                self.bindings[param.arg] = None
        self.generic_visit(node)
        self.bindings, self.case = enclosing, previous_case

    visit_AsyncFunctionDef = visit_FunctionDef

    def checkout(self, node: ast.expr | None, *, default: bool = False) -> bool:
        if node is None:
            return default
        root = self.value(node)
        if root == Path("."):
            # These mocked flow tests use "." as a stand-in and do not exercise release files there.
            return self.filename != "tests/communication/package/test_release_flow.py"
        return root == self.repo

    def visit_Call(self, node: ast.Call) -> None:
        name = self.value(node.func)
        version: Value = None
        if name == f"{FLOW}.ReleaseFlow" and self.checkout(argument(node, 1, "root")):
            version = self.value(argument(node, 0, "version"))
        elif name == f"{NOTES}.release_notes":
            if self.value(argument(node, 0, "text")) == self.repo / "CHANGELOG.md":
                version = self.value(argument(node, 1, "version"))
        elif name == f"{FLOW}.main" and self.checkout(argument(node, None, "root"), default=True):
            argv = self.value(argument(node, 0, "argv"))
            if isinstance(argv, tuple):
                version = cli_version(argv)
        elif name in SUBPROCESS_CALLS and self.checkout(argument(node, None, "cwd"), default=True):
            argv = self.value(argument(node, 0, "args"))
            if isinstance(argv, tuple) and len(argv) >= 3 and argv[1] == "-m" and argv[2] in CLI_MODULES:
                version = cli_version(argv[3:])
        if isinstance(version, str) and SEMVER.fullmatch(version):
            if (self.filename, self.case, version) not in EXCEPTIONS:
                self.violations.append(f"{self.filename}:{node.lineno}: use the checkout version instead of {version!r}")
        self.generic_visit(node)


def scan(source: str, filename: Path, repo: Path = REPO) -> list[str]:
    visitor = VersionCalls(filename, repo)
    visitor.visit(ast.parse(source, filename=visitor.filename))
    return visitor.violations


def test_release_calls_use_the_checkout_version() -> None:
    violations = [
        violation
        for directory in ("tests", "tools")
        for path in sorted((REPO / directory).rglob("*.py"))
        for violation in scan(path.read_text(encoding="utf-8"), path)
    ]
    assert not violations, "\n".join(violations)


@pytest.mark.parametrize(("code", "rejected"), [
    ('flow.ReleaseFlow("0.30.5", CHECKOUT, flow.run, lambda _: None)', True),
    ('repo = ROOT\nv = "1.2.3"\nflow.ReleaseFlow(root=repo, version=v, runner=runner, sleep=sleep)', True),
    ('flow.ReleaseFlow(__version__, ROOT, runner, sleep)', False),
    ('flow.ReleaseFlow("1.2.3", tmp_path, runner, sleep)', False),
    ('def test_fixture(ROOT):\n    flow.ReleaseFlow("1.2.3", ROOT, runner, sleep)', False),
    ('FromCheckout("1.2.3", CHECKOUT, runner, sleep)', True),
    ('flow.ReleaseFlow("1.2.3", flow.ROOT, runner, sleep)', True),
    ('repo = ROOT\nargs = ["run", "--version=1.2.3"]\nflow.main([*args, "--publish"], root=repo)', True),
    ('flow.main(["run", "--version", __version__])', False),
    ('flow.main(["run", "--version", "1.2.3"], root=tmp_path)', False),
    ('run([python, "-m", "tools.release_notes", "--version", "1.2.3"], cwd=ROOT)', True),
    ('run([python, "-m", "tools.release_notes", "--version", "1.2.3"], cwd=tmp_path)', False),
    ('text = (ROOT / "CHANGELOG.md").read_text()\nrelease_notes(text, "1.2.3")', True),
    ('release_notes("## [1.2.3]", "1.2.3")', False),
])
def test_scanner_distinguishes_checkout_calls_from_fixtures(code: str, rejected: bool) -> None:
    filename = REPO / "tests/tools/example.py"
    setup = (
        "from pathlib import Path\n"
        "from subprocess import run\n"
        "from peerhub import __version__\n"
        "from tools import release_flow as flow\n"
        "from tools.release_flow import ReleaseFlow as FromCheckout\n"
        "from tools.release_notes import release_notes\n"
        "from tests.communication.harness.pkg_env import REPO as CHECKOUT\n"
        "ROOT = Path(__file__).resolve().parents[2]\n"
    )
    diagnostics = scan(setup + code, filename)
    line = setup.count("\n") + code.count("\n") + 1
    assert [diagnostic.split(": ", 1)[0] for diagnostic in diagnostics] == (
        [f"tests/tools/example.py:{line}"] if rejected else []
    )
