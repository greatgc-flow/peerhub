"""#1188: an embedded-Python ._pth file with `import site` overrides -S; site_forced detects it without running Python."""
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.core import helper_python as hp
from peerhub.extensions.adapters import cc_instruction_hook
from peerhub.extensions.adapters import cc_instructions as hooks

EXE_PTH = "python._pth" if sys.platform == "win32" else "python.exe._pth"  # getpath: suffix replaced vs appended


def _win(monkeypatch, **attrs) -> SimpleNamespace:
    """Simulate Windows inside helper_python (its own `sys`), so the Windows rules run on every host."""
    fake = SimpleNamespace(platform="win32", version_info=sys.version_info, executable=sys.executable,
                           _base_executable=getattr(sys, "_base_executable", sys.executable))
    fake.__dict__.update(attrs)
    monkeypatch.setattr(hp, "sys", fake)
    return fake


def _layout(tmp_path: Path, files: dict[str, str | bytes]) -> Path:
    exe = tmp_path / "embedded" / "python.exe"
    exe.parent.mkdir()
    for name, content in files.items():
        path = exe.with_name(name)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8", newline="")
    return exe


@pytest.mark.parametrize(("content", "forced"), [
    ("python314.zip\n.\nimport site\n", True),
    ("# embedded\n\n   import site   \r\n", True),
    ("\timport site\t# enable site\n", True),
    ("python314.zip\r\n.\r\nimport site", True),
    ("\ufeffimport site\n", True),  # a BOM is read past; at worst an extra omission, never a missed one
    ("python314.zip\n.\n#import site\n", False),
    ("Import Site\n", False),
    ("IMPORT SITE\n", False),
    ("import  site\n", False),
    ("import sitecustomize\n", False),
    ("python314.zip\n.\n", False),
])
def test_exe_named_pth_import_site_line(tmp_path, content, forced):
    exe = _layout(tmp_path, {EXE_PTH: content})
    assert hp.site_forced(str(exe)) is forced


@pytest.mark.parametrize(("files", "forced"), [
    ({"dll": "python314.zip\n.\n# comment\nimport site\n"}, True),
    ({"dll": "python314.zip\n.\n"}, False),
    ({"dll": "python314.zip\n", "exe": "import site\n"}, False),  # the DLL-named file wins, as in getpath
    ({"dll": "", "exe": "import site\n"}, True),  # an empty ._pth falls through to the next name
    ({"exe": "import site\n"}, True),
])
def test_dll_named_pth_is_read_first(tmp_path, monkeypatch, files, forced):
    _win(monkeypatch)
    names = {"dll": hp._dll_stem() + "._pth", "exe": "python._pth"}
    assert hp.site_forced(str(_layout(tmp_path, {names[key]: text for key, text in files.items()}))) is forced


def test_no_pth_is_not_forced(tmp_path):
    assert hp.site_forced(str(_layout(tmp_path, {"python.zip": "", "python._pth.bak": "import site\n"}))) is False


def test_unreadable_pth_fails_closed(tmp_path):
    exe = _layout(tmp_path, {})
    exe.with_name(EXE_PTH).mkdir()
    assert hp.site_forced(str(exe)) is True


def test_base_executable_pth_counts_for_a_redirector(tmp_path, monkeypatch):
    """A venv redirector (no Python DLL beside it) runs its base interpreter, whose ._pth then applies."""
    base = _layout(tmp_path, {"python._pth": "import site\n"})
    venv = tmp_path / "venv" / "Scripts" / "python.exe"
    venv.parent.mkdir(parents=True)
    _win(monkeypatch, executable=str(venv), _base_executable=str(base))
    assert hp.site_forced() is True
    assert hp.site_forced(str(venv.with_name("pythonw.exe"))) is False  # not sys.executable: only its own ._pth


def _symlink(monkeypatch, link: Path, target: Path) -> None:
    """A file symlink, or where this host cannot create one, a placeholder that Path.resolve maps to the target."""
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        link.write_bytes(b"")
        resolve = Path.resolve
        monkeypatch.setattr(Path, "resolve", lambda self, strict=False: target if self == link else resolve(self, strict))


def test_redirector_base_symlink_resolves_to_the_forced_pth(tmp_path, monkeypatch):
    """A redirector whose _base_executable is a symlink: the ._pth beside the link target still applies."""
    target = _layout(tmp_path, {"python._pth": "import site\n"})
    target.write_bytes(b"")
    link = tmp_path / "links" / "python.exe"
    link.parent.mkdir()
    _symlink(monkeypatch, link, target)
    venv = tmp_path / "venv" / "Scripts" / "python.exe"
    venv.parent.mkdir(parents=True)
    _win(monkeypatch, executable=str(venv), _base_executable=str(link))
    assert hp.site_forced() is True


def test_windows_exe_name_with_a_dot_keeps_its_full_name(tmp_path, monkeypatch):
    """Windows getpath replaces only a .exe/.dll suffix."""
    _win(monkeypatch)
    exe = _layout(tmp_path, {"python3.14._pth": "import site\n", "python3._pth": ""})
    assert hp.site_forced(str(exe.with_name("python3.14"))) is True


def test_executable_with_its_own_dll_ignores_the_base_pth(tmp_path, monkeypatch):
    """A venv copy with the DLL beside it loads that DLL, so only its own directory's ._pth files apply."""
    _win(monkeypatch)
    base = _layout(tmp_path, {hp._dll_stem() + "._pth": "import site\n"})
    venv = tmp_path / "venv" / "Scripts" / "python.exe"
    venv.parent.mkdir(parents=True)
    venv.with_name(hp._dll_stem() + ".dll").write_bytes(b"")
    _win(monkeypatch, executable=str(venv), _base_executable=str(base))
    assert hp.site_forced() is False
    venv.with_name("python._pth").write_text("import site\n", encoding="utf-8")
    assert hp.site_forced() is True


def _venv_and_base(tmp_path: Path, monkeypatch, platform: str, *, base_site: bool, own_dll: bool,
                   venv_site: bool = False) -> tuple[Path, Path]:
    """A fake base interpreter and venv executable, with `sys` in helper_python pointing at them."""
    fake = SimpleNamespace(platform=platform, version_info=sys.version_info)
    monkeypatch.setattr(hp, "sys", fake)
    base = tmp_path / "base" / "python.exe"
    venv = tmp_path / "venv" / "Scripts" / "python.exe"
    for exe in (base, venv):
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"")
    fake.executable, fake._base_executable = str(venv), str(base)
    names = {path: hp._pth_names(path)[-1] for path in (base, venv)}  # the executable-named ._pth on this platform
    names[base].write_text(".\n" + ("import site\n" if base_site else ""), encoding="utf-8")
    if venv_site:
        names[venv].write_text("import site\n", encoding="utf-8")
    if own_dll:
        venv.with_name(hp._dll_stem() + ".dll").write_bytes(b"")
    return venv, base


@pytest.mark.parametrize(("platform", "base_site", "own_dll", "venv_site", "chosen"), [
    ("win32", True, True, False, "venv"),  # a venv copy with its own DLL avoids the forced base
    ("win32", True, False, False, "base"),  # a redirector would start the base anyway: documented residual
    ("win32", True, True, True, "base"),  # no clean interpreter: launch as before, no refusal
    ("win32", False, True, False, "base"),  # base not forced: unchanged
    ("linux", True, False, False, "venv"),  # POSIX: the venv executable runs the base binary itself
    ("linux", False, False, False, "base"),
])
def test_isolated_base_interpreter_choice(tmp_path, monkeypatch, platform, base_site, own_dll, venv_site, chosen):
    venv, base = _venv_and_base(tmp_path, monkeypatch, platform, base_site=base_site, own_dll=own_dll,
                                venv_site=venv_site)
    assert hp.isolated_base_interpreter() == str({"venv": venv, "base": base}[chosen])


def test_posix_venv_symlink_to_a_forced_base_keeps_the_base(tmp_path, monkeypatch):
    """POSIX: a venv executable that symlinks to the forced base resolves to it, so it is no clean alternative."""
    venv, base = _venv_and_base(tmp_path, monkeypatch, "linux", base_site=True, own_dll=False)
    venv.unlink()
    _symlink(monkeypatch, venv, base)
    assert hp.isolated_base_interpreter() == str(base)


def test_cx_scratch_probe_launches_the_chosen_interpreter(tmp_path, monkeypatch):
    from peerhub.extensions.adapters import cx

    venv, _ = _venv_and_base(tmp_path, monkeypatch, "win32", base_site=True, own_dll=True)
    built = []

    def spawn(argv, **kwargs):
        built.append(argv)
        return SimpleNamespace(start=lambda **kwargs: (_ for _ in ()).throw(RuntimeError("stop")))

    monkeypatch.setattr(cx, "BoundedProcess", spawn)
    with pytest.raises(RuntimeError, match="stop"):
        cx._verify_test_scratch(SimpleNamespace(path=tmp_path), ["codex"], str(tmp_path), {}, ())
    argv = built[0]
    assert argv[argv.index("--") + 1] == str(venv) == hp.isolated_base_interpreter()


def test_windows_job_gate_launches_the_chosen_interpreter(tmp_path, monkeypatch):
    """The Windows branch of _start_gated, simulated (fake msvcrt, handles and Popen), so it runs on every host."""
    from peerhub.extensions.adapters import process

    venv, _ = _venv_and_base(tmp_path, monkeypatch, "win32", base_site=True, own_dll=True)
    launched = []
    fake_subprocess = SimpleNamespace(STARTUPINFO=lambda **kwargs: None, PIPE=-1, CREATE_NO_WINDOW=0,
                                      Popen=lambda argv, **kwargs: launched.append(argv))
    monkeypatch.setattr(process, "subprocess", fake_subprocess)
    monkeypatch.setattr(process, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(get_osfhandle=lambda fd: fd + 1000))
    monkeypatch.setattr(process.os, "set_handle_inheritable", lambda handle, inheritable: None, raising=False)
    proc = process.BoundedProcess(["peer"], stdin=None, cwd=".", env={})
    try:
        proc._start_gated(3, 4)
    finally:
        proc.cancel_launch()
    assert launched[0][0] == str(venv) == hp.isolated_base_interpreter()
    assert launched[0][1:3] == ["-I", "-S"]
    assert launched[0][4:6] == ["1003", "1004"] and launched[0][7:] == ["peer"]


def test_chosen_interpreter_on_this_host_runs_without_site():
    """Real host: the chosen interpreter loads no `site` under -I -S unless no clean interpreter exists here."""
    chosen = hp.isolated_base_interpreter()
    if hp.site_forced(chosen):
        pytest.skip("neither this host's base nor its executable is a clean interpreter (documented residual)")
    run = subprocess.run([chosen, "-I", "-S", "-B", "-c", "import sys; print('site' in sys.modules)"],
                         capture_output=True, text=True, timeout=60, check=False)
    assert (run.returncode, run.stdout.strip()) == (0, "False"), run.stderr


@pytest.mark.parametrize("which", ["executable", "_base_executable"])
def test_detector_agrees_with_this_hosts_interpreters(which):
    """Runs this host's own interpreters (test only; site_forced never runs one) under the helper flags."""
    interpreter = getattr(sys, which, None) or sys.executable
    run = subprocess.run([interpreter, "-I", "-S", "-B", "-c", "import sys; print('site' in sys.modules)"],
                         capture_output=True, text=True, timeout=60, check=False)
    assert run.returncode == 0, run.stderr
    loaded = run.stdout.strip() == "True"
    forced = hp.site_forced(interpreter)
    assert forced is loaded or (forced and which == "executable")  # only a redirector may be over-reported


def _force(monkeypatch, forced: bool) -> None:
    monkeypatch.setattr(hp, "site_forced", lambda interpreter=None: forced)


def test_site_forced_issue_builder(monkeypatch):
    _force(monkeypatch, False)
    assert hp.site_forced_issue() is None
    _force(monkeypatch, True)
    issue = hp.site_forced_issue()
    assert issue is not None and issue["class"] == "helper_python_site_forced" and issue["path"] == sys.executable
    line = hp.format_site_forced_issue(issue)
    assert line.startswith(f"WARNING helper_python_site_forced: {sys.executable};") and "venv" in line


def _diag(tmp_path, capsys, *argv):
    from peerhub.cli.app import main

    db = tmp_path / "core.db"
    if not db.exists():
        assert main(["--db", str(db), "peer", "register", "--peer", "local", "--name", "local"]) == 0
        capsys.readouterr()
    code = main(["--db", str(db), "diag", *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_diag_warns_when_site_forced(tmp_path, monkeypatch, capsys):
    _force(monkeypatch, True)
    _, _, err = _diag(tmp_path, capsys, "--plan")
    assert err.count("WARNING helper_python_site_forced:") == 1 and "venv" in err
    _, _, err = _diag(tmp_path, capsys)
    assert err.count("WARNING helper_python_site_forced:") == 1
    _force(monkeypatch, False)
    assert "helper_python_site_forced" not in _diag(tmp_path, capsys, "--plan")[2]


def test_diag_plan_json_helper_python_key(tmp_path, monkeypatch, capsys):
    _force(monkeypatch, True)
    for argv in (("--plan", "--json"), ("--plan", "--json", "--brief"), ("--plan", "--json", "--monitor", "summary"),
                 ("--json",)):
        _, out, err = _diag(tmp_path, capsys, *argv)
        data = json.loads(out)
        assert "helper_python" in data, (argv, out[:600], err)
        assert data["helper_python"]["class"] == "helper_python_site_forced", argv
        assert data["helper_python"]["path"] == sys.executable and "helper_python_site_forced" not in err
    _force(monkeypatch, False)
    for argv in (("--plan", "--json"), ("--plan", "--json", "--monitor", "summary"), ("--json",)):
        assert "helper_python" not in json.loads(_diag(tmp_path, capsys, *argv)[1])


@pytest.mark.parametrize("worker", [False, True])
def test_ask_start_warns_once_not_in_batch_worker(tmp_path, monkeypatch, capsys, worker):
    import peerhub._model_config as policy
    from peerhub.cli import ask_cmd
    from peerhub.cli.app import main

    _force(monkeypatch, True)
    if worker:
        monkeypatch.setattr(policy, "pop_batch_timeouts", lambda: "payload")
        monkeypatch.setattr(ask_cmd, "decode_batch_timeouts", lambda *args: object())  # a validated worker
        monkeypatch.setattr(ask_cmd, "batch_timeout_scope", lambda *args: None)
    main(["--db", str(tmp_path / "core.db"), "ask", "cx", "x", "--dry-run", "--json", "--workspace", str(tmp_path)])
    captured = capsys.readouterr()
    stderr = json.loads(captured.out).get("stderr", "")
    assert stderr.count("WARNING helper_python_site_forced:") == (0 if worker else 1)
    assert captured.err.count("WARNING helper_python_site_forced:") == (0 if worker else 1)  # shown live too


def test_quiet_json_ask_keeps_early_warnings_in_the_json_field_only(tmp_path, monkeypatch, capsys):
    from peerhub.cli import ask_cmd
    from peerhub.cli.app import main
    from peerhub.extensions import venv_base

    _force(monkeypatch, True)
    monkeypatch.setattr(venv_base, "base_interpreter_issue", lambda workspace: {"class": "venv_base_unreadable", "path": "X"})
    monkeypatch.setattr(ask_cmd, "_direct_ask", lambda ask: lambda *args, **kwargs: {
        "status": "error", "error": {"code": "spy", "message": "spy"}, "session": None, "response": None})
    for flags, printed in ((["--json"], 1), (["--json", "--quiet"], 0)):
        main(["--db", str(tmp_path / "core.db"), "ask", "cx", "x", "--class", "review", "-p", "cx.standard", "-w", str(tmp_path), *flags])
        captured = capsys.readouterr()
        stderr = json.loads(captured.out)["stderr"]
        for text in ("WARNING helper_python_site_forced:", "venv_base_unreadable"):
            assert (stderr.count(text), captured.err.count(text)) == (1, printed), (flags, text)


def _hook_command(settings: dict) -> dict:
    return settings["hooks"][hooks.CC_METHOD][0]["hooks"][0]


def test_cc_capture_hook_omitted_when_site_forced(tmp_path, monkeypatch):
    exe = _layout(tmp_path, {EXE_PTH: "python314.zip\n.\nimport site\n"})
    monkeypatch.setattr(hooks, "sys", SimpleNamespace(executable=str(exe)))
    assert hooks._settings(tmp_path) == {}

    exe.with_name(EXE_PTH).write_text("python314.zip\n.\n", encoding="utf-8")
    command = _hook_command(hooks._settings(tmp_path))
    assert command["command"] == str(exe)


def test_cc_capture_omission_keeps_launch_settings_and_records_no_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(hooks, "site_forced", lambda interpreter: True)
    scope = (tmp_path / "evidence.json", (), "signature")
    monkeypatch.setattr(hooks, "_hook_scope", lambda *args: scope)
    saved = []
    monkeypatch.setattr(hooks.cache, "save", lambda *args: saved.append(args))
    gate = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command"}]}]}, "permissions": {}}

    capture = hooks.prepare_capture(["claude"], tmp_path, {}, frozenset(), (), resumed=False, settings=gate)
    assert capture is not None and capture.location is None
    written = json.loads(Path(capture.args[1]).read_text(encoding="ascii"))
    assert written == gate
    capture.finish("session")
    assert saved == []
    assert hooks.prepare_capture(["claude"], tmp_path, {}, frozenset(), (), resumed=False) is None


def test_cc_capture_hook_emitted_command_is_what_runs(tmp_path):
    """The emitted settings are executed as-is (no second copy of the argument list) and run with no `site`."""
    if hp.site_forced(sys.executable):
        pytest.skip("this interpreter's ._pth forces site; the hook is omitted (covered above)")
    command = _hook_command(hooks._settings(tmp_path))
    payload = {"hook_event_name": "InstructionsLoaded", "file_path": str(tmp_path / "CLAUDE.md"),
               "memory_type": "Project", "load_reason": "session_start", "session_id": "s"}
    run = subprocess.run([command["command"], *command["args"]], input=json.dumps(payload).encode("ascii"),
                         capture_output=True, timeout=60, check=False)
    assert run.returncode == 0, run.stderr
    assert Path(command["args"][-2]) == Path(cc_instruction_hook.__file__).resolve()
    assert len(list(tmp_path.glob("*.event"))) == 1


def _embedded_copy(tmp_path: Path, pth: str) -> tuple[Path, Path]:
    """A Windows embedded-style layout built from this host's own base interpreter (nothing downloaded): the
    executable and DLL copied beside a DLL-named ._pth whose paths point at the host stdlib."""
    import ctypes

    base = Path(sys._base_executable)
    buffer = ctypes.create_unicode_buffer(32768)
    ctypes.windll.kernel32.GetModuleFileNameW(ctypes.c_void_p(sys.dllhandle), buffer, len(buffer))
    dll = Path(buffer.value)
    root = tmp_path / "embedded"
    (root / "Lib" / "site-packages").mkdir(parents=True)
    for source in (base, dll, *(dll.parent / name for name in ("vcruntime140.dll", "vcruntime140_1.dll"))):
        if source.is_file():
            shutil.copy2(source, root / source.name)
    marker = tmp_path / "marker"
    for folder in (root, root / "Lib" / "site-packages"):
        (folder / "zz_marker.pth").write_text(f"import pathlib; pathlib.Path({str(marker)!r}).touch()\n",
                                              encoding="utf-8")
    stdlib = Path(json.__file__).resolve().parents[1]
    (root / (dll.stem + "._pth")).write_text(f"{stdlib}\n.\n{pth}", encoding="utf-8")
    return root / base.name, marker


@pytest.mark.skipif(not hasattr(sys, "dllhandle"), reason="Windows only: copies this host's shared-DLL CPython (#1188)")
@pytest.mark.parametrize("pth", ["# comment\nimport site\n", "#import site\n"])
def test_detector_agrees_with_a_real_embedded_layout(tmp_path, pth):
    exe, marker = _embedded_copy(tmp_path, pth)
    run = subprocess.run([str(exe), "-I", "-S", "-B", "-c", "import sys; print('site' in sys.modules)"],
                         capture_output=True, text=True, timeout=60, check=False, cwd=tmp_path)
    assert run.returncode == 0, run.stderr
    loaded = run.stdout.strip() == "True"
    assert hp.site_forced(str(exe)) is loaded is ("import site\n" in pth.replace("#import", ""))
    assert marker.exists() is loaded
