"""R-ask-outside-roots: an ask or batch prompt naming absolute paths outside its readable roots warns before dispatch."""
from __future__ import annotations

import json
import ntpath
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from peerhub._model_config import BATCH_TIMEOUT_ENV, batch_timeout_scope, encode_batch_timeouts, resolve_ask_timeouts
from peerhub.cli import ask_cmd, prompt_roots
from peerhub.cli.app import main
from peerhub.cli.prompt_roots import host_roots, outside_root_paths, outside_roots_warning
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.runtime_contract import reply_evidence

OUTSIDE = "Z:/my dir (1)/notes.md"  # a drive path is outside every POSIX root and every other drive on any host


def test_scanner_reads_full_spellings_and_compares_lexically_per_syntax() -> None:
    text = "\n".join((
        f'Read "{OUTSIDE}", `Z:/code span/l.md`, Z://elsewhere//d.md and z:\\ELSEWHERE\\d.md.',
        "Inside: Z:/work/a.md, z:\\WORK\\b.md, Z://work//c.md, /srv/work/g.md and /tmp/a\\/i.md.",
        "Outside: Z:/work/../other/e.md, Z:/work2/f.md, /srv/work2/h.md and /tmp/a/j.md.",
        "See [docs](https://example.com/a)/opt/x/y and https://example.com/b/c, file:///etc/passwd.",
        "Quiet: /review, /etc, docs/roles/x.md, ~/x/y, and/or, it's 'not /a path'.",
    ))
    assert outside_root_paths(text, ["Z:/work", "/srv/work", "/tmp/a\\"]) == [
        OUTSIDE, "Z:/code span/l.md", "Z://elsewhere//d.md", "Z:/work/../other/e.md", "Z:/work2/f.md",
        "/srv/work2/h.md", "/tmp/a/j.md", "/opt/x/y"]
    assert outside_root_paths("/opt/x/y and Z:/opt/x and W:\\opt", ["/"]) == ["Z:/opt/x", "W:\\opt"]


@pytest.mark.parametrize("text, roots, expected", [
    ("Read D:/outside/report.md", ["/"], ["D:/outside/report.md"]),  # a POSIX root never covers a drive path
    (f"{Path.cwd().as_posix()}/Z:/work/a.md", ["Z:/work"], [f"{Path.cwd().as_posix()}/Z:/work/a.md"]),  # nor vice versa
    (f"{Path.cwd() / 'a.md'}", ["."], []),  # a native root and its resolved alias cover their own files
    ("Read /資料/report.md", ["/srv"], ["/資料/report.md"]),
    ("Read Z:/ now", ["/"], ["Z:/"]),
    ('Read "/srv/work " now', ["/srv/work"], ["/srv/work "]),
    ("Run /review on /etc", ["/srv"], []),
    ("Read /etc/ now", ["/srv"], ["/etc/"]),
])
def test_scanner_keeps_spelling_and_root_syntax(text: str, roots: list[str], expected: list[str]) -> None:
    assert outside_root_paths(text, roots) == expected


def test_windows_unc_root_does_not_cover_another_share(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows host rules on any host: no filesystem or network access is needed for a UNC root
    monkeypatch.setattr(prompt_roots, "os", SimpleNamespace(name="nt", path=ntpath, getcwd=lambda: "C:\\cwd"))
    assert outside_root_paths("Read `//server/other/report.md`", host_roots(["//server/share/.."])) == [
        "//server/other/report.md"]


@pytest.mark.parametrize("via", ["workspace", "add-dir", "manifest"])
def test_root_identity_follows_the_link_before_dotdot(via: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    local, deep = tmp_path / "local", tmp_path / "actual" / "deep"
    local.mkdir()
    deep.mkdir(parents=True)
    try:
        (local / "link").symlink_to(deep, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("symlink creation is not permitted")
        import _winapi
        _winapi.CreateJunction(str(deep), str(local / "link"))  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
    root = str(local / "link" / "..")
    # POSIX resolves `link/..` from the link's target; Windows collapses `..` before resolving, like the runtime does.
    inside, outside = (local, tmp_path / "actual") if os.name == "nt" else (tmp_path / "actual", local)
    prompt = f"Read {inside / 'report.md'} and {outside / 'report.md'}"
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    db = ["--db", str(tmp_path / "s" / "core.db")]
    if via == "manifest":
        (tmp_path / "m.json").write_text(json.dumps({"tasks": [{"task_id": "a", "peer": "cx", "prompt": prompt,
                                                                 "workspace": root}]}), encoding="utf-8")
        assert main([*db, "batch", "run", str(tmp_path / "m.json"), "--batch-id", "m1", "--max-parallel", "1",
                     "--dry-run", "--json"]) == 0
        err = capsys.readouterr().err
    else:
        flags = ["-w", root] if via == "workspace" else ["--add-dir", root]
        assert main([*db, "ask", "cx", prompt, *flags, "--dry-run", "--json"]) == 0
        err = json.loads(capsys.readouterr().out)["stderr"]
    assert "1 absolute path(s)" in err and str(outside / "report.md") in err and str(inside / "report.md") not in err


def test_warning_is_bounded_escaped_and_names_the_next_action() -> None:
    assert outside_roots_warning([], scope="s", action="a") is None
    warning = outside_roots_warning(["/opt/\x1bc/f", "/opt/" + "x" * 500, *(f"/opt/p{i}/f" for i in range(5))],
                                    scope="the workspace", action="add `--add-dir DIR`")
    assert warning is not None and "\x1b" not in warning and "/opt/\\x1bc/f" in warning
    assert "7 absolute path(s) outside the workspace" in warning and "x" * 160 not in warning and "x..." in warning
    assert "/opt/p2/f (+2 more)" in warning and "/opt/p3/f" not in warning
    assert warning.endswith("add `--add-dir DIR`.")


def test_ask_warns_on_stderr_before_dispatch_and_in_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    query = tmp_path / "query.md"
    query.write_text(f'Review "{OUTSIDE}" and Z:/esc/\x1bc then {Path.cwd() / "README.md"}\n', encoding="utf-8")
    seen: list[Any] = []

    def dispatch(*args: object, **kwargs: object) -> dict[str, Any]:
        seen.append(capsys.readouterr())
        return {"status": "error", "error": {"code": "spy", "message": "spy"}, "session": None, "response": None}

    monkeypatch.setattr(ask_cmd, "_direct_ask", lambda ask: dispatch)
    main(["--db", str(tmp_path / "core.db"), "ask", "cx", "--query-file", str(query), "--json"])
    assert not seen[0].out and OUTSIDE in seen[0].err and "Z:/esc/\\x1bc" in seen[0].err and "\x1b" not in seen[0].err
    stderr = json.loads(capsys.readouterr().out)["stderr"]
    assert OUTSIDE in stderr and "Z:/esc/\\x1bc" in stderr and "README.md" not in stderr
    assert "The peer may be denied them; inline the content." in stderr

    main(["--db", str(tmp_path / "core.db"), "ask", "cx", "--query-file", str(query), "--quiet"])
    assert not seen[1].err

    role = tmp_path / "role.md"
    role.write_text(f'Role: read "{OUTSIDE}" and Z:/role/r.md\n', encoding="utf-8")
    main(["--db", str(tmp_path / "core.db"), "ask", "cx", "--role-file", str(role), "--query-file", str(query), "--json"])
    assert seen[2].err.count("Warning: the prompt names 3 absolute path(s)") == 1 and "Z:/role/r.md" in seen[2].err
    assert "Z:/role/r.md" in json.loads(capsys.readouterr().out)["stderr"]


@pytest.mark.parametrize("flags", [["--quiet"], ["--response-out", "reply.txt"], ["--json", "--quiet"]])
def test_final_only_keeps_the_outside_roots_warning_on_stderr(flags, tmp_path, monkeypatch, capsys):
    """Its output has no stderr field, so a warning that is not printed would be lost."""
    monkeypatch.chdir(tmp_path)
    seen: list[str] = []

    def dispatch(*args: object, **kwargs: object) -> dict[str, Any]:
        seen.append(capsys.readouterr().err)
        return {"status": "error", "error": {"code": "spy", "message": "spy"}, "session": None, "response": None}

    monkeypatch.setattr(ask_cmd, "_direct_ask", lambda ask: dispatch)
    main(["--db", str(tmp_path / "core.db"), "ask", "cc", f'Read "{OUTSIDE}"', "-w", str(tmp_path), "--final-only", *flags])
    assert len(seen) == 1 and OUTSIDE in seen[0]


@pytest.mark.parametrize("mode", ["plain", "quiet", "response-out"])
def test_cc_json_outside_roots_warning_respects_output_mode(mode, tmp_path, monkeypatch, capsys):
    seen = []

    def dispatch(*args, **kwargs):
        seen.append(capsys.readouterr().err)
        return {"status": "delivered", "certainty": "TERMINAL", "record_id": "p", "requested_record_id": "p",
                "response": "done", **reply_evidence(terminal=True, answer_loss=False)}

    monkeypatch.setattr(ask_cmd, "_direct_ask", lambda ask: dispatch)
    flags = {"plain": [], "quiet": ["--quiet"], "response-out": ["--response-out", str(tmp_path / "reply.txt")]}[mode]
    assert main(["--db", str(tmp_path / "core.db"), "ask", "cc", f'Read "{OUTSIDE}"',
                 "-w", str(tmp_path), "--json", *flags]) == 0
    captured = capsys.readouterr()
    warning = json.loads(captured.out)["stderr"]
    assert OUTSIDE in warning
    assert not captured.err
    assert seen == ([warning + "\n"] if mode == "plain" else [""])


@pytest.mark.parametrize("worker", [False, True], ids=["batch-id-alone-warns", "validated-worker-is-quiet"])
def test_ask_add_dir_covers_only_its_paths_and_only_a_validated_worker_is_quiet(
        worker: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    extra = tmp_path / "extra"
    extra.mkdir()
    db = str(tmp_path / "s" / "core.db")
    prompt = f"Review {extra / 'a.md'}, {tmp_path / 'extra2' / 'c.md'} and {OUTSIDE.replace(' ', '_')}"
    monkeypatch.setenv("PEERHUB_BATCH_ID", "b1")
    if worker:
        monkeypatch.setenv("PEERHUB_BATCH_TASK", "t1")
        scope = batch_timeout_scope("b1", "t1", db, "s1", "r1", "cx", None)
        monkeypatch.setenv(BATCH_TIMEOUT_ENV, encode_batch_timeouts(scope, resolve_ask_timeouts(None, "cx", Path.cwd())))
    assert main(["--db", db, "ask", "cx", prompt, "--add-dir", str(extra), "--stream", "s1", "--request-id", "r1",
                 "--dry-run", "--json"]) == 0
    captured = capsys.readouterr()
    stderr = json.loads(captured.out)["stderr"]
    if worker:
        assert stderr == "" and not captured.err
    else:
        assert "2 absolute path(s)" in stderr and "extra2" in stderr and "a.md" not in stderr and "extra2" in captured.err


def test_batch_warns_once_per_affected_task_with_mode_specific_action(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "review.md").write_text(f'Review "{OUTSIDE}".\n', encoding="utf-8")
    (tmp_path / "role.md").write_text(f'Role: read "{OUTSIDE}" and Z:/role/r.md\n', encoding="utf-8")
    (tmp_path / "m.json").write_text(json.dumps({"tasks": [
        {"task_id": "a", "peer": "cx", "prompt_file": "review.md", "role_file": "role.md"},
        {"task_id": "b", "peer": "cx", "prompt": f"Review {tmp_path / 'in.md'}"}]}), encoding="utf-8")
    db = ["--db", str(tmp_path / "store" / "core.db"), "batch", "run"]
    tail = ["--max-parallel", "1", "--dry-run", "--json"]
    assert main([*db, "m.json", "--batch-id", "m1", *tail]) == 0
    lines = capsys.readouterr().err.splitlines()
    assert [line for line in lines if "absolute path" in line] == [
        f"task a: Warning: the prompt names 2 absolute path(s) outside its workspace: {OUTSIDE}, Z:/role/r.md. The peer "
        "may be denied them; set the manifest row's `workspace` field to a directory that holds them, or inline the content."]
    assert main([*db, "--prompt-file", "review.md", "--to", "cx", "--batch-id", "c1", *tail]) == 0
    assert capsys.readouterr().err.count("denied them; inline the content.") == 1


WRITABLE_ADD = "add `--add-dir DIR` for each needed directory (the peer may then also change it) or inline the content"
WRITABLE_READ = ("add `--read-dir DIR` for each directory that is only read, `--add-dir DIR` for each that may also be "
                 "changed, or inline the content")


@pytest.mark.parametrize("peer,writable,add_dir,action", [
    ("cc", True, "on", WRITABLE_READ if sys.platform == "win32" else WRITABLE_ADD),  # --read-dir is Windows only (#997)
    ("cc", True, "off", "inline the content"),
    ("ag", True, "on", WRITABLE_ADD),
    ("cx", False, "on", "inline the content"),
    ("ca", False, "on", "inline the content"),
    ("cc", False, "off", "inline the content"),
    ("cc", False, "on", "add `--add-dir DIR` for each needed directory or inline the content"),
    ("ag", False, "on", "add `--add-dir DIR` for each needed directory or inline the content"),
])
def test_ask_outside_roots_action(peer: str, writable: bool, add_dir: str, action: str,
                                  tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                  capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("peerhub.extensions.adapters.ag.require_read_only_probe", lambda *_: None)
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(config))
    (config / "models.toml").write_text(f'[launch_options.cc]\nadd_dir = "{add_dir}"\n', encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    mode = ["--writable"] if writable else ["--profile", "ca.standard"] if peer == "ca" else []
    assert main(["--db", str(tmp_path / "core.db"), "ask", peer, f'Read "{OUTSIDE}"', "-w", str(workspace),
                 "--dry-run", "--json", *mode]) == 0
    captured = capsys.readouterr()
    warning = (f"Warning: the prompt names 1 absolute path(s) outside the workspace and --add-dir roots: {OUTSIDE}. "
               f"The peer may be denied them; {action}.")
    assert warning in captured.err.splitlines()
    assert warning in json.loads(captured.out)["stderr"].splitlines()


def test_ask_outside_roots_advice_does_not_validate_launch_options(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path))
    (tmp_path / "models.toml").write_text('[launch_options.cc]\nadd_dir = "invalid"\n', encoding="utf-8")
    seen: list[str] = []

    def dispatch(*args: object, **kwargs: object) -> dict[str, Any]:
        seen.append(capsys.readouterr().err)
        return {"status": "error", "error": {"code": "spy", "message": "spy"}, "session": None, "response": None}

    monkeypatch.setattr(ask_cmd, "_direct_ask", lambda ask: dispatch)
    main(["--db", str(tmp_path / "core.db"), "ask", "cc", f'Read "{OUTSIDE}"', "-w", str(tmp_path), "--json"])
    assert len(seen) == 1 and "The peer may be denied them; inline the content." in seen[0]


@pytest.mark.parametrize("peer,scenario", [
    ("cc", "ordinary"), ("ag", "ordinary"), ("cc", "gitfile"), ("cc", "multiple"), ("cc", "cwd"),
    ("cc", "root-dir"), ("ag", "root-file"), ("cc", "linked"), ("cc", "writable"), ("cx", "ordinary"),
    ("cc", "worker"), ("cc", "quiet"), ("cc", "response-out"),
])
def test_ask_nested_git_advisory(peer: str, scenario: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                 capsys: pytest.CaptureFixture[str]) -> None:
    workspace = tmp_path / "ws"
    monkeypatch.setattr("peerhub.extensions.adapters.ag.require_read_only_probe", lambda *_: None)
    child = workspace / "repo"
    if scenario == "linked":
        actual = tmp_path / "actual"
        (actual / ".git").mkdir(parents=True)
        workspace.mkdir()
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(actual), str(child))  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
        else:
            child.symlink_to(actual, target_is_directory=True)
    else:
        child.mkdir(parents=True)
        if scenario == "gitfile":
            (child / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
        else:
            (child / ".git").mkdir()
    if scenario == "multiple":
        (workspace / "z-repo" / ".git").mkdir(parents=True)
    if scenario == "root-dir":
        (workspace / ".git").mkdir()
    if scenario == "root-file":
        (workspace / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
    db = str(tmp_path / "core.db")
    flags = ["-w", str(workspace)]
    if scenario == "cwd":
        monkeypatch.chdir(workspace)
        flags = []
    elif scenario == "worker":
        monkeypatch.setenv("PEERHUB_BATCH_ID", "b1")
        monkeypatch.setenv("PEERHUB_BATCH_TASK", "t1")
        scope = batch_timeout_scope("b1", "t1", db, "s1", "r1", peer, workspace)
        monkeypatch.setenv(BATCH_TIMEOUT_ENV, encode_batch_timeouts(scope, resolve_ask_timeouts(None, peer, workspace)))
        flags += ["--stream", "s1", "--request-id", "r1"]
    elif scenario in ("writable", "quiet"):
        flags += [f"--{scenario}"]
    elif scenario == "response-out":
        flags += ["--response-out", str(tmp_path / "reply.txt")]
    if scenario in ("quiet", "response-out"):
        def dispatch(*args: object, **kwargs: object) -> dict[str, Any]:
            return {"status": "error", "error": {"code": "spy", "message": "spy"}, "session": None, "response": None}

        monkeypatch.setattr(ask_cmd, "_direct_ask", lambda ask: dispatch)
        main(["--db", db, "ask", peer, "Read the log", *flags, "--json"])
    else:
        assert main(["--db", db, "ask", peer, "Read the log", *flags, "--dry-run", "--json"]) == 0
    captured = capsys.readouterr()
    stderr = json.loads(captured.out)["stderr"]
    if peer == "cx" or scenario in ("root-dir", "root-file", "linked", "writable", "worker"):
        assert "has its own .git" not in captured.err and "has its own .git" not in stderr
        return
    if scenario in ("quiet", "response-out"):
        assert "has its own .git" not in captured.err
        return
    more = " (+1 more)" if scenario == "multiple" else ""
    alternative = "" if scenario == "gitfile" else ", or make that folder -w if nothing else changes it during the ask"
    warning = (f"Warning: 'repo' below the workspace has its own .git{more}. PeerHub grants this peer no git -C or cd "
               f"to reach it: put the commit, log and diff in the brief{alternative}.")
    assert warning in captured.err.splitlines()
    assert warning in stderr.splitlines()


def test_ask_advice_follows_the_registered_adapter(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    workspace = tmp_path / "ws"
    (workspace / "repo" / ".git").mkdir(parents=True)
    db = str(tmp_path / "core.db")
    assert main(["--db", db, "peer", "register", "--peer", "reviewer", "--adapter", "cc"]) == 0
    capsys.readouterr()
    assert main(["--db", db, "ask", "reviewer", f'Read "{OUTSIDE}"', "-w", str(workspace), "--dry-run", "--json"]) == 0
    stderr = json.loads(capsys.readouterr().out)["stderr"]
    assert "add `--add-dir DIR` for each needed directory or inline the content" in stderr
    assert "'repo' below the workspace has its own .git" in stderr


@pytest.mark.parametrize("supported,action", [(True, WRITABLE_READ), (False, WRITABLE_ADD)])
def test_writable_ask_advice_follows_the_adapter_fact_not_the_peer_name(
        supported: bool, action: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(type(SPECS["cc"]), "read_dir_support", (sys.platform if supported else "other", (0,)))
    db = str(tmp_path / "core.db")
    assert main(["--db", db, "peer", "register", "--peer", "reviewer", "--adapter", "cc"]) == 0
    capsys.readouterr()
    assert main(["--db", db, "ask", "reviewer", f'Read "{OUTSIDE}"', "-w", str(tmp_path), "--writable", "--dry-run",
                 "--json"]) == 0
    assert f"The peer may be denied them; {action}." in json.loads(capsys.readouterr().out)["stderr"]


def test_nested_git_advisory_names_the_first_readable_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("a-locked", "b\u202ex", "c"):
        (tmp_path / name / ".git").mkdir(parents=True)
    iterdir, lstat = Path.iterdir, Path.lstat

    def locked(path: Path) -> os.stat_result:
        if path.parent.name == "a-locked":
            raise PermissionError(path)
        return lstat(path)

    def denied(path: Path) -> None:
        raise PermissionError(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", lambda path: iter(sorted(iterdir(path), reverse=True)))
        patch.setattr(Path, "lstat", locked)
        advisory = prompt_roots.nested_git_advisory(tmp_path)
        assert advisory is not None and "\u202e" not in advisory
        assert advisory.startswith("Warning: 'b\\u202ex' below the workspace has its own .git (+1 more).")

        patch.setattr(Path, "iterdir", denied)
        assert prompt_roots.nested_git_advisory(tmp_path) is None
