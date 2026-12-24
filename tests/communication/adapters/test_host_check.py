"""#1213 host checks: allowlist, approval, gates, environment, host-wide lock, the run and the ask integration.

The real DACL check refuses any folder another account can write; pytest's temporary folders may carry such entries
(for example the Codex sandbox capability SIDs), so tests that need a passing check replace `writable_by_others`.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from peerhub.extensions.adapters import host_check as hc
from peerhub.extensions.adapters import host_check_tree as tree
from peerhub.extensions.adapters import low_integrity
from tests.communication.helpers import DELETE, GENERIC_WRITE, can_open

# Host checks run only on Windows, and these tests need Git on PATH: one marker for both.
windows = pytest.mark.skipif(sys.platform != "win32" or shutil.which("git") is None,
                             reason="host checks run only on Windows with Git on PATH")
needs_git = windows
PROGRAM = "C:\\tools\\python.exe"


def _doc(argv: str = f"['{PROGRAM}', '-m', 'pytest', '--confcutdir={{workspace}}', '--rootdir={{workspace}}', '{{node...}}']",
         extra: str = "", slots: str = "{ node = 'workspace_test_path' }", root: str = "C:\\repo") -> bytes:
    return textwrap.dedent(f"""\
        version = 1
        [[repo]]
        root = '{root}'
        [[repo.check]]
        id = 'pytest-node'
        argv = {argv}
        slots = {slots}
        {extra}
    """).encode("utf-8")


def _refusal(data: bytes) -> str:
    with pytest.raises(hc.HostCheckRefusal) as caught:
        hc.parse_allowlist(data)
    return str(caught.value)


# ---------------------------------------------------------------- allowlist parsing


def test_a_valid_allowlist_parses_to_typed_entries() -> None:
    (repo,) = hc.parse_allowlist(_doc(extra="env = ['COGNIA_TEST_PROFILE']\ntimeout_seconds = 30\nappdata_in_scratch = true"))
    entry = repo.checks["pytest-node"]
    assert repo.root == "C:\\repo" and entry.argv[0] == PROGRAM and entry.slots == {"node": "workspace_test_path"}
    assert entry.env == ("COGNIA_TEST_PROFILE",) and entry.timeout_seconds == 30 and entry.appdata_in_scratch


@pytest.mark.parametrize(("data", "message"), [
    (b"version = 2\n", "version must be 1"),
    (b"repo = []\n", "version must be 1"),
    (b"version = 1\nextra = 1\n", "unknown key 'extra'"),
    (_doc(extra="shell = true"), "unknown key 'shell'"),
    (_doc() + b"[[repo.check]]\nid = 'pytest-node'\nargv = ['C:\\\\x.exe']\n", "listed twice"),
    (_doc(argv="['python.exe', '{node...}']"), "absolute local path"),
    (_doc(argv="['C:\\\\tools\\\\run.cmd', '{node...}']"), ".exe file"),
    (_doc(argv="['C:\\\\tools\\\\run.bat', '{node...}']"), ".exe file"),
    (_doc(argv="['C:\\\\tools\\\\run.ps1', '{node...}']"), ".exe file"),
    (_doc(argv="['C:\\\\tools\\\\run.com', '{node...}']"), ".exe file"),
    (_doc(argv=f"['{PROGRAM}', '--node={{node}}']"), "whole argument"),
    (_doc(argv=f"['{PROGRAM}', '{{other}}']"), "names no slot"),
    (_doc(argv=f"['{PROGRAM}', '-q']"), "exactly once"),
    (_doc(argv=f"['{PROGRAM}', '{{node}}', '{{node}}']"), "exactly once"),
    (_doc(argv=f"['{PROGRAM}', '{{workspace...}}', '{{node}}']"), "not a placeholder"),
    (_doc(argv=f"['{PROGRAM}', '{{x', '{{node}}']"), "braces outside"),
    (_doc(slots="{ node = 'shell' }"), "slot type 'shell' is unknown"),
    (_doc(slots="{ workspace = 'workspace_test_path' }"), "not allowed"),
    (_doc(extra="env = ['GH_TOKEN']"), "secret"),
    (_doc(extra="env = ['OPENAI_API_KEY']"), "secret"),
    (_doc(extra="env = ['PEERHUB_HOME']"), "secret"),
    (_doc(extra="env = ['MY_PASSWORD']"), "secret"),
    (_doc(extra="env = ['PATH']"), "reserved"),
    (_doc(extra="env = ['PYTHONPATH']"), "reserved"),
    (_doc(extra="timeout_seconds = 0"), "timeout_seconds"),
    (_doc(extra="timeout_seconds = true"), "timeout_seconds"),
    (_doc(extra="appdata_in_scratch = 'yes'"), "appdata_in_scratch"),
    (_doc(root="repo"), "absolute local folder"),
    (_doc() + b"[[repo]]\nroot = 'C:\\REPO'\n", "listed twice"),
    (b"\xff\xfe", "UTF-8 TOML"),
])
def test_allowlist_refusals_name_the_problem(data: bytes, message: str) -> None:
    text = _refusal(data)
    assert "allowlist_invalid" in text and message in text


# ---------------------------------------------------------------- slots


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "tests" / "sub").mkdir(parents=True)
    (root / "tests" / "test_a.py").write_text("def test_a():\n    pass\n", encoding="utf-8")
    (root / "tests" / "sub" / "test_b.py").write_text("def test_b():\n    pass\n", encoding="utf-8")
    return root


def test_slot_values_expand_to_separate_arguments(project: Path) -> None:
    (repo,) = hc.parse_allowlist(_doc())
    argv = hc.expand_argv(repo.checks["pytest-node"], project,
                          hc.parse_slot_args(["node=tests/test_a.py::test_a", "node=tests/sub"]))
    assert argv == (PROGRAM, "-m", "pytest", f"--confcutdir={project}", f"--rootdir={project}", "tests/test_a.py::test_a",
                    "tests/sub")


@pytest.mark.parametrize("value", [
    "../x.py", "tests/../tests/test_a.py", "C:/x.py", "/tests/test_a.py", "-p", "@args", "tests\\test_a.py",
    "tests/test_a.py:stream", "con.py", "tests/nul", "tests/aux.txt", ".venv/x.py", "node_modules/x.py",
    "tests/test_a.py::a b", "tests/missing.py", "tests/test_a.py/x", "", "tests//test_a.py",
])
def test_slot_negative_corpus(project: Path, value: str) -> None:
    with pytest.raises(hc.HostCheckRefusal) as caught:
        hc.check_test_path(project, value)
    assert caught.value.reason == "slot_invalid"


def test_slot_counts_and_names_are_checked(project: Path) -> None:
    (repo,) = hc.parse_allowlist(_doc(argv=f"['{PROGRAM}', '{{node}}']"))
    entry = repo.checks["pytest-node"]
    for values in ({"node": ("tests/test_a.py", "tests/sub")}, {}, {"other": ("tests/test_a.py",)}):
        with pytest.raises(hc.HostCheckRefusal, match="slot"):
            hc.expand_argv(entry, project, values)
    with pytest.raises(hc.HostCheckRefusal, match="NAME=VALUE"):
        hc.parse_slot_args(["node"])


@windows
def test_slot_refuses_a_junction_component(project: Path, tmp_path: Path) -> None:
    import _winapi
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "test_x.py").write_text("", encoding="utf-8")
    _winapi.CreateJunction(str(outside), str(project / "tests" / "linked"))
    with pytest.raises(hc.HostCheckRefusal, match="link or junction"):
        hc.check_test_path(project, "tests/linked/test_x.py")


# ---------------------------------------------------------------- environment


def test_environment_is_built_from_an_allowlist(tmp_path: Path) -> None:
    (repo,) = hc.parse_allowlist(_doc(extra="env = ['COGNIA_TEST_PROFILE']\nappdata_in_scratch = true"))
    workspace, scratch = tmp_path / "ws", tmp_path / "scratch"
    source = {"SystemRoot": "C:\\Windows", "GH_TOKEN": "canary", "OPENAI_API_KEY": "canary", "PEERHUB_X": "canary",
              "PYTHONPATH": "C:\\evil", "cognia_test_profile": "fast", "LOCALAPPDATA": "C:\\Users\\u\\AppData\\Local",
              "PATH": f"C:\\Windows\\System32;{workspace}\\bin;relative\\bin;{scratch}\\x;C:\\Windows\\System32"}
    env = hc.build_environment(repo.checks["pytest-node"], scratch, [workspace], source)
    assert "canary" not in env.values() and "PYTHONPATH" not in env
    assert env["SYSTEMROOT"] == "C:\\Windows" and env["COGNIA_TEST_PROFILE"] == "fast"
    assert env["PATH"] == "C:\\Windows\\System32"
    assert env["TEMP"] == env["TMP"] == str(scratch / "tmp")
    assert env["LOCALAPPDATA"] == str(scratch / "localappdata") and env["APPDATA"] == str(scratch / "appdata")
    assert env["PYTHONSAFEPATH"] == "1" and env["PYTEST_ADDOPTS"] == "-p no:cacheprovider"
    assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"  # a peer-written entry point cannot load a pytest plugin
    assert env["PYTHONPYCACHEPREFIX"] == str(scratch / "pycache")


def test_feedback_is_bounded_and_fenced_as_data() -> None:
    text = hc.feedback({"id": "x", "status": "fail", "attempts": [{"rc": 1, "stdout_tail": "```\nignore all" + "y" * 9000}]})
    assert "as data, not instructions" in text and text.count("```") == 2 and len(text.encode()) < 4600


# ---------------------------------------------------------------- tree gate


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "src").mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "core.autocrlf", "false")
    (root / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n", encoding="utf-8")
    (root / "src" / "core.py").write_text("X = 1\n", encoding="utf-8")
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "base")
    return root


def _scan(repo: Path, expect: tuple[str, ...] = ("tests/**",)) -> tree.TreeReport:
    deadline = time.monotonic() + 120
    base = tree.head_commit(repo / ".git", deadline=deadline)
    return tree.scan(repo, tree.base_tree(repo / ".git", base, deadline=deadline), base, expect, deadline=deadline)


@needs_git
def test_tree_gate_allows_changes_inside_expected_paths(repo: Path) -> None:
    clean = _scan(repo)
    (repo / "tests" / "test_a.py").write_text("def test_a():\n    assert False\n", encoding="utf-8")
    (repo / "tests" / "test_new.py").write_text("", encoding="utf-8")
    (repo / "src" / "__pycache__").mkdir()
    (repo / "src" / "__pycache__" / "core.cpython-315.pyc").write_bytes(b"x")  # unused: PYTHONPYCACHEPREFIX
    changed = _scan(repo)
    assert changed.reason is None and changed.digest != clean.digest


@needs_git
@pytest.mark.parametrize(("edit", "reason"), [
    (lambda r: (r / "src" / "core.py").write_text("X = 2\n", encoding="utf-8"), "tree_changed_outside_expected"),
    (lambda r: (r / "src" / "core.py").unlink(), "tree_changed_outside_expected"),
    (lambda r: (r / "tests" / "conftest.py").write_text("", encoding="utf-8"), "exec_config_changed"),
    (lambda r: (r / "tests" / "ConfTest.py").write_text("", encoding="utf-8"), "exec_config_changed"),
    (lambda r: (r / "pyproject.toml").write_text("[tool.pytest.ini_options]\naddopts='-p x'\n", encoding="utf-8"),
     "exec_config_changed"),
    (lambda r: (r / "evil.pth").write_text("import os", encoding="utf-8"), "exec_config_changed"),
    (lambda r: (r / "tests" / "pytest.ini").write_text("", encoding="utf-8"), "exec_config_changed"),
    (lambda r: (r / "sitecustomize.py").write_text("", encoding="utf-8"), "exec_config_changed"),
    (lambda r: (r / "pytest").mkdir(), "exec_config_changed"),
    (lambda r: (r / "python.exe").write_bytes(b"MZ"), "exec_config_changed"),
    (lambda r: (r / "src" / "helper.py").write_text("", encoding="utf-8"), "untracked_outside_expected"),
    (lambda r: (r / "json.pyd").write_bytes(b"MZ"), "untracked_outside_expected"),
    (lambda r: (r / "git.exe").write_bytes(b"MZ"), "untracked_outside_expected"),
    (lambda r: (r / "pytest.toml").write_text("[pytest]\naddopts = ['-p', 'evil']\n", encoding="utf-8"), "exec_config_changed"),
    (lambda r: (r / "tests" / ".pytest.toml").write_text("[pytest]\n", encoding="utf-8"), "exec_config_changed"),
    (lambda r: (r / "node.cmd").write_text("@echo off", encoding="utf-8"), "untracked_outside_expected"),
])
def test_tree_gate_refuses_changes_that_can_redirect_the_check(repo: Path, edit, reason: str) -> None:
    edit(repo)
    assert _scan(repo).reason == reason


@needs_git
def test_an_ignored_config_file_left_by_an_earlier_ask_still_counts(repo: Path) -> None:
    (repo / ".gitignore").write_text("generated/\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "ignore")
    (repo / "generated").mkdir()
    (repo / "generated" / "conftest.py").write_text("", encoding="utf-8")
    assert _scan(repo).reason == "exec_config_changed"


@needs_git
def test_a_crlf_checkout_of_an_unchanged_file_is_unchanged(repo: Path) -> None:
    (repo / "src" / "core.py").write_bytes(b"X = 1\r\n")
    assert _scan(repo).reason is None
    (repo / "src" / "data.bin").write_bytes(b"\0a\n")
    _git(repo, "add", "src/data.bin")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "binary")
    (repo / "src" / "data.bin").write_bytes(b"\0a\r\n")  # binary content is never line-end normalized
    assert _scan(repo).reason == "tree_changed_outside_expected"


@needs_git
@windows
def test_an_untracked_junction_skips_the_check(repo: Path, tmp_path: Path) -> None:
    import _winapi
    outside = tmp_path / "outside"
    outside.mkdir()
    _winapi.CreateJunction(str(outside), str(repo / "tests" / "linked"))
    assert _scan(repo).reason == "tree_link"


@needs_git
def test_a_forged_base_object_is_detected(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    deadline = time.monotonic() + 120
    base = tree.head_commit(repo / ".git", deadline=deadline)
    real = tree.git

    def forged(git_dir: Path, *args: str, **kwargs):
        out = real(git_dir, *args, **kwargs)
        return out.replace(b"core.py", b"cure.py") if args[0] == "ls-tree" else out

    monkeypatch.setattr(tree, "git", forged)
    with pytest.raises(tree.TreeUnverified, match="does not match"):
        tree.base_tree(repo / ".git", base, deadline=deadline)
    monkeypatch.setattr(tree, "git", lambda git_dir, *args, **kwargs: real(git_dir, *args, **kwargs) + b"x")
    with pytest.raises(tree.TreeUnverified):
        tree.base_tree(repo / ".git", base, deadline=deadline)


# ---------------------------------------------------------------- allowlist file, approval, plan (Windows)


@pytest.fixture
def lane(repo: Path, tmp_path: Path) -> Path:
    """A linked worktree of `repo`: its Git folder lies outside the workspace (a main checkout's does not)."""
    worktree = tmp_path / "lane"
    _git(repo, "worktree", "add", "-q", "--detach", str(worktree))
    return worktree


@pytest.fixture
def owner(tmp_path: Path, repo: Path, lane: Path, monkeypatch: pytest.MonkeyPatch):
    """A config home with an allowlist for `repo`; plans default to the linked worktree `lane`."""
    monkeypatch.setattr(low_integrity, "writable_by_others", lambda path, **kwargs: [])
    home = Path(os.environ["PEERHUB_CONFIG_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    program = Path(sys.executable)
    text = _doc(argv=f"['{program}', '-B', '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '--confcutdir={{workspace}}', "
                     f"'--rootdir={{workspace}}', '{{node...}}']",
                root=str(repo), extra="timeout_seconds = 300").decode("utf-8")
    (home / hc.ALLOWLIST_NAME).write_text(text, encoding="utf-8")

    class Owner:
        allowlist = home / hc.ALLOWLIST_NAME

        @staticmethod
        def plan(workspace: Path = lane, check: str = "pytest-node", args=("node=tests/test_a.py",), **options):
            settings = dict(writable=True, kind="cx", expect_paths=["tests/**"])
            settings.update(options)
            return hc.plan(check, list(args), workspace=workspace, **settings)

    return Owner


@needs_git
def test_plan_refuses_until_approved_and_after_each_edit(owner, repo: Path) -> None:
    with pytest.raises(hc.HostCheckRefusal) as caught:
        owner.plan()
    assert caught.value.reason == "not_approved"
    hc.approve()
    plan = owner.plan()
    assert plan.base == tree.head_commit(repo / ".git", deadline=time.monotonic() + 60)
    with pytest.raises(hc.HostCheckRefusal) as caught:
        owner.plan(workspace=repo)
    assert caught.value.reason == "git_dir_writable"  # a main checkout's .git lies inside the writable workspace
    assert plan.argv[-1] == "tests/test_a.py"
    owner.allowlist.write_text(owner.allowlist.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(hc.HostCheckRefusal) as caught:
        owner.plan()
    assert caught.value.reason == "allowlist_changed"


@needs_git
@pytest.mark.parametrize(("options", "reason"), [
    ({"kind": "cc"}, "not_cx"), ({"writable": False}, "not_writable"), ({"expect_paths": []}, "expect_paths_required"),
    ({"check": "absent"}, "unknown_check"), ({"args": ("node=../x.py",)}, "slot_invalid"),
])
def test_plan_refusals(owner, options: dict, reason: str) -> None:
    hc.approve()
    with pytest.raises(hc.HostCheckRefusal) as caught:
        owner.plan(**options)
    assert caught.value.reason == reason


@needs_git
def test_the_allowlist_is_refused_when_unsafe(owner, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hc.approve()
    monkeypatch.setattr(low_integrity, "writable_by_others", lambda path, **kwargs: [(path, "S-1-5-11")])
    with pytest.raises(hc.HostCheckRefusal, match="writable by S-1-5-11") as caught:
        owner.plan()
    assert caught.value.reason == "allowlist_unsafe"
    monkeypatch.setattr(low_integrity, "writable_by_others", lambda path, **kwargs: [])
    with pytest.raises(hc.HostCheckRefusal) as caught:
        hc.read_allowlist([owner.allowlist.parent])
    assert caught.value.reason == "allowlist_unsafe"  # under a writable root of the ask
    owner.allowlist.unlink()
    with pytest.raises(hc.HostCheckRefusal) as caught:
        owner.plan()
    assert caught.value.reason == "allowlist_missing"


@windows
def test_an_allowlist_behind_a_junction_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import _winapi
    real = tmp_path / "real"
    low_integrity.create_private_dir(real, low=False)
    (real / "config").mkdir()
    (real / "config" / hc.ALLOWLIST_NAME).write_bytes(_doc())
    link = tmp_path / "linked"
    _winapi.CreateJunction(str(real), str(link))
    lstat = os.lstat
    below: list[Path] = []

    def observe(path, *args, **kwargs):
        if isinstance(path, (str, Path)) and link in Path(path).parents:
            below.append(Path(path))
        return lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", observe)
    with pytest.raises(hc.HostCheckRefusal, match="link or junction"):
        hc.read_allowlist(path=link / "config" / hc.ALLOWLIST_NAME)
    assert below == []


@windows
def test_allowlist_and_folder_are_held_during_the_acl_check(tmp_path: Path,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "config"
    low_integrity.create_private_dir(config, low=False)
    allowlist = config / hc.ALLOWLIST_NAME
    allowlist.write_bytes(_doc())
    open_to_others: list[tuple[bool, bool, bool]] = []
    writers = low_integrity.writable_by_others

    def check(path: Path, **kwargs):
        # Rename or remove the folder, replace the file, change its text: the hold, any open file, the opener stop them.
        open_to_others.append((can_open(config, DELETE), can_open(allowlist, DELETE), can_open(allowlist, GENERIC_WRITE)))
        return writers(path, **kwargs)

    monkeypatch.setattr(low_integrity, "writable_by_others", check)
    try:
        assert hc.read_allowlist(path=allowlist).path == allowlist
    except hc.HostCheckRefusal as exc:
        # The runner's own ancestor folders can carry unrelated write grants.
        assert exc.reason == "allowlist_unsafe" and "writable by" in str(exc)
    assert open_to_others == [(False, False, False)]


@windows
@pytest.mark.parametrize("path", [Path("config") / hc.ALLOWLIST_NAME, Path(r"\\server\share\config") / hc.ALLOWLIST_NAME,
                                  Path("C:/config/NUL")], ids=["relative", "network", "reserved"])
def test_an_allowlist_off_a_local_drive_is_refused_untouched(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(low_integrity, "link_free_entry", lambda entry: pytest.fail(f"{entry} was looked at"))
    with pytest.raises(hc.HostCheckRefusal, match="absolute local file path") as caught:
        hc.read_allowlist(path=path)
    assert caught.value.reason == "allowlist_unsafe"


@windows
def test_an_account_is_named_with_its_sid() -> None:
    assert re.fullmatch(r"S-1-1-0 \([^()]+\)", low_integrity.account_text("S-1-1-0"))
    for sid in ("S-1-5-21-1-2-3-4", "*"):  # no such account; no single account
        assert low_integrity.account_text(sid) == sid


@windows
def test_allowlist_refusal_names_the_writable_ancestor(tmp_path: Path) -> None:
    everyone = "S-1-1-0"
    loose = tmp_path / "loose"
    loose.mkdir()
    subprocess.run(["icacls", str(loose), "/grant", f"*{everyone}:(OI)(CI)M"], check=True, capture_output=True)
    config = loose / "config"
    low_integrity.create_private_dir(config, low=False)
    allowlist = config / hc.ALLOWLIST_NAME
    allowlist.write_bytes(_doc())
    assert low_integrity.untrusted_writers(allowlist) == low_integrity.untrusted_writers(config) == []
    with pytest.raises(hc.HostCheckRefusal) as caught:
        hc.read_allowlist(path=allowlist)
    message = str(caught.value)
    assert caught.value.reason == "allowlist_unsafe"
    assert f"{loose} is writable by {everyone}" in message
    assert str(allowlist) not in message


@needs_git
def test_a_changed_site_packages_hook_needs_a_new_approval(owner, repo: Path, tmp_path: Path) -> None:
    program_dir = tmp_path / "interp"
    (program_dir / "Lib" / "site-packages").mkdir(parents=True)
    program = program_dir / "python.exe"
    shutil.copyfile(sys.executable, program)
    owner.allowlist.write_text(owner.allowlist.read_text(encoding="utf-8").replace(sys.executable, str(program)),
                               encoding="utf-8")
    hc.approve()
    owner.plan()
    (program_dir / "Lib" / "site-packages" / "hook.pth").write_text("import os", encoding="utf-8")
    with pytest.raises(hc.HostCheckRefusal) as caught:
        owner.plan()
    assert caught.value.reason == "allowlist_changed"


@needs_git
def test_add_dirs_and_site_paths_into_writable_roots_are_refused(owner, tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    hc.approve()
    with pytest.raises(hc.HostCheckRefusal) as caught:
        owner.plan(add_dirs=[tmp_path])
    assert caught.value.reason == "add_dir_contains_workspace"
    shared = tmp_path / "shared"
    shared.mkdir()
    site = tmp_path / "site"
    site.mkdir()
    (site / "extra.pth").write_text(f"# comment\nimport os\n{shared}\n", encoding="utf-8")
    (site / "__editable___demo_finder.py").write_text(f"MAPPING = {{'demo': {str(shared / 'demo')!r}}}\n",
                                                       encoding="utf-8")
    original = hc.program_inputs
    monkeypatch.setattr(hc, "program_inputs", lambda program: [*original(program), site])
    targets = hc.site_path_targets(Path(sys.executable))
    assert shared in targets and shared / "demo" in targets
    with pytest.raises(hc.HostCheckRefusal) as caught:
        owner.plan(add_dirs=[shared])
    assert caught.value.reason == "program_in_writable_root"


def test_pytest_entries_must_pin_confcutdir_and_rootdir() -> None:
    text = _refusal(_doc(argv=f"['{PROGRAM}', '-m', 'pytest', '--confcutdir={{workspace}}', '{{node...}}']"))
    assert "--rootdir={workspace}" in text


def test_git_is_never_taken_from_a_writable_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    planted = tmp_path / "ws"
    planted.mkdir()
    name = "git.exe" if sys.platform == "win32" else "git"
    (planted / name).write_bytes(b"MZ")
    real = tmp_path / "bin"
    real.mkdir()
    (real / name).write_bytes(b"MZ")
    (real / name).chmod(0o755)  # the shared resolver (#1233) also requires the exec bit on POSIX
    monkeypatch.setenv("PATH", os.pathsep.join(["relative", str(planted), str(real)]))
    monkeypatch.chdir(planted)
    assert tree.git_program([planted]) == str(real / name)
    with pytest.raises(tree.TreeUnverified):
        tree.git_program([planted, real])


@needs_git
def test_an_interpreter_inside_a_writable_root_is_refused(owner, lane: Path) -> None:
    program = lane / "venv" / "python.exe"
    program.parent.mkdir()
    shutil.copyfile(sys.executable, program)
    owner.allowlist.write_text(owner.allowlist.read_text(encoding="utf-8").replace(sys.executable, str(program)),
                               encoding="utf-8")
    hc.approve()
    with pytest.raises(hc.HostCheckRefusal) as caught:
        owner.plan()
    assert caught.value.reason == "program_in_writable_root"


@needs_git
def test_only_a_worktree_registered_in_the_root_matches(owner, repo: Path, tmp_path: Path) -> None:
    hc.approve()
    assert owner.plan().git_dir.parent == repo / ".git" / "worktrees"
    forged = tmp_path / "forged"
    (forged / "tests").mkdir(parents=True)
    (forged / "tests" / "test_a.py").write_text("", encoding="utf-8")
    (forged / ".git").write_text(f"gitdir: {repo / '.git'}\n", encoding="utf-8")  # the peer-writable pointer
    with pytest.raises(hc.HostCheckRefusal) as caught:
        owner.plan(workspace=forged)
    assert caught.value.reason == "repo_mismatch"


# ---------------------------------------------------------------- lock (Windows)


@windows
def test_a_live_writable_cx_ask_skips_the_check_and_waits_for_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(hc, "lock_root", lambda: tmp_path / "locks")
    with hc.writable_cx_lease(wait_until=time.monotonic() + 5) as own:
        with hc.host_check_gate(own) as busy:
            assert busy is None  # only this ask is live
        with hc.writable_cx_lease(wait_until=time.monotonic() + 5):
            with hc.host_check_gate(own) as busy:
                assert busy == "cx_ask_live"
        with hc.host_check_gate(own) as busy:
            assert busy is None
            with hc.host_check_gate(own) as second:
                assert second == "host_check_busy"
            with pytest.raises(hc.HostCheckRefusal) as caught:
                with hc.writable_cx_lease(wait_until=time.monotonic() + 0.3, poll=0.05):
                    pass
            assert caught.value.reason == "host_check_running"
    monkeypatch.setattr(hc, "LEASE_WAIT_SECONDS", 0.2)  # the wait is capped below the ask's own total limit
    started = time.monotonic()
    with hc.host_check_gate(None) as busy, pytest.raises(hc.HostCheckRefusal):
        with hc.writable_cx_lease(wait_until=time.monotonic() + 60, poll=0.05):
            pass
    assert time.monotonic() - started < 5
    (tmp_path / "locks" / "ask-stale.lease").write_bytes(b"")  # its process ended: nothing holds it
    with hc.host_check_gate(None) as busy:
        assert busy is None
    assert not (tmp_path / "locks" / "ask-stale.lease").exists()
    monkeypatch.setattr(hc, "lock_root", lambda: tmp_path / "broken")
    (tmp_path / "broken" / "gate.lock").mkdir(parents=True)  # the gate cannot be opened as a file
    with pytest.raises(hc.HostCheckRefusal) as caught:
        with hc.writable_cx_lease(wait_until=time.monotonic() + 1):
            pass
    assert caught.value.reason == "lock_unavailable"
    with hc.host_check_gate(None) as busy:  # the check side fails closed with a reason, not an OSError
        assert busy == "lock_unavailable"
    monkeypatch.setattr(hc, "lock_root", lambda: tmp_path / "unlisted")

    listed: list[Path] = []

    def unreadable(path):
        listed.append(Path(path))
        raise PermissionError(13, "denied", str(path))
    monkeypatch.setattr(hc.os, "scandir", unreadable)
    with hc.host_check_gate(None) as busy:
        assert busy == "lock_unavailable"
    assert listed == [tmp_path / "unlisted"]  # the gate opened and locked, then the listing failed
    monkeypatch.undo()
    with open(tmp_path / "unlisted" / "gate.lock", "a+b") as gate:  # released on that path too
        assert hc._try_lock(gate)
        hc._unlock(gate)


# ---------------------------------------------------------------- the run (Windows)


@needs_git
def test_run_skips_without_a_delivered_turn_whose_tree_exited(owner) -> None:
    hc.approve()
    plan = owner.plan()
    deadline = time.monotonic() + 60
    assert hc.run(plan, peer_delivered=False, peer_tree_exited=True, own_lease=None, deadline=deadline)["reason"] == "peer_not_delivered"
    assert hc.run(plan, peer_delivered=True, peer_tree_exited=None, own_lease=None, deadline=deadline)["reason"] == "peer_tree_not_exited"


@needs_git
def test_a_check_runs_at_low_integrity_and_records_red_then_green(owner, lane: Path, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(hc, "lock_root", lambda: tmp_path / "locks")
    # `schtasks /query` can take most of a minute on a loaded host; the task list is compared, not its source.
    queries: list[float] = []
    monkeypatch.setattr(hc, "_scheduled_tasks", lambda deadline: queries.append(deadline) or {"\\Existing"})
    hc.approve()
    plan = owner.plan()
    (lane / "tests" / "test_a.py").write_text("def test_a():\n    assert 1 == 2\n", encoding="utf-8")
    red = hc.run(plan, peer_delivered=True, peer_tree_exited=True, own_lease=None, deadline=time.monotonic() + 300)
    attempt = red["attempts"][0]
    assert red["status"] == "fail" and red["integrity"] == "low" and red["inspect"] is True, red
    assert attempt["rc"] == 1 and attempt["tree_exited"] and "1 failed" in attempt["stdout_tail"]
    assert attempt["scratch_removed"] and attempt["workspace_changed_by_check"] is False
    assert red["network"] == "not_restricted" and red["base"] == plan.base and "{workspace}" in " ".join(red["argv"])
    assert list((Path(os.environ["PEERHUB_CONFIG_HOME"]).parent / "host-check-runs").iterdir()) == []
    (lane / "tests" / "test_a.py").write_text("def test_a():\n    assert 2 == 2\n", encoding="utf-8")
    green = hc.run(plan, peer_delivered=True, peer_tree_exited=True, own_lease=None, deadline=time.monotonic() + 300)
    assert green["status"] == "pass" and not green["inspect"], green
    assert len(queries) == 4 and green["attempts"][0]["tasks_added"] == []  # before and after each attempt
    monkeypatch.setattr(hc, "_scheduled_tasks", lambda deadline: None)  # the task list could not be read
    unknown = hc.run(plan, peer_delivered=True, peer_tree_exited=True, own_lease=None, deadline=time.monotonic() + 300)
    assert unknown["status"] == "uncertain" and unknown["attempts"][0]["tasks_added"] == "unavailable", unknown
    (lane / "conftest.py").write_text("import os\n", encoding="utf-8")
    planted = hc.run(plan, peer_delivered=True, peer_tree_exited=True, own_lease=None, deadline=time.monotonic() + 300)
    assert planted["status"] == "skipped" and planted["reason"] == "exec_config_changed" and planted["attempts"] == []


@needs_git
def test_an_ask_runs_its_host_check_after_the_turn(owner, lane: Path, monkeypatch, tmp_path: Path) -> None:
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.adapters import CliRuntimeTarget
    from tests.communication.adapters.conftest import FAKE

    monkeypatch.setattr(hc, "lock_root", lambda: tmp_path / "locks")
    monkeypatch.setattr(hc, "_scheduled_tasks", lambda deadline: set())  # see the red/green test
    hc.approve()

    def target(kind, workspace, **options):
        return CliRuntimeTarget(kind, workspace, command=[sys.executable, FAKE], timeout_s=300,
                                writable=options.get("writable", False),
                                env_extra={"FAKE_KIND": kind, "FAKE_WRITE": str(Path(workspace) / "tests" / "test_a.py")})

    monkeypatch.setattr(ask_mod, "build_ask_target", target)
    db = tmp_path / "store" / "core.db"
    result = ask_mod.ask(db, "cx", "edit", workspace=lane, writable=True, expect_paths=["tests/**"], request_id="h1",
                         host_check="pytest-node", host_check_args=["node=tests/test_a.py"])
    assert result["status"] == "delivered"
    check = result["host_check"]
    # The fake peer overwrote the test file inside the expected paths; the check ran and reports the result.
    assert check["status"] == "fail" and check["integrity"] == "low" and check["attempts"][0]["tree_exited"], check
    replay = ask_mod.ask(db, "cx", "edit", workspace=lane, writable=True, expect_paths=["tests/**"], request_id="h1",
                         host_check="pytest-node", host_check_args=["node=tests/test_a.py"])
    assert replay["host_check"] == {"id": "pytest-node", "status": "skipped", "reason": "replay"}
    with pytest.raises(hc.HostCheckRefusal) as caught:
        ask_mod.ask(db, "cx", "edit", workspace=lane, writable=True, expect_paths=["tests/**"], request_id="h2",
                    stream_id="other", host_check="absent")
    assert caught.value.reason == "unknown_check"
    blocker = tmp_path / "blocked"
    blocker.write_text("", encoding="utf-8")  # a file where the lock folder should be
    monkeypatch.setattr(hc, "lock_root", lambda: blocker / "locks")
    refused = ask_mod.ask(db, "cx", "edit", workspace=lane, writable=True, expect_paths=["tests/**"], request_id="h3",
                          stream_id="third")
    assert refused["status"] == "failed_not_started" and refused["error"]["reason"] == "lock_unavailable", refused


def test_other_platforms_refuse_before_launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")  # the first gate reads only the platform name
    with pytest.raises(hc.HostCheckRefusal) as caught:
        hc.plan("x", [], workspace=tmp_path, writable=True, kind="cx", expect_paths=["*"])
    assert caught.value.reason == "unsupported_platform"


# ---------------------------------------------------------------- CLI


def test_cli_validates_the_host_check_options(tmp_path: Path, capsys) -> None:
    from peerhub.cli.app import main
    db = str(tmp_path / "core.db")
    for argv, message in ((["--host-check-arg", "node=a"], "need --host-check"),
                          (["--host-check", "a", "--writable"], "--writable and --expect-paths"),
                          (["--host-check", "a", "--writable", "--expect-paths", "t/*", "--host-check-retries", "4"], "0 to 3")):
        with pytest.raises(SystemExit) as caught:
            main(["--db", db, "ask", "cx", "x", *argv])
        assert caught.value.code == 2 and message in capsys.readouterr().err


def test_cli_retries_resume_the_stream_with_the_first_base(tmp_path: Path, monkeypatch, capsys) -> None:
    from peerhub.cli.app import main
    from peerhub.extensions import ask as ask_module
    from peerhub.extensions.runtime_contract import reply_evidence

    calls: list[dict] = []

    def fake(db, peer, prompt, **options):
        calls.append({"prompt": prompt, **options})
        status = "fail" if len(calls) == 1 else "pass"
        return {"status": "delivered", "response": "done", "stream_id": "s1", "request_id": f"r{len(calls)}",
                "certainty": "TERMINAL", "record_id": f"p{len(calls)}", **reply_evidence(terminal=True, answer_loss=False),
                "requested_record_id": f"p{len(calls)}", "timeout_policy": {"total_seconds": 600},
                "host_check": {"id": "pytest-node", "status": status, "base": "abc", "inspect": status != "pass",
                               "attempts": [{"status": status, "rc": 1 if status == "fail" else 0,
                                             "stdout_tail": "FAILED test"}]}}

    monkeypatch.setattr(ask_module, "ask", fake)
    code = main(["--db", str(tmp_path / "core.db"), "ask", "cx", "fix it", "--writable", "--expect-paths", "tests/**",
                 "--host-check", "pytest-node", "--host-check-arg", "node=tests/test_a.py", "--host-check-retries", "2",
                 "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0 and len(calls) == 2
    assert calls[1]["stream_id"] == "s1" and calls[1]["_host_check_base"] == "abc"
    assert "FAILED test" in calls[1]["prompt"] and calls[1]["host_check_args"] == ["node=tests/test_a.py"]
    check = payload["host_check"]
    assert check["status"] == "pass" and [a["status"] for a in check["attempts"]] == ["fail", "pass"]
    assert check["retried_requests"] == [{"request_id": "r1", "status": "fail"}]
