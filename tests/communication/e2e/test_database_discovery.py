"""Store discovery: nearest workspace, explicit choices, and provenance."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess

import pytest

from peerhub.cli.store_select import DEFAULT_DB_PATH, select_store
from peerhub.cli.store_select import select_store
from peerhub.core.migrations import get_migration_registry, run_migrations
from peerhub.core.models import Peer, Stream, utc_now_iso
from peerhub.core.store import CoreStore
from peerhub.extensions.diag import ReadonlyDiag
from peerhub.extensions.observation import ObservationStore

pytestmark = pytest.mark.usefixtures("bound_discovery_to_tmp_path")


def seed(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    CoreStore(path).register_peer(Peer(peer_id="existing"))
    return path


def test_nearest_workspace_store_wins_over_parent_workspace(tmp_path, monkeypatch):
    seed(tmp_path / DEFAULT_DB_PATH)
    project = tmp_path / "project"
    near = seed(project / DEFAULT_DB_PATH)
    nested = project / "src"
    nested.mkdir()
    monkeypatch.chdir(nested)
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    assert Path(select_store(DEFAULT_DB_PATH).path) == near


def test_workspace_root_discovery_never_escapes_its_owner(tmp_path, monkeypatch):
    seed(tmp_path / DEFAULT_DB_PATH)
    provider = tmp_path / "provider"
    provider.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    assert Path(select_store(DEFAULT_DB_PATH, workspace_root=provider).path) == provider / DEFAULT_DB_PATH


def test_explicit_observation_path_ignores_primary_db_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("PEERHUB_DB", "primary.db")
    assert select_store("observations.db", use_env=False, discover=False).path == str(Path("observations.db").resolve())


def test_selection_reports_how_the_store_was_chosen(tmp_path):
    assert select_store("x.db", env={"PEERHUB_DB": "e.db"}).source == "explicit"
    assert select_store("x.db", env={}).source == "explicit"
    assert select_store(DEFAULT_DB_PATH, env={}, cwd=tmp_path).source == "default"
    seed(tmp_path / DEFAULT_DB_PATH)
    (tmp_path / "deep").mkdir()
    found = select_store(DEFAULT_DB_PATH, env={}, cwd=tmp_path / "deep")
    assert found.source == "discovered" and found.path.endswith("core.db")
    assert select_store(DEFAULT_DB_PATH, env={}, workspace_root=tmp_path / "fresh").source == "default"


import pytest


@pytest.fixture
def polluted_subfolder_workspace(tmp_path: Path):
    """Pollution fixture: workspace with an ambient ./peerhub/.peerhub/core.db subfolder."""
    sub_store = tmp_path / "peerhub" / DEFAULT_DB_PATH
    seed(sub_store)
    return tmp_path, sub_store


def test_implicit_peerhub_subfolder_is_not_discovered(polluted_subfolder_workspace, monkeypatch):
    """O-1: Remove implicit ./peerhub sub-folder lookup in store_select.py.

    Walking into ./peerhub breaks root-rename resilience and causes workspace store pollution.
    """
    ws, sub_store = polluted_subfolder_workspace
    monkeypatch.chdir(ws)
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    # Without an explicit path or cwd .peerhub/core.db, it must NOT walk into ./peerhub
    selection = select_store(DEFAULT_DB_PATH, env={}, cwd=ws)
    assert selection.source == "default"
    assert selection.path != str(sub_store)

    # Resolving path via CLI helper returns default path, NOT the subfolder store
    resolved = select_store(DEFAULT_DB_PATH).path
    assert resolved == str((ws / DEFAULT_DB_PATH).resolve())
    assert Path(resolved) != sub_store


def test_explicit_env_and_workspace_selection_preserved(polluted_subfolder_workspace, monkeypatch):
    ws, sub_store = polluted_subfolder_workspace
    monkeypatch.chdir(ws)
    # Explicit --db wins
    assert select_store("explicit.db", env={}, cwd=ws).source == "explicit"
    # PEERHUB_DB environment wins
    assert select_store(DEFAULT_DB_PATH, env={"PEERHUB_DB": "env.db"}, cwd=ws).source == "env"
    # Workspace root selection is preserved
    assert select_store(DEFAULT_DB_PATH, env={}, workspace_root=ws / "fresh").source == "default"
    # CWD .peerhub/core.db is still discovered
    cwd_store = seed(ws / DEFAULT_DB_PATH)
    discovered = select_store(DEFAULT_DB_PATH, env={}, cwd=ws)
    assert discovered.source == "discovered"
    assert discovered.path == str(cwd_store)


import json
import sqlite3
from peerhub.cli.app import main


def test_legacy_store_present_emits_hint_line(polluted_subfolder_workspace, monkeypatch, capsys):
    ws, sub_store = polluted_subfolder_workspace
    monkeypatch.chdir(ws)
    monkeypatch.delenv("PEERHUB_DB", raising=False)

    code = main(["peer", "list"])
    assert code == 5
    out, err = capsys.readouterr()
    expected_hint = (
        f'Ignored legacy store: {sub_store.resolve()} (no longer auto-discovered). '
        f'Use --db "{sub_store.resolve()}" to keep using it; stores of other schema versions are refused as usual.'
    )
    assert expected_hint in err
    assert f"database not found: {(ws / DEFAULT_DB_PATH).resolve()}" in err

    # With JSON format, exit code 5 and JSON payload remain unchanged while stderr retains the hint
    code_json = main(["peer", "list", "--json"])
    assert code_json == 5
    out_json, err_json = capsys.readouterr()
    payload = json.loads(out_json)
    assert payload["status"] == "UNAVAILABLE"
    assert "database not found" in payload["error"]
    assert expected_hint in err_json


def test_legacy_store_flat_filename_emits_hint_line(tmp_path, monkeypatch, capsys):
    flat_store = tmp_path / "peerhub" / "core.db"
    seed(flat_store)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PEERHUB_DB", raising=False)

    code = main(["peer", "list"])
    assert code == 5
    _, err = capsys.readouterr()
    expected_hint = (
        f'Ignored legacy store: {flat_store.resolve()} (no longer auto-discovered). '
        f'Use --db "{flat_store.resolve()}" to keep using it; stores of other schema versions are refused as usual.'
    )
    assert expected_hint in err


def test_legacy_store_absent_emits_no_hint_line(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PEERHUB_DB", raising=False)

    code = main(["peer", "list"])
    assert code == 5
    _, err = capsys.readouterr()
    assert "Ignored legacy store:" not in err
    assert f"database not found: {(tmp_path / DEFAULT_DB_PATH).resolve()}" in err


def test_source_package_dir_without_store_file_emits_no_hint_line(tmp_path, monkeypatch, capsys):
    # Source package dir with Python code but no store file
    pkg_dir = tmp_path / "peerhub"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("# package\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PEERHUB_DB", raising=False)

    code = main(["peer", "list"])
    assert code == 5
    _, err = capsys.readouterr()
    assert "Ignored legacy store:" not in err
    assert f"database not found: {(tmp_path / DEFAULT_DB_PATH).resolve()}" in err


def test_explicit_db_to_legacy_store_works_and_preserves_schema_gate(polluted_subfolder_workspace, monkeypatch, capsys):
    ws, sub_store = polluted_subfolder_workspace
    monkeypatch.chdir(ws)
    monkeypatch.delenv("PEERHUB_DB", raising=False)

    # Explicit --db to legacy store works
    code = main(["--db", str(sub_store), "peer", "list"])
    assert code == 0
    out, err = capsys.readouterr()
    assert "existing" in out
    assert "Ignored legacy store:" not in err

    # Other schema version is refused as usual (schema gate unchanged)
    with sqlite3.connect(sub_store) as conn:
        conn.execute("PRAGMA user_version = 999")
    code_schema_err = main(["--db", str(sub_store), "peer", "list"])
    assert code_schema_err == 6
    _, err_schema = capsys.readouterr()
    assert "SCHEMA VERSION ERROR" in err_schema


def test_explicit_missing_db_with_legacy_store_present_emits_no_hint_line(polluted_subfolder_workspace, monkeypatch, capsys):
    ws, _ = polluted_subfolder_workspace
    monkeypatch.chdir(ws)
    monkeypatch.delenv("PEERHUB_DB", raising=False)

    code = main(["--db", "nonexistent.db", "peer", "list"])
    assert code == 5
    _, err = capsys.readouterr()
    assert f"database not found: {ws / 'nonexistent.db'}" in err
    assert "Ignored legacy store:" not in err


def test_monitor_explicit_default_path_with_legacy_store_emits_no_hint(polluted_subfolder_workspace, monkeypatch, capsys):
    ws, _ = polluted_subfolder_workspace
    monkeypatch.chdir(ws)
    monkeypatch.delenv("PEERHUB_DB", raising=False)

    code = main(["--db", str(DEFAULT_DB_PATH), "monitor", "--json"])
    assert code == 5
    out, err = capsys.readouterr()
    payload = json.loads(out)
    assert payload["status"] == "UNAVAILABLE"
    assert f"database not found: {(ws / DEFAULT_DB_PATH).resolve()}" in err
    assert "Ignored legacy store:" not in err


def test_monitor_env_default_path_with_legacy_store_emits_no_hint(polluted_subfolder_workspace, monkeypatch, capsys):
    ws, _ = polluted_subfolder_workspace
    monkeypatch.chdir(ws)
    monkeypatch.setenv("PEERHUB_DB", str(DEFAULT_DB_PATH))

    code = main(["monitor", "--json"])
    assert code == 5
    out, err = capsys.readouterr()
    payload = json.loads(out)
    assert payload["status"] == "UNAVAILABLE"
    assert f"database not found: {(ws / DEFAULT_DB_PATH).resolve()}" in err
    assert "Ignored legacy store:" not in err


def test_monitor_no_store_selected_with_legacy_store_emits_hint(polluted_subfolder_workspace, monkeypatch, capsys):
    ws, sub_store = polluted_subfolder_workspace
    monkeypatch.chdir(ws)
    monkeypatch.delenv("PEERHUB_DB", raising=False)

    code = main(["monitor", "--json"])
    assert code == 5
    out, err = capsys.readouterr()
    payload = json.loads(out)
    assert payload["status"] == "UNAVAILABLE"
    expected_hint = (
        f'Ignored legacy store: {sub_store.resolve()} (no longer auto-discovered). '
        f'Use --db "{sub_store.resolve()}" to keep using it; stores of other schema versions are refused as usual.'
    )
    assert expected_hint in err



def test_explicit_db_beats_env_including_literal_default(tmp_path, monkeypatch, capsys):
    from peerhub.cli.app import main
    monkeypatch.chdir(tmp_path)
    other = seed(tmp_path / "env.db")
    monkeypatch.setenv("PEERHUB_DB", str(other))
    for path in ("chosen.db", DEFAULT_DB_PATH):
        assert main(["--db", path, "peer", "register", "--peer", "chosen", "--json"]) == 0
        captured = capsys.readouterr()
        assert Path(path).is_file()
        assert captured.err == ""
        assert CoreStore(Path(path)).get_peer("chosen") is not None
    assert CoreStore(other).get_peer("chosen") is None


def git(*args):
    return subprocess.run(["git", *map(str, args)], check=True, capture_output=True)


@pytest.fixture
def linked_checkout(tmp_path):
    root = tmp_path / "owner" / "main space 한글"
    root.mkdir(parents=True)
    git("init", root)
    git("-C", root, "-c", "user.name=Test", "-c", "user.email=test@example.com",
        "commit", "--allow-empty", "-m", "initial")
    linked = tmp_path / "linked space 한글"
    git("-C", root, "worktree", "add", "--detach", linked)
    return root, linked


@pytest.mark.e2e  # The linked_checkout fixture creates real Git repositories/worktrees.
@pytest.mark.parametrize("ancestor", [False, True])
def test_linked_worktree_discovers_main_store(linked_checkout, ancestor):
    root, linked = linked_checkout
    expected = seed((root.parent if ancestor else root) / DEFAULT_DB_PATH)
    nested = linked / "src"
    nested.mkdir()
    for start in (linked, nested):
        selection = select_store(DEFAULT_DB_PATH, env={}, cwd=start)
        assert selection == type(selection)(str(expected), "discovered")
        workspace_selection = select_store(DEFAULT_DB_PATH, env={}, workspace_root=start)
        if ancestor:
            assert workspace_selection.source == "default"
        else:
            assert workspace_selection.path == str(expected)
    local = seed(linked / DEFAULT_DB_PATH)
    assert select_store(DEFAULT_DB_PATH, env={}, cwd=nested).path == str(local)


@pytest.mark.e2e
def test_nested_repo_does_not_follow_outer_worktree(linked_checkout):
    root, linked = linked_checkout
    seed(root / DEFAULT_DB_PATH)
    inner = linked / "inner"
    inner.mkdir()
    git("init", inner)
    assert select_store(DEFAULT_DB_PATH, env={}, cwd=inner).source == "default"


@pytest.mark.parametrize("failure", [FileNotFoundError(), subprocess.TimeoutExpired("git", 2)])
def test_git_failure_is_a_discovery_miss(tmp_path, monkeypatch, capsys, failure):
    def fail(*a, **kw):
        raise failure
    monkeypatch.setattr(subprocess, "run", fail)
    assert select_store(DEFAULT_DB_PATH, env={}, cwd=tmp_path).source == "default"
    monkeypatch.chdir(tmp_path)
    assert main(["peer", "register", "--peer", "new"]) == 5
    assert "[store_missing]" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_malformed_git_metadata_is_a_discovery_miss(tmp_path):
    (tmp_path / ".git").write_text("gitdir: missing\n", encoding="utf-8")
    assert select_store(DEFAULT_DB_PATH, env={}, cwd=tmp_path).source == "default"


@pytest.mark.e2e
def test_separate_git_dir_does_not_guess_main_checkout(tmp_path):
    root = tmp_path / "owner" / "main"
    root.mkdir(parents=True)
    metadata = tmp_path / "separate metadata"
    git("init", "--separate-git-dir", metadata, root)
    git("-C", root, "-c", "user.name=Test", "-c", "user.email=test@example.com",
        "commit", "--allow-empty", "-m", "initial")
    linked = tmp_path / "linked"
    git("-C", root, "worktree", "add", "--detach", linked)
    seed(root / DEFAULT_DB_PATH)
    seed(metadata / DEFAULT_DB_PATH)  # Git reports this metadata dir as its main worktree.
    assert select_store(DEFAULT_DB_PATH, env={}, cwd=linked).source == "default"


@pytest.mark.e2e
def test_bare_repository_has_no_main_checkout_fallback(tmp_path):
    bare = tmp_path / "bare"
    git("init", "--bare", bare)
    seed(tmp_path / DEFAULT_DB_PATH)
    # Explicit workspace does not discover physical parents; bare Git has no main checkout.
    assert select_store(DEFAULT_DB_PATH, env={}, workspace_root=bare).source == "default"


@pytest.mark.e2e
def test_explicit_and_env_choices_skip_git(linked_checkout, monkeypatch):
    root, linked = linked_checkout
    seed(root / DEFAULT_DB_PATH)
    def unexpected(*a, **kw):
        pytest.fail("explicit selection queried Git")
    monkeypatch.setattr(subprocess, "run", unexpected)
    explicit = select_store(DEFAULT_DB_PATH, discover=False, env={"PEERHUB_DB": "other.db"}, cwd=linked)
    assert explicit.source == "explicit" and Path(explicit.path) == linked / DEFAULT_DB_PATH
    selected_env = select_store(DEFAULT_DB_PATH, env={"PEERHUB_DB": "other.db"}, cwd=linked)
    assert selected_env.source == "env" and Path(selected_env.path) == linked / "other.db"


@pytest.mark.parametrize("command", [
    ["peer", "register", "--peer", "new"],
    ["stream", "create", "--stream", "new", "--members", "new"],
    ["ask", "cx", "hello"],
    ["account", "list"],
    ["observation", "refresh", "--peers", "cx"],
    ["monitor"],
])
@pytest.mark.parametrize("json_output", [False, True])
def test_implicit_miss_refuses_before_dispatch(tmp_path, monkeypatch, capsys, command, json_output):
    import peerhub.cli.app as app
    def unexpected(*a, **kw):
        pytest.fail("missing store reached dispatch")
    monkeypatch.setattr(app, "_dispatch_command", unexpected)
    monkeypatch.chdir(tmp_path)
    assert main(command + (["--json"] if json_output else [])) == 5
    output = capsys.readouterr()
    assert "[store_missing]" in output.err and "next:" in output.err
    assert "--db" in output.err and "PEERHUB_DB" in output.err
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("command", [["guide"], ["explain", "store_missing"],
                                     ["profile", "list"]])
def test_store_free_commands_work_without_store(tmp_path, monkeypatch, capsys, command):
    monkeypatch.chdir(tmp_path)
    assert main(command) == 0
    assert not (tmp_path / ".peerhub").exists()


@pytest.mark.parametrize("explicit", ["flag", "env"])
def test_explicit_selection_still_bootstraps_ask(tmp_path, monkeypatch, capsys, explicit):
    from peerhub.extensions import ask as module
    from tests.communication.fakes import FakeRuntimeTarget
    real_ask = module.ask
    monkeypatch.setattr(module, "ask", lambda *a, **kw: real_ask(*a, **kw, runtime=FakeRuntimeTarget()))
    monkeypatch.chdir(tmp_path)
    if explicit == "env":
        monkeypatch.setenv("PEERHUB_DB", DEFAULT_DB_PATH)
    prefix = ["--db", DEFAULT_DB_PATH] if explicit == "flag" else []
    assert main(prefix + ["ask", "cx", "hello", "--json"]) == 0
    assert (tmp_path / DEFAULT_DB_PATH).is_file()


@pytest.mark.e2e
@pytest.mark.parametrize("subdirectory", [False, True])
def test_ask_workspace_uses_linked_main_store(linked_checkout, tmp_path, monkeypatch, capsys, subdirectory):
    from peerhub.extensions import ask as module
    from tests.communication.fakes import FakeRuntimeTarget
    root, linked = linked_checkout
    if subdirectory:
        linked = linked / "src"
        linked.mkdir()
    expected = seed(root / DEFAULT_DB_PATH)
    real_ask = module.ask
    seen = []
    def fake(db, *a, **kw):
        seen.append(Path(db))
        return real_ask(db, *a, **kw, runtime=FakeRuntimeTarget())
    monkeypatch.setattr(module, "ask", fake)
    monkeypatch.chdir(tmp_path)
    assert main(["ask", "cx", "hello", "-w", str(linked), "--json"]) == 0
    assert seen == [expected]
    assert not (linked / ".peerhub").exists()


@pytest.mark.e2e
def test_git_environment_cannot_redirect_discovery(linked_checkout, tmp_path, monkeypatch):
    root, linked = linked_checkout
    expected = seed(root / DEFAULT_DB_PATH)
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    git("init", unrelated)
    for key, value in {"GIT_DIR": str(unrelated / ".git"), "GIT_WORK_TREE": str(unrelated),
                       "GIT_INDEX_FILE": str(tmp_path / "bad-index")}.items():
        monkeypatch.setenv(key, value)
    original = subprocess.run
    calls = []
    def checked(*a, **kw):
        calls.append(kw.get("env", {}))
        return original(*a, **kw)
    monkeypatch.setattr(subprocess, "run", checked)
    assert select_store(DEFAULT_DB_PATH, env={}, cwd=linked).path == str(expected)
    assert len(calls) == 2
    assert all(not ({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"} & set(env)) for env in calls)


@pytest.mark.parametrize("workspace", [False, True])
def test_main_root_already_searched_does_not_repeat_discovery(tmp_path, monkeypatch, workspace):
    import peerhub.cli.store_select as module
    monkeypatch.setattr(module, "_main_worktree", lambda base: tmp_path)
    original = Path.is_file
    visits = []
    def checked(path):
        if path == tmp_path / DEFAULT_DB_PATH:
            visits.append(path)
        return original(path)
    monkeypatch.setattr(Path, "is_file", checked)
    assert select_store(DEFAULT_DB_PATH, env={}, cwd=tmp_path,
                        workspace_root=tmp_path if workspace else None).source == "default"
    assert len(visits) == 1


@pytest.mark.parametrize("command", [["diag", "readiness"], ["diag", "quota"],
                                     ["diag", "health"], ["diag", "integrity"]])
def test_implicit_missing_diag_keeps_explicit_missing_report(tmp_path, monkeypatch, capsys, command):
    monkeypatch.chdir(tmp_path)
    implicit = main(command + ["--json"])
    implicit_output = capsys.readouterr()
    explicit = main(["--db", DEFAULT_DB_PATH, *command, "--json"])
    explicit_output = capsys.readouterr()
    assert implicit == explicit
    implicit_report = json.loads(implicit_output.out)
    explicit_report = json.loads(explicit_output.out)
    implicit_report.pop("read_at", None)
    explicit_report.pop("read_at", None)
    assert implicit_report == explicit_report
    assert not (tmp_path / ".peerhub").exists()


def test_missing_guard_accepts_namespace_without_json(tmp_path, monkeypatch, capsys):
    import peerhub.cli.app as app
    parser = app.build_parser()
    args = parser.parse_args(["peer", "register", "--peer", "local"])
    del args.json
    monkeypatch.setattr(parser, "parse_args", lambda argv: args)
    monkeypatch.setattr(app, "build_parser", lambda **kw: parser)
    monkeypatch.chdir(tmp_path)
    assert main(["peer", "register", "--peer", "local"]) == 5
    assert "[store_missing]" in capsys.readouterr().err
    assert not (tmp_path / ".peerhub").exists()


def test_collection_miss_is_guarded_before_corestore(tmp_path, monkeypatch, capsys):
    import argparse
    import peerhub.cli.app as app
    parser = app.build_parser()
    args = argparse.Namespace(db=DEFAULT_DB_PATH, subcommand="collection", action="create", json=False)
    monkeypatch.setattr(parser, "parse_args", lambda argv: args)
    monkeypatch.setattr(app, "build_parser", lambda **kw: parser)
    monkeypatch.chdir(tmp_path)
    assert main(["collection", "create"]) == 5
    assert "[store_missing]" in capsys.readouterr().err
    assert not (tmp_path / ".peerhub").exists()


# --- #1341: diag health shows the last appended record and a store hidden by PEERHUB_DB ---


def seed_health(path: Path):
    seed(path)
    ObservationStore(path)  # a store without observation tables reports PARTIAL
    return path


def health(capsys, *args):
    """Run `diag health` as text and as JSON."""
    assert main([*args, "diag", "health"]) == 0
    text = capsys.readouterr().out
    assert main([*args, "diag", "health", "--json"]) == 0
    return text, json.loads(capsys.readouterr().out)


def append(path: Path, key: str, stream: str = "s") -> None:
    store = CoreStore(path)
    if store.get_stream(stream) is None:
        store.create_stream(Stream(stream_id=stream, members=["existing"]))
    store.append_record(stream_id=stream, author_peer_id="existing", kind="note", body={},
                        idempotency_key=key, created_at=utc_now_iso())


def rewrite_last_appended(path: Path, stamp: str) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DROP TRIGGER IF EXISTS records_immutable_update")  # records are immutable; corrupt one on purpose
        conn.execute("UPDATE records SET appended_at = ?", (stamp,))


@pytest.fixture
def hidden_setup(tmp_path, monkeypatch):
    """A project store near the working folder, and another store selected by PEERHUB_DB."""
    near = seed_health(tmp_path / "project" / DEFAULT_DB_PATH)
    shared = seed_health(tmp_path / "shared" / "core.db")
    monkeypatch.chdir(tmp_path / "project")
    monkeypatch.setenv("PEERHUB_DB", str(shared))
    return near, shared


def assert_no_hint(text, report):
    assert "hidden_store" in report["store_selection"]
    assert report["store_selection"]["hidden_store"] is None
    assert "hidden_store" not in text


def test_health_hints_at_the_store_hidden_by_env(tmp_path, monkeypatch, capsys):
    project = tmp_path / "pro\u0085ject"
    near = seed_health(project / DEFAULT_DB_PATH)
    seed_health(tmp_path / "shared" / "core.db")
    monkeypatch.chdir(project)
    monkeypatch.setenv("PEERHUB_DB", "../shared/core.db")
    text, report = health(capsys)
    assert report["store_selection"]["hidden_store"] == str(near.resolve())
    assert report["store_selection"]["source"] == "env"
    escaped = str(near.resolve()).replace("\u0085", "\\x85")
    assert f"\nhidden_store: {escaped} (hint: found without PEERHUB_DB)\n" in text
    assert "\u0085" not in text


def test_health_hint_is_null_for_the_same_path(tmp_path, monkeypatch, capsys):
    near = seed_health(tmp_path / DEFAULT_DB_PATH)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PEERHUB_DB", str(near))
    assert_no_hint(*health(capsys))


def test_health_hint_is_null_for_a_hard_link(hidden_setup, tmp_path, monkeypatch, capsys):
    near, _ = hidden_setup
    link = tmp_path / "shared" / "linked.db"
    try:
        os.link(near, link)
    except OSError as exc:
        pytest.skip(f"hard links are not supported: {exc}")
    monkeypatch.setenv("PEERHUB_DB", str(link))
    assert_no_hint(*health(capsys))


def test_health_hint_is_null_for_explicit_discovered_or_no_other_store(hidden_setup, tmp_path, monkeypatch, capsys):
    _, shared = hidden_setup
    assert_no_hint(*health(capsys, "--db", str(shared)))
    bare = tmp_path / "bare"
    bare.mkdir()
    monkeypatch.chdir(bare)
    assert_no_hint(*health(capsys))  # env, and nothing to discover
    monkeypatch.chdir(tmp_path / "project")
    monkeypatch.delenv("PEERHUB_DB")
    assert_no_hint(*health(capsys))  # discovered


def test_health_hint_survives_a_failed_comparison(hidden_setup, monkeypatch, capsys):
    compared = []

    def fail(*args, **kwargs):
        compared.append(args)
        raise OSError("cannot compare")

    monkeypatch.setattr(Path, "samefile", fail)
    monkeypatch.setattr(os.path, "samefile", fail)
    assert_no_hint(*health(capsys))
    assert compared


@pytest.mark.e2e
def test_health_hint_in_a_linked_worktree_starts_no_process(linked_checkout, tmp_path, monkeypatch, capsys):
    root, linked = linked_checkout
    main_store = seed_health(root / DEFAULT_DB_PATH)
    monkeypatch.chdir(linked)
    monkeypatch.setenv("PEERHUB_DB", str(seed_health(tmp_path / "shared" / "core.db")))

    def unexpected(*a, **kw):
        pytest.fail("diag health started a process")

    monkeypatch.setattr(subprocess, "Popen", unexpected)
    _, report = health(capsys)
    assert report["store_selection"]["hidden_store"] == str(main_store.resolve())


def test_health_shows_the_last_appended_record(tmp_path, monkeypatch, capsys):
    db = seed_health(tmp_path / "core.db")
    now = datetime.now(timezone.utc)
    later = (now - timedelta(days=1)).isoformat()
    earlier = (now - timedelta(days=3, hours=2, minutes=5)).isoformat()
    # the last row is the first of a second stream: neither the latest clock nor the highest position
    for key, stream, stamp in (("first", "s", later), ("second", "s", later), ("third", "t", earlier)):
        monkeypatch.setattr("peerhub.core.store.utc_now_iso", lambda stamp=stamp: stamp)
        append(db, key, stream)
    text, report = health(capsys, "--db", str(db))
    assert report["snapshot"]["last_record_at"] == earlier
    assert f"\nlast record appended: {earlier} (3d02h ago)\n" in text


def test_health_omits_the_age_of_a_future_or_invalid_time(tmp_path, capsys):
    db = seed_health(tmp_path / "core.db")
    append(db, "one")
    for stamp, shown in (("2999-01-01T00:00:00+00:00",) * 2, ("2020-01-01T00:00:00",) * 2,
                         ("not a time\x07", "not a time\\x07")):
        rewrite_last_appended(db, stamp)
        text, report = health(capsys, "--db", str(db))
        assert report["snapshot"]["last_record_at"] == stamp
        assert f"\nlast record appended: {shown}\n" in text


def test_health_last_record_is_null_in_an_empty_store(tmp_path, capsys):
    text, report = health(capsys, "--db", str(seed_health(tmp_path / "core.db")))
    assert "last_record_at" in report["snapshot"]
    assert report["snapshot"]["last_record_at"] is None
    assert "\nlast record appended: -\n" in text


def test_quota_observation_keeps_the_last_record_time(tmp_path, capsys):
    db = seed_health(tmp_path / "core.db")
    append(db, "one")
    _, before = health(capsys, "--db", str(db))
    stamp = utc_now_iso()
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO observations (observation_id, subject_ref, kind, source, state, payload_json, observed_at, "
            "captured_at, effective_at_us) VALUES ('o', 'peer:existing', 'quota', 'test', 'MEASURED', '{}', ?, ?, 0)",
            (stamp, stamp))
    _, after = health(capsys, "--db", str(db))
    assert after["snapshot"]["observations_total"] == before["snapshot"]["observations_total"] + 1
    assert after["snapshot"]["last_record_at"] == before["snapshot"]["last_record_at"] is not None


def traced_connections(monkeypatch):
    """Record the target and the SQL of every SQLite connection opened from here on."""
    opened = []
    connect = sqlite3.connect

    def spy(database, *args, **kwargs):
        conn = connect(database, *args, **kwargs)
        statements = []
        conn.set_trace_callback(statements.append)
        opened.append((str(database), statements))
        return conn

    monkeypatch.setattr(sqlite3, "connect", spy)
    return opened


def test_only_store_health_reads_the_last_record(tmp_path, monkeypatch, capsys):
    db = seed_health(tmp_path / "core.db")
    append(db, "one")
    opened = traced_connections(monkeypatch)
    for output in ([], ["--json"]):
        opened.clear()
        assert main(["--db", str(db), "diag", "health", *output]) == 0
        capsys.readouterr()
        reads = [(sql, i) for _, sql in opened for i, one in enumerate(sql) if "appended_at" in one]
        assert len(reads) == 1
        statements, read = reads[0]
        total = statements.index("SELECT COUNT(*) FROM records")
        between = statements[min(total, read):max(total, read)]
        before = [one for one in statements[:min(total, read)] if one.startswith(("BEGIN", "COMMIT", "ROLLBACK"))]
        assert before and before[-1].startswith("BEGIN")
        assert not [one for one in between if one.startswith(("BEGIN", "COMMIT", "ROLLBACK"))]
    for args in (["diag", "quota"], ["diag", "health", "--stream", "s"]):
        for output in ([], ["--json"]):
            opened.clear()
            assert main(["--db", str(db), *args, *output]) == 0
            out = capsys.readouterr().out
            assert "last record appended" not in out and "last_record_at" not in out
            assert opened
            assert not [one for _, sql in opened for one in sql if "appended_at" in one]


def test_health_does_not_migrate_an_older_store(tmp_path, capsys):
    db = tmp_path / "core.db"
    run_migrations(db, migrations=[step for step in get_migration_registry() if step.version <= 2])
    stamp = "2026-10-16T00:00:00+00:00"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("INSERT INTO peers (peer_id, created_at) VALUES ('p', ?)", (stamp,))
        conn.execute("INSERT INTO streams (stream_id, state, revision, created_at) VALUES ('s', 'OPEN', 1, ?)", (stamp,))
        conn.execute("INSERT INTO records (record_id, stream_id, position, author_peer_id, kind, body_json, "
                     "idempotency_key, payload_digest, created_at, appended_at) "
                     "VALUES ('r', 's', 1, 'p', 'note', '{}', 'k', 'd', ?, ?)", (stamp, stamp))
    main(["--db", str(db), "diag", "health", "--json"])
    assert json.loads(capsys.readouterr().out)["snapshot"]["last_record_at"] == stamp
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2


def test_health_opens_only_the_selected_store(hidden_setup, monkeypatch, capsys):
    _, shared = hidden_setup
    opened = traced_connections(monkeypatch)
    health(capsys)
    assert opened
    assert {target for target, _ in opened} == {shared.resolve().as_uri() + "?mode=ro"}


def test_health_with_an_empty_env_value_opens_no_store(tmp_path, monkeypatch, capsys):
    seed_health(tmp_path / DEFAULT_DB_PATH)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PEERHUB_DB", "")
    opened = traced_connections(monkeypatch)
    for output in ([], ["--json"]):
        assert main(["diag", "health", *output]) == 5
        out = capsys.readouterr().out
        for field in ("hidden_store", "last_record_at", "last record appended"):
            assert field not in out
    assert not opened


def test_health_treats_a_non_text_append_time_as_missing(tmp_path, capsys):
    db = seed_health(tmp_path / "core.db")
    append(db, "one")
    rewrite_last_appended(db, b"\x00\x01")
    text, report = health(capsys, "--db", str(db))  # asserts exit 0, as with a readable time
    assert report["snapshot"]["last_record_at"] is None
    assert "\nlast record appended: -\n" in text
