"""R-config-upward-discovery: owner configuration discovery and dispatch."""
import json
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.cli.store_select import DEFAULT_DB_PATH, StoreSelection, select_store
from peerhub.extensions.adapters.profiles import dispatch_exclusions, profile_config_paths
from tests.conftest import bound_discovery_root

pytestmark = pytest.mark.usefixtures("bound_discovery_to_tmp_path")


def _write_policy(root: Path, peer: str) -> Path:
    path = root / ".peerhub" / "config" / "models.toml"
    path.parent.mkdir(parents=True)
    path.write_text(f'[dispatch]\nexclude_peers = ["{peer}"]\n', encoding="utf-8")
    return path


@pytest.mark.parametrize("linked", [False, True], ids=["subfolder", "linked-worktree"])
def test_ask_enforces_discovered_ban(tmp_path, monkeypatch, capsys, linked):
    root = tmp_path / "main checkout"
    owner_file = _write_policy(root, "cx")
    checkout = root
    if linked:
        checkout = tmp_path / "linked checkout"
        checkout.mkdir()
        metadata = root / ".git" / "worktrees" / "linked"
        metadata.mkdir(parents=True)
        (checkout / ".git").write_text(f"gitdir: {metadata}\n", encoding="utf-8")
        (metadata / "commondir").write_text("../..\n", encoding="utf-8")
    subfolder = checkout / "src"
    subfolder.mkdir()
    monkeypatch.chdir(subfolder)

    def forbid_process(*args, **kwargs):
        pytest.fail("config discovery and a refused ask must not start a process")

    monkeypatch.setattr("subprocess.Popen", forbid_process)
    db = root / DEFAULT_DB_PATH
    db.touch()
    assert select_store(DEFAULT_DB_PATH, use_env=False, allow_process=False).path == str(db)
    assert main(["--db", str(db), "ask", "cx", "hello", "--json"]) == 2
    result = capsys.readouterr()
    assert json.loads(result.out)["error"]["code"] == "dispatch_excluded"
    assert str(owner_file) in result.err


def test_nearest_workspace_file_wins(tmp_path, monkeypatch):
    _write_policy(tmp_path, "cx")
    nearest = _write_policy(tmp_path / "nested", "ag")
    caller = tmp_path / "nested" / "src"
    caller.mkdir()
    monkeypatch.chdir(caller)
    assert profile_config_paths(caller)[1] == ("workspace", nearest)
    assert dispatch_exclusions(caller) == {"ag": [nearest]}


def test_missing_workspace_file_keeps_local_candidate(tmp_path, monkeypatch):
    workspace = tmp_path / "empty"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    global_home = tmp_path / "global"
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(global_home))
    assert profile_config_paths(workspace) == [
        ("global", global_home / "models.toml"),
        ("workspace", workspace / ".peerhub" / "config" / "models.toml"),
    ]
    assert dispatch_exclusions(workspace) == {}


def test_batch_new_workspace_inherits_main_worktree_timeout(tmp_path, monkeypatch, capsys):
    root, checkout = tmp_path / "main", tmp_path / "linked"
    checkout.mkdir()
    metadata = root / ".git" / "worktrees" / "linked"
    metadata.mkdir(parents=True)
    (checkout / ".git").write_text(f"gitdir: {metadata}\n", encoding="utf-8")
    (metadata / "commondir").write_text("../..\n", encoding="utf-8")
    config = root / ".peerhub/config/models.toml"
    config.parent.mkdir(parents=True)
    config.write_text("[ask_timeouts.review]\ntotal_seconds = 900\n", encoding="utf-8")
    prompt = checkout / "prompt.txt"
    prompt.write_text("Review", encoding="utf-8")
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "global"))
    monkeypatch.chdir(checkout)
    db = checkout / ".peerhub/core.db"
    assert not (db.parent / "work").exists()
    assert main(["--db", str(db), "batch", "run", "--to", "cx", "--prompt-file", str(prompt),
                 "--batch-id", "review", "--max-parallel", "1", "--dry-run", "--json"]) == 0
    policy = json.loads(capsys.readouterr().out)["tasks"][0]["timeout_policy"]
    assert policy["total_seconds"] == 900
    assert policy["sources"]["total_seconds"]["file"] == str(config)
    (root / DEFAULT_DB_PATH).touch()
    missing = checkout / "missing"
    selection = select_store(DEFAULT_DB_PATH, use_env=False, workspace_root=missing, allow_process=False)
    assert selection.source == "default" and selection.path == str(missing / DEFAULT_DB_PATH)


def test_store_select_allow_process_missing_workspace_root(tmp_path):
    import subprocess

    main_repo = tmp_path / "main"
    checkout = tmp_path / "linked"
    main_repo.mkdir()
    subprocess.run(["git", "init"], cwd=main_repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=main_repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=main_repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "--allow-empty", "-m", "init"], cwd=main_repo, check=True, capture_output=True)
    subprocess.run(["git", "worktree", "add", str(checkout)], cwd=main_repo, check=True, capture_output=True)

    config = main_repo / ".peerhub" / "config" / "models.toml"
    config.parent.mkdir(parents=True)
    config.write_text("[ask_timeouts.review]\ntotal_seconds = 900\n", encoding="utf-8")
    (main_repo / DEFAULT_DB_PATH).touch()

    missing = checkout / "missing"
    assert profile_config_paths(missing)[1] == ("workspace", config)
    assert select_store(DEFAULT_DB_PATH, use_env=False, workspace_root=missing, allow_process=True) == StoreSelection(
        str((missing / DEFAULT_DB_PATH).resolve()), "default"
    )


def test_bound_discovery_ignores_ancestor_store_and_config_above_root(tmp_path, monkeypatch):
    _write_policy(tmp_path, "cx")
    (tmp_path / DEFAULT_DB_PATH).touch()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    bound_discovery_root(workspace, monkeypatch)

    assert select_store(DEFAULT_DB_PATH, env={}, cwd=workspace) == StoreSelection(
        str((workspace / DEFAULT_DB_PATH).resolve()), "default"
    )
    assert profile_config_paths(workspace)[1] == (
        "workspace",
        workspace / ".peerhub" / "config" / "models.toml",
    )
    assert dispatch_exclusions(workspace) == {}
