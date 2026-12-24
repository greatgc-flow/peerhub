"""Require an issue-backed reason for every skip marker."""
from pathlib import Path
import ast
import re


MARKERS = {"skip", "skipif", "xfail", "flaky"}
ISSUE = re.compile(r"(?:#\d+|https?://[^\s]+/issues/\d+)")
PLATFORM = re.compile(r"\b(?:POSIX|Windows)(?:[- ]only)?\b|\brequires (?:Git|ripgrep) on PATH\b", re.IGNORECASE)
CEILING = 39  # 29 on each side of the agro + scratch merge, one new skip each; #1188 real embedded-layout copy; #1201 real Windows probe job; #1213 Windows-only Low-integrity launch tests and host checks; #1301 Windows-only exclusive folder tests and its real-Codex test; Windows-only real file lock test for --response-out; #997 Windows-only --read-dir tests; #987 Windows-only peerhub download --to tests
# Existing environment/opt-in skips with no matching issue in local history.
ALLOWLIST = {
    # NOT FIXED: no matching issue reference in the local changelog or docs.
    ("tests/communication/adapters/test_recorded_error_classes.py", "needs a Korean OEM code page host"),
    ("tests/communication/live/test_ask_measurements.py", "four-call selector matrix requires PEERHUB_SESSION_SELECTION_LIVE=1"),
    ("tests/communication/package/test_provider_branch_ratchet.py", "set PEERHUB_RATCHET_FREEZE=1 to shrink the allowlist"),
    ("tests/communication/package/test_py311_fstring_quotes.py", "tokenize has no FSTRING_START (3.11 itself rejects such files)"),
    ("tests/communication/test_batch_run.py", "case-insensitive paths"),
}


def _marker_reason(node):
    for keyword in node.keywords:
        if keyword.arg == "reason" and isinstance(keyword.value, ast.Constant):
            return keyword.value.value if isinstance(keyword.value.value, str) else ""
    for arg in node.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
    return ""


def _marker_calls(source):
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (isinstance(func, ast.Attribute) and func.attr in MARKERS and
                isinstance(func.value, ast.Attribute) and func.value.attr == "mark"):
            yield node


def test_skip_markers_are_issue_backed_or_explicit_platform_skips():
    root = Path(__file__).resolve().parents[3]
    violations = []
    count = 0
    for path in (root / "tests").rglob("*.py"):
        for node in _marker_calls(path.read_text(encoding="utf-8")):
            count += 1
            reason = _marker_reason(node)
            if ISSUE.search(reason):
                continue
            if node.func.attr in {"skip", "skipif"} and PLATFORM.search(reason):
                continue
            if (path.relative_to(root).as_posix(), reason) in ALLOWLIST:
                continue
            violations.append(f"{path.relative_to(root)}:{node.lineno}: {reason!r}")
    assert count <= CEILING, f"skip marker count {count} exceeds pinned ceiling {CEILING}"
    assert not violations, "skip marker reasons need an issue or explicit platform reason:\n" + "\n".join(violations)


def test_skip_reason_policy_pins_issue_and_platform_exceptions():
    missing = list(_marker_calls("""import pytest
flag = True
def case():
    pass
case = pytest.mark.skipif(flag, reason="needs a host")(case)"""))
    issue = list(_marker_calls("""import pytest
def case():
    pass
case = pytest.mark.xfail(reason="tracked #922")(case)"""))
    platform = list(_marker_calls("""import pytest
flag = True
def case():
    pass
case = pytest.mark.skipif(flag, reason="POSIX only")(case)"""))
    assert len(missing) == 1 and not ISSUE.search(_marker_reason(missing[0]))
    assert _marker_reason(issue[0]) == "tracked #922"
    assert _marker_reason(platform[0]) == "POSIX only"
    assert len(ALLOWLIST) <= 5


def test_ci_allowed_skip_reasons_match_their_markers():
    """verify-and-merge-shards admits a skip only by its exact reason, so a reworded marker must move with it."""
    from tools.ci_platform import ALLOWED_SKIPS

    root = Path(__file__).resolve().parents[3]
    stale = []
    for node, reason in ALLOWED_SKIPS.items():
        path, _, name = node.partition("::")
        source = (root / path).read_text(encoding="utf-8")
        marks = re.search(r"((?:@pytest\.mark\.[^\n]*\n)+)(?:async )?def " + re.escape(name.split("[")[0]) + r"\b", source)
        if marks is None or reason not in marks.group(1):
            stale.append(f"{node}: {reason!r}")
    assert not stale, "ALLOWED_SKIPS reasons no longer match their markers:\n" + "\n".join(stale)
