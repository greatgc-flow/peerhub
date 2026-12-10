import json
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.cli.review import run_review_summary
from tools import release_flow


_EMPTY = "SAFETY: none\nPRE-EXISTING: none\nEDGE: none"


def _review(score: int, body: str = _EMPTY) -> str:
    return f"VERDICT: AGREE\nSCORE: {score}/100\nREPORT\n{body}\nEND REPORT"


def _summarize(monkeypatch, capsys, **reviews: str):
    def read_text(path: Path, *, encoding: str) -> str:
        assert encoding == "utf-8"
        return reviews[str(path)]

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", read_text)
        rc = run_review_summary(list(reviews))
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def test_two_files_two_lines(monkeypatch, capsys):
    assert _summarize(monkeypatch, capsys, a=_review(95), b=_review(91)) == (
        0, "a VERDICT AGREE SCORE 95 SAFETY 0 PRE 0 EDGE 0\nb VERDICT AGREE SCORE 91 SAFETY 0 PRE 0 EDGE 0\n", "",
    )


def test_second_review_invalid(monkeypatch, capsys):
    assert _summarize(monkeypatch, capsys, a=_review(95), b="malformed") == (
        2, "", "review_format_invalid\n",
    )


def test_empty_findings(monkeypatch, capsys):
    assert _summarize(monkeypatch, capsys, r=_review(95) + "\n") == (
        0, "r VERDICT AGREE SCORE 95 SAFETY 0 PRE 0 EDGE 0\n", "",
    )


def test_mixed_findings(monkeypatch, capsys):
    body = "SAFETY:\n1. defect\n  - continuation\nPRE-EXISTING:\n- prior defect\nEDGE:\n- edge"
    review = _review(89, body).replace("AGREE", "OBJECT").replace("\n", "\r\n")
    assert _summarize(monkeypatch, capsys, r=review) == (
        0, "r VERDICT OBJECT SCORE 89 SAFETY 1 PRE 1 EDGE 1\n", "",
    )


def test_verdict_and_reviewed_sha_in_text_and_json(monkeypatch, capsys):
    sha = "a1b2c3d4e5f6789012345678901234567890abcd"
    body = f"SAFETY: none\nPRE-EXISTING: none\nEDGE:\n- The prior review had SHA: {'b' * 40}\nReviewed-SHA: {sha}"
    content = _review(95, body).replace("AGREE", "OBJECT")

    def read_text(path: Path, *, encoding: str) -> str:
        assert encoding == "utf-8"
        return content

    monkeypatch.setattr(Path, "read_text", read_text)
    assert run_review_summary(["review.txt"]) == 0
    assert capsys.readouterr().out == f"review.txt VERDICT OBJECT SCORE 95 SAFETY 0 PRE 0 EDGE 1 SHA {sha}\n"
    assert run_review_summary(["review.txt"], json_output=True) == 0
    row, = json.loads(capsys.readouterr().out)
    assert row["verdict"] == "OBJECT" and row["reviewed_sha"] == sha


@pytest.mark.parametrize(("trailer", "reason"), [
    pytest.param("\nReviewed-SHA: " + "A" * 40, None, id="match"),
    pytest.param("", "missing or invalid Reviewed-SHA line", id="missing"),
    pytest.param("\nReviewed-SHA:", "missing or invalid Reviewed-SHA line", id="empty"),
    pytest.param("\nSHA: " + "a" * 40, "missing or invalid Reviewed-SHA line", id="legacy-label"),
    pytest.param("\nReviewed-SHA: " + "a" * 7, "found " + "a" * 7, id="abbreviated"),
    pytest.param("\nReviewed-SHA: " + "b" * 40, "found " + "b" * 40, id="stale"),
])
def test_review_summary_expected_sha(monkeypatch, capsys, trailer, reason):
    sha = "a" * 40
    findings = _EMPTY.replace("EDGE: none", f"EDGE:\n- The brief mentioned Reviewed-SHA: {sha}")
    reviews = {
        "first": _review(95, _EMPTY + f"\nReviewed-SHA: {sha}"),
        "second": _review(91, findings + trailer),
        "second.json": json.dumps({"note": f"Reviewed-SHA: {sha}"}),
    }
    monkeypatch.setattr(Path, "read_text", lambda path, **kw: reviews[str(path)])
    rc = main(["review", "summary", "first", "second", "--expect-sha", sha, "--json"])
    out, err = capsys.readouterr()
    if reason is None:
        assert rc == 0 and not err
        assert [(row["path"], row["reviewed_sha"]) for row in json.loads(out)] == [("first", sha), ("second", sha)]
    else:
        assert (rc, out) == (2, "")
        assert err == f"[review_sha_unverified] second: expected Reviewed-SHA {sha}, {reason}\n"


def test_review_summary_rejects_invalid_expected_sha(capsys):
    assert main(["review", "summary", "unused", "--expect-sha", "HEAD"]) == 2
    assert capsys.readouterr() == ("", "[invalid_arguments] --expect-sha requires exactly 40 hexadecimal digits\n")
    assert main(["review", "summary", "unused", "--expect-sha", "a" * 7]) == 2
    assert capsys.readouterr() == ("", "[invalid_arguments] --expect-sha requires exactly 40 hexadecimal digits\n")


def test_review_summary_rejects_duplicate_sha_lines(monkeypatch, capsys):
    sha = "a" * 40
    body = f"{_EMPTY}\nReviewed-SHA: {'b' * 40}\nReviewed-SHA: {sha}"
    monkeypatch.setattr(Path, "read_text", lambda path, **kw: _review(95, body))
    assert main(["review", "summary", "unused", "--expect-sha", sha]) == 2
    assert capsys.readouterr() == ("", "review_format_invalid\n")


def test_review_score_out_of_range(monkeypatch, capsys):
    assert _summarize(monkeypatch, capsys, r=_review(101)) == (2, "", "review_format_invalid\n")


def test_malformed_review(monkeypatch, capsys):
    assert _summarize(monkeypatch, capsys, r="SCORE: 95/100") == (2, "", "review_format_invalid\n")


@pytest.mark.parametrize("body", [
    "PRE-EXISTING: none\nEDGE: none",
    "SAFETY: none\nEDGE: none\nPRE-EXISTING: none",
    "SAFETY: none\n" + _EMPTY,
    _EMPTY + "\nunclassified text",
    "SAFETY:\n- \nPRE-EXISTING: none\nEDGE: none",
    "SAFETY:\n  orphan continuation\n- item\nPRE-EXISTING: none\nEDGE: none",
])
def test_invalid_findings(monkeypatch, capsys, body):
    assert _summarize(monkeypatch, capsys, r=_review(95, body)) == (2, "", "review_format_invalid\n")


def test_pyright_zero_at_column_zero():
    assert release_flow.parse_tool_summary("pyright", 0, "0 errors, 0 warnings, 0 informations") == "passed"


def test_pytest_summary_with_failures():
    assert release_flow.parse_tool_summary("pytest", 0, "3 failed, 10 passed in 1.2s") == "failed"


def test_missing_tool_summary():
    assert release_flow.parse_tool_summary("pyright", 0, "") == "unknown"


def test_pytest_nonzero():
    assert release_flow.parse_tool_summary("pytest", 1, "10 passed in 1.2s") == "failed"


def test_pytest_equals_delimiters():
    assert release_flow.parse_tool_summary("pytest", 0, "===== 10 passed in 1.2s =====") == "passed"


def test_two_summaries_unknown():
    assert release_flow.parse_tool_summary("pytest", 0, "10 passed in 1.2s\n3 failed in 0.5s") == "unknown"


def test_release_writer_doc_fixture():
    root = Path(__file__).resolve().parents[3]
    doc = (root / "docs/release-workflow.md").read_text(encoding="utf-8")
    _, heading, section = doc.partition("\n## Release cross-check\n")
    assert heading
    section = section.split("\n## ", 1)[0]
    for instruction in (
        "one writable effort lane per SAFETY fix", "attach the original review",
        "independent recheck", "the lead does not edit source",
    ):
        assert instruction in section
