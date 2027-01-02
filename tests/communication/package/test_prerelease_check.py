"""Pin the read-only pre-release review report with a fake tools.cli_surface."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from peerhub.core.load_limits import ResourceSample
from peerhub.extensions import quota_probes
from peerhub.extensions.adapters import common, profiles
from peerhub.extensions.adapters.process import ProcessResult
from tools import cli_surface, prerelease_check, provider_probe
from tools.prerelease_check import Report, SurfaceRun

pytestmark = pytest.mark.package

CHECK_OUTPUT = (
    "cx: version 0.176.0 -> 0.177.1\n"
    "cx exec: help changed\n"
    "cx exec: - flag --sandbox <MODE>\n"
    "cx exec: + flag --web-search\n"
    "USED-BY\n"
    "cx exec: - flag --sandbox <MODE> (peerhub/extensions/adapters/cx.py)\n"
)


def test_launch_probes_omit_breach_history(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profiles, "read_launch_probe_results", lambda: {
        "ag": {
            "read_only_breaches": {"records": {}, "clears": {}},
            "read_only_tools": {"status": "PASS", "checked_at": "today", "evidence": "verified"},
        },
    })

    assert prerelease_check.launch_probes() == [("ag.read_only_tools", "PASS", "today", "verified")]


@pytest.mark.parametrize("outcomes, expected", [
    ((True, False), "match"),
    ((True, True), "timed_out"),
    ((False,), "exit 1"),
])
def test_provider_versions_retries_only_timeouts(monkeypatch, outcomes, expected):
    calls = []
    results = iter(outcomes)

    def fake_probe(base, args, *, timeout_s, **kwargs):
        assert args == ["--version"]
        calls.append(timeout_s)
        timed_out = next(results)
        return ProcessResult(1, None if timed_out else (1 if expected == "exit 1" else 0),
                             b"agy 1.2.3", b"", timed_out, False, 0)

    monkeypatch.setattr(profiles, "packaged_defaults_meta", lambda: {"observed_versions": {"ag": "1.2.3"}})
    monkeypatch.setattr(quota_probes, "real_command", lambda peer: ["fake"])
    monkeypatch.setattr(common, "probe_cli", fake_probe)
    monkeypatch.setattr(provider_probe, "read_resources", lambda: ResourceSample(cpu_busy_pct=100))
    rows = prerelease_check.provider_versions(False)
    report = prerelease_check.render(_report(versions=rows))
    assert expected in rows[0][-1]
    if expected == "timed_out":
        assert "timed_out (60s per attempt, CPU 100% when sampled)" in report
    assert calls == [60] * len(outcomes)


def test_cli_surface_check_and_status_are_reused_with_used_by_impacts(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_main(argv: list[str]) -> int:
        calls.append(argv)
        print(CHECK_OUTPUT if argv == ["check"] else "cx: version 0.176.0 -> 0.177.1", end="\n")
        return 1

    monkeypatch.setattr(cli_surface, "main", fake_main)
    status, check = (prerelease_check.run_cli_surface(command) for command in ("status", "check"))
    assert calls == [["status"], ["check"]]
    assert status.result == "changed" and status.changes == ["cx: version 0.176.0 -> 0.177.1"]
    assert check.changes[-1] == "cx exec: + flag --web-search"
    assert check.used_by == ["cx exec: - flag --sandbox <MODE> (peerhub/extensions/adapters/cx.py)"]

    text = prerelease_check.render(_report(cli_surface=[status, check]))
    assert "| `python -m tools.cli_surface check` | changed |" in text
    assert "```text\ncx: version 0.176.0 -> 0.177.1\ncx exec: help changed\n" in text
    assert "- cx exec: - flag --sandbox <MODE> (peerhub/extensions/adapters/cx.py)" in text
    assert "python -m tools.cli_surface update" in text

    unused = SurfaceRun("check", 1, ("cc (root): help changed", "USED-BY", "(no matching adapter or profile tokens)"))
    assert unused.used_by == [] and "- none (no changed token" in prerelease_check.render(_report(cli_surface=[unused]))
    failed = SurfaceRun("check", 2, ("cli_surface: ag: executable not found",))
    assert "| scan error (exit 2) |" in prerelease_check.render(_report(cli_surface=[failed]))


def _report(**changes: object) -> Report:
    values: dict[str, object] = dict(
        version="1.2.3", since="v1.2.2", head="a" * 40, generated="2026-12-12T00:00:00+00:00",
        versions=[("cc", "2.1.345", "2.1.340", "drift"), ("ag", None, "1.0.0", "CLI not found")],
        cli_surface=[SurfaceRun("status", 0, ()), SurfaceRun("check", 0, ())],
        surface=[("help/ask.txt", "changed", "-a\n+b\n")], sources=["peerhub/cli/ask_cmd.py"],
        fragments=[("977-checklist.md", "- Added a check.")], probes=[("cc.restricted", "PASS", "2026-12-01", "PONG | ok")])
    values.update(changes)
    return Report(**values)  # pyright: ignore[reportArgumentType]


def test_report_rendering_lists_mechanical_results_and_open_boxes() -> None:
    binding = {"head": "a" * 40, "receipt_sha256": "b" * 64}
    text = prerelease_check.render(_report(), receipt_sha256=binding["receipt_sha256"])
    assert "Version: 1.2.3\nSince: v1.2.2\n" in text
    assert "| cc | 2.1.345 | 2.1.340 | drift |" in text and "| ag | UNKNOWN | 1.0.0 | CLI not found |" in text
    assert "| `python -m tools.cli_surface status` | unchanged |" in text and "USED-BY impacts" not in text
    assert "| help/ask.txt | changed |" in text and "`peerhub/cli/ask_cmd.py`" in text
    assert "- `977-checklist.md`: - Added a check." in text
    assert "| cc.restricted | PASS | 2026-12-01 | PONG \\| ok |" in text
    boxes = re.findall(r"^- \[ \] ([\w-]+):", text, re.MULTILINE)
    assert boxes == [key for key, _, _ in prerelease_check.JUDGMENT_ITEMS]
    assert "(sign-off: lead + one independent peer)" in text
    assert prerelease_check.signoff_errors(text, "1.2.3", **binding) == [f"judgment item {key} is not ticked" for key in boxes]
    assert prerelease_check.signoff_errors(text.replace("- [ ] ", "- [x] "), "1.2.3", **binding) == []
    assert prerelease_check.signoff_errors(text.replace("- [ ] ", "- [X] "), "1.2.4", **binding) == [
        "report Version does not match 1.2.4"]

    empty = prerelease_check.render(_report(surface=None, sources=[], fragments=[], probes=[]))
    assert "No golden CLI snapshot at v1.2.2" in empty and "Changed CLI and guidance sources: none" in empty
    assert "### Pending changelog fragments\n\nNone." in empty and "peerhub probe --live --only PEER.OPTION" in empty
    assert "No help or explain output changed." in prerelease_check.render(_report(surface=[]))


def test_prerelease_report_records_receipt_digest(monkeypatch, capsys) -> None:
    monkeypatch.setattr(prerelease_check, "collect", lambda *args, **kwargs: _report())
    digest = "b" * 64
    assert prerelease_check.main(["--offline", "--since", "v1.2.2", "--receipt-sha256", digest]) == 0
    assert f"Head: {'a' * 40}\nReceipt SHA256: {digest}\n" in capsys.readouterr().out


def test_report_lists_prepared_notes_and_pending_fragments(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from tools import cli_snapshot

    changes = {
        "explain/exclusive_root_refused.txt": "Explain how to clone into an exclusive root.",
        "help/observation-refresh.txt": "Document the observation refresh timeout.",
        "help/monitor.txt": "Clarify which monitor options control automatic refresh.",
    }
    (tmp_path / "CHANGELOG.md").write_text(
        "## [Unreleased]\n\n## [1.2.3] - 2027-01-02\n\n"
        + "".join(f"- {note}\n" for note in changes.values())
        + "\n## [1.2.2] - 2027-01-01\n\n- Older release note.\n", encoding="utf-8",
    )
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "changelog.d" / "pending.md").write_text("- A pending release note.\n", encoding="utf-8")
    monkeypatch.setattr(prerelease_check, "golden_at", lambda root, tag: dict.fromkeys(changes, "old help"))
    monkeypatch.setattr(prerelease_check, "git", lambda root, *args: b"HEADSHA\n" if args[0] == "rev-parse" else b"")
    monkeypatch.setattr(prerelease_check, "launch_probes", lambda: [])
    monkeypatch.setattr(cli_snapshot, "capture", lambda: changes)

    text = prerelease_check.render(prerelease_check.collect(tmp_path, "v1.2.2", "1.2.3", offline=True))
    section4 = text.split("## 4. ")[1].split("## 5. ")[0]
    for name, note in changes.items():
        assert f"| {name} | changed |" in text
        assert f"- {note}" in section4
    assert "Older release note." not in section4
    assert "A pending release note." in section4
    assert "matches a changelog entry or pending fragment in section 4" in text


@pytest.mark.parametrize("change", ["dirty_before", "dirty_after", "head_changed"])
def test_report_requires_clean_checkout_and_stable_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], change: str,
) -> None:
    from tools import cli_snapshot

    captured = False

    def capture() -> dict[str, str]:
        nonlocal captured
        captured = True
        return {"help/a.txt": "new help"}

    def git(root: Path, *args: str) -> bytes:
        if args[0] == "status":
            if change == "dirty_before" or (captured and change == "dirty_after"):
                return b" M peerhub/cli/ask_cmd.py\n"
        if args[0] == "rev-parse":
            return b"new-head\n" if captured and change == "head_changed" else b"original-head\n"
        return b""

    (tmp_path / "CHANGELOG.md").write_text("## [Unreleased]\n", encoding="utf-8")
    monkeypatch.setattr(prerelease_check, "ROOT", tmp_path)
    monkeypatch.setattr(prerelease_check, "golden_at", lambda root, tag: {"help/a.txt": "old help"})
    monkeypatch.setattr(prerelease_check, "launch_probes", lambda: [])
    monkeypatch.setattr(prerelease_check, "git", git)
    monkeypatch.setattr(cli_snapshot, "capture", capture)

    output = tmp_path / "report.md"
    assert prerelease_check.main(["--offline", "--since", "v1.2.2", "--out", str(output)]) == 2
    diagnostic = "HEAD changed" if change == "head_changed" else "clean checkout"
    assert diagnostic in capsys.readouterr().err
    assert captured == (change != "dirty_before")
    assert not output.exists()


def test_surface_diff_and_offline_collect(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rows = prerelease_check.surface_diff({"help/a.txt": "x\n", "help/gone.txt": "y\n", "help/same.txt": "z\n"},
                                         {"help/a.txt": "x2\n", "help/new.txt": "n\n", "help/same.txt": "z\n"})
    assert [(name, status) for name, status, _ in rows] == [
        ("help/a.txt", "changed"), ("help/gone.txt", "removed"), ("help/new.txt", "added")]

    from tools import cli_snapshot
    (tmp_path / "CHANGELOG.md").write_text("## [Unreleased]\n", encoding="utf-8")
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "changelog.d" / "1-x.md").write_text("- Note.\n", encoding="utf-8")
    monkeypatch.setattr(prerelease_check, "golden_at", lambda root, tag: {"help/a.txt": "x\n"})
    monkeypatch.setattr(prerelease_check, "git", lambda root, *args, **kw: b"HEADSHA\n" if args[0] == "rev-parse" else b"")
    monkeypatch.setattr(prerelease_check, "launch_probes", lambda: [])
    monkeypatch.setattr(cli_snapshot, "capture", lambda: {"help/a.txt": "x\n"})

    def forbidden(_command: str) -> SurfaceRun:
        raise AssertionError("offline collection ran a provider CLI")

    report = prerelease_check.collect(tmp_path, "v1.0.0", "1.0.1", offline=True, surface_runner=forbidden)
    assert report.head == "HEADSHA" and report.surface == [] and report.fragments == [("1-x.md", "- Note.")]
    assert report.prepared_notes == ""
    assert [(run.command, run.result) for run in report.cli_surface] == [
        ("status", "not run (--offline)"), ("check", "not run (--offline)")]
    assert all(result == "offline" for *_, result in report.versions)
