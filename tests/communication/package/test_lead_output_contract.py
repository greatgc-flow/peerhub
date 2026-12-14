import json
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.cli.review import run_review_summary
from peerhub.extensions.batch import parse_review_receipt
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
        2, "", "[review_format_invalid] b:1: 'malformed'; next: expected VERDICT: AGREE or VERDICT: OBJECT\n",
    )


def test_empty_findings(monkeypatch, capsys):
    assert _summarize(monkeypatch, capsys, r=_review(95) + "\n") == (
        0, "r VERDICT AGREE SCORE 95 SAFETY 0 PRE 0 EDGE 0\n", "",
    )


@pytest.mark.parametrize("review", [
    "```\n" + _review(95) + "\n```\n",
    "```text\n" + _review(95) + "\n```",
    _review(95, _EMPTY.replace("SAFETY: none", "SAFETY:\nnone")),
])
def test_summary_accepts_review_variants(monkeypatch, capsys, review):
    assert _summarize(monkeypatch, capsys, r=review) == (
        0, "r VERDICT AGREE SCORE 95 SAFETY 0 PRE 0 EDGE 0\n", "",
    )


def test_batch_receipt_still_requires_an_unfenced_frame():
    body = "SAFETY:\n- blocker"
    frame = _review(95, body)
    assert parse_review_receipt(frame) == ("AGREE", 95, body, True)
    assert parse_review_receipt(f"```\n{frame}\n```") is None


@pytest.mark.parametrize(("review", "location", "expected"), [
    (_review(95).replace("AGREE", "APPROVE"), "1: 'VERDICT: APPROVE'", "VERDICT: AGREE or VERDICT: OBJECT"),
    ("```\n" + _review(95).replace("95/100", "8/10") + "\n```", "3: 'SCORE: 8/10'",
     "SCORE: N/100 (integer N from 0 to 100)"),
    ("```\n" + _review(95), "9: <end of file>", "a closing ``` on its own line"),
    ("```\n" + _review(95) + "\n```\nextra", "10: 'extra'", "end of file after the closing ```"),
    (_review(95, _EMPTY.replace("SAFETY: none", "SAFETY:\nnone\n- finding")), "6: '- finding'",
     "PRE-EXISTING: none or PRE-EXISTING: followed by findings"),
    (_review(95).removesuffix("\nEND REPORT"), "7: <end of file>", "END REPORT"),
    (_review(95, _EMPTY.replace("EDGE: none", "EDGE:\n- **VERDICT: AGREE**")),
     "7: '- **VERDICT: AGREE**'", "a finding without a nested review marker"),
])
def test_summary_reports_source_line(monkeypatch, capsys, review, location, expected):
    assert _summarize(monkeypatch, capsys, r=review) == (
        2, "", f"[review_format_invalid] r:{location}; next: expected {expected}\n",
    )


def test_summary_unreadable_file(monkeypatch, capsys):
    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(Path, "read_text", missing)
    assert run_review_summary(["missing.txt"]) == 2
    assert capsys.readouterr() == (
        "", "[review_format_invalid] missing.txt: cannot read review; next: provide a readable UTF-8 review file\n",
    )


def test_summary_requires_paths(capsys):
    assert run_review_summary([]) == 2
    assert capsys.readouterr() == ("", "[invalid_arguments] next: provide at least one review path\n")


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
    assert capsys.readouterr() == ("", f"[review_format_invalid] unused:8: 'Reviewed-SHA: {sha}'; next: expected END REPORT\n")


_SHA_A = "a" * 40


def _wrapped(outer_verdict="AGREE", inner_verdict="AGREE", outer_sha=_SHA_A, inner_sha=_SHA_A, outer_score=95):
    inner = _review(95, f"{_EMPTY}\nReviewed-SHA: {inner_sha}").replace("AGREE", inner_verdict, 1)
    tail = f"\nReviewed-SHA: {outer_sha}" if outer_sha else ""
    return f"VERDICT: {outer_verdict}\nSCORE: {outer_score}/100\nREPORT\n{inner}{tail}\nEND REPORT"


def test_summary_accepts_double_wrapped_frame(monkeypatch, capsys):
    monkeypatch.setattr(Path, "read_text", lambda path, **kw: _wrapped())
    assert main(["review", "summary", "r", "--expect-sha", _SHA_A, "--json"]) == 0
    row, = json.loads(capsys.readouterr().out)
    assert (row["verdict"], row["score"], row["reviewed_sha"]) == ("AGREE", 95, _SHA_A)


@pytest.mark.parametrize("kwargs", [
    dict(outer_verdict="OBJECT"), dict(inner_verdict="OBJECT"), dict(outer_score=90),
    dict(outer_sha="b" * 40), dict(inner_sha="b" * 40), dict(outer_sha=""),
])
def test_summary_rejects_conflicting_double_wrapped_frame(monkeypatch, capsys, kwargs):
    monkeypatch.setattr(Path, "read_text", lambda path, **kw: _wrapped(**kwargs))
    assert main(["review", "summary", "r", "--expect-sha", _SHA_A]) == 2
    assert capsys.readouterr().err.startswith("[review_format_invalid] r:")


def test_review_score_out_of_range(monkeypatch, capsys):
    assert _summarize(monkeypatch, capsys, r=_review(101)) == (
        2, "", "[review_format_invalid] r:2: 'SCORE: 101/100'; next: expected SCORE: N/100 (integer N from 0 to 100)\n",
    )


def test_malformed_review(monkeypatch, capsys):
    assert _summarize(monkeypatch, capsys, r="SCORE: 95/100") == (
        2, "", "[review_format_invalid] r:1: 'SCORE: 95/100'; next: expected VERDICT: AGREE or VERDICT: OBJECT\n",
    )


@pytest.mark.parametrize("body", [
    "PRE-EXISTING: none\nEDGE: none",
    "SAFETY: none\nEDGE: none\nPRE-EXISTING: none",
    "SAFETY: none\n" + _EMPTY,
    _EMPTY + "\nunclassified text",
    "SAFETY:\n- \nPRE-EXISTING: none\nEDGE: none",
    "SAFETY:\n  orphan continuation\n- item\nPRE-EXISTING: none\nEDGE: none",
])
def test_invalid_findings(monkeypatch, capsys, body):
    rc, out, err = _summarize(monkeypatch, capsys, r=_review(95, body))
    assert (rc, out) == (2, "")
    assert err.startswith("[review_format_invalid] r:") and "; next: expected " in err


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
