"""Check machine stdout and diagnostic separation at the ask entry point."""
import json

from peerhub._reply_completeness import reply_evidence
from peerhub.cli.app import main
from peerhub.core import load_limits
from peerhub.extensions import ask


def test_windows_path_and_cpu_notice(monkeypatch, capfdbinary):
    path = r"C:\users\lane"
    asks = []

    def deliver(*args, launch_gate, **options):
        asks.append(options["workspace"])
        launch_gate(lambda low_ram: object())
        return dict(status="delivered", certainty="TERMINAL", record_id="rec-000000000001",
                    requested_record_id="rec-000000000001", response=path,
                    **reply_evidence(terminal=True, answer_loss=False))

    monkeypatch.setattr(ask, "ask", deliver)
    monkeypatch.setattr(load_limits, "read_resources", lambda: load_limits.ResourceSample(16 * 1024**3, 90, 8))
    assert main(["--db", "unused-b18.db", "ask", "cx", "fixture", "--workspace", path, "--json"]) == 0
    captured = capfdbinary.readouterr()
    payload = json.loads(captured.out)
    assert payload["response"] == path
    assert payload["stderr"] == "Warning: CPU load 90.0% is at or above warning level 80%. Starting ask."
    assert captured.err == b""
    assert asks == [path]
