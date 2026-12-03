"""R-config-upward-discovery: JSON plan config provenance."""
import json

from peerhub.cli.app import main
from tests.communication.diag.test_diag_plan_339 import _report


def test_plan_lists_discovered_and_missing_config_files(tmp_path, monkeypatch, capsys):
    owner_file = tmp_path / ".peerhub" / "config" / "models.toml"
    owner_file.parent.mkdir(parents=True)
    owner_file.write_text('[dispatch]\nexclude_peers = ["cx"]\n', encoding="utf-8")
    global_home = tmp_path / "global"
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(global_home))
    caller = tmp_path / "src"
    caller.mkdir()
    monkeypatch.chdir(caller)
    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", lambda *a, **kw: _report())

    assert main(["--db", __file__, "diag", "--plan", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["config_files"] == [
        {"layer": "global", "path": str(global_home / "models.toml"), "exists": False},
        {"layer": "workspace", "path": str(owner_file), "exists": True},
    ]
    assert data["exclude_peers"] == {"cx": [str(owner_file)]}
