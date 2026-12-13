from peerhub.extensions.venv_base import base_interpreter_issue, format_issue


def test_reports_missing_base_interpreter_with_exact_path(tmp_path):
    base = tmp_path / "python versions" / "3.12"
    env = tmp_path / "workspace" / ".venv"
    env.mkdir(parents=True)
    (env / "pyvenv.cfg").write_text(f"home = {base}\n", encoding="utf-8")

    issue = base_interpreter_issue(env.parent)

    assert issue == {"class": "venv_base_unreadable", "path": str(base)}
    assert "sandbox identity and Users" in format_issue(issue)
    assert str(base) in format_issue(issue)


def test_accepts_existing_readable_base_and_skips_missing_venv(tmp_path):
    base = tmp_path / "python"
    base.mkdir()
    env = tmp_path / "workspace" / ".venv"
    env.mkdir(parents=True)
    (env / "pyvenv.cfg").write_text(f"home = {base}\n", encoding="utf-8")

    assert base_interpreter_issue(env.parent) is None
    assert base_interpreter_issue(tmp_path / "empty") is None


def test_permission_failure_reports_base(monkeypatch, tmp_path):
    base = tmp_path / "private-python"
    env = tmp_path / "workspace" / ".venv"
    env.mkdir(parents=True)
    (env / "pyvenv.cfg").write_text(f"home = {base}\n", encoding="utf-8")
    original_stat = type(base).stat

    def denied(path, *args, **kwargs):
        if path == base:
            raise PermissionError(str(base))
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(type(base), "stat", denied)
    assert base_interpreter_issue(env.parent) == {"class": "venv_base_unreadable", "path": str(base)}




def test_oversized_or_relative_config_is_ignored_without_warning(tmp_path):
    env = tmp_path / "workspace" / ".venv"
    env.mkdir(parents=True)
    cfg = env / "pyvenv.cfg"
    cfg.write_text("home = relative/path\n", encoding="utf-8")
    assert base_interpreter_issue(env.parent) is None
    cfg.write_text("#" * 20000 + "\nhome = " + str(tmp_path / "missing") + "\n", encoding="utf-8")
    assert base_interpreter_issue(env.parent) is None
    cfg.write_bytes(b"home = \xff\xfe\n")
    assert base_interpreter_issue(env.parent) is None
