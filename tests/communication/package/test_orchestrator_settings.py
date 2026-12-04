import pytest


def test_orchestrator_settings_validate_and_render(monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.config_data.orchestrator_settings import load_orchestrator_settings, render_orchestrator_settings

    rows = load_orchestrator_settings()
    rendered = render_orchestrator_settings().splitlines()
    assert len(rows) == len(rendered) == 5
    assert "default 30000 characters (range 4000–128000" in rendered[0]
    assert "advisory." in rendered[1]
    assert all("unverified" in line for line in rendered[2:])

    data = '''
schema_version = 1
[[settings]]
cli = "cc"
key = "bashOutputMaxChars"
source = "settings"
status = "verified"
checked = 2026-12-03
effect = "Résumé"
default = 9000
min = 4000
max = 128000
unit = "characters"
'''
    assert "default 9000 characters" in render_orchestrator_settings(
        load_orchestrator_settings(data.replace("\n", "\r\n")))
    demoted = '''
schema_version = 1
[[settings]]
cli = "cc"
key = "bashEditDiffEnabled"
source = "settings"
status = "unverified"
checked = 2026-12-03
effect = "Edit notices"
settles = "Confirm the override and effect."
env_override = "CLAUDE_CODE_BASH_EDIT_DIFF"
'''
    assert render_orchestrator_settings(load_orchestrator_settings(demoted)) == (
        "CC bashEditDiffEnabled: unverified, do not set. Edit notices Check: Confirm the override and effect.")
    for invalid in (data.replace("9000", "true"), data.replace("schema_version = 1", "schema_version = true"),
                    data.replace("verified", "unverified"), data + "target = 9000\n",
                    data + "[workspace_pilot]\nrestart = 'pending'\n", data.replace("source", "unknown"),
                    data.replace("128000", "128001"), data + 'env_override = "CLAUDE_CODE_BASH_EDIT_DIFF"\n',
                    demoted.replace('settles = "Confirm the override and effect."', ""),
                    demoted.replace("CLAUDE_CODE_BASH_EDIT_DIFF", "OTHER_OVERRIDE"), "schema_version = 1"):
        with pytest.raises(ValueError, match="Invalid orchestrator settings data"):
            load_orchestrator_settings(invalid)
    assert load_orchestrator_settings("schema_version = 1\nsettings = []") == []
    assert render_orchestrator_settings([]) == "Settings data unavailable. Check your CLI schema."

    def missing(package: str) -> None:
        raise FileNotFoundError(package)

    from peerhub.config_data import orchestrator_settings

    monkeypatch.setattr(orchestrator_settings, "files", missing)
    with pytest.raises(FileNotFoundError):
        load_orchestrator_settings()
    assert render_orchestrator_settings() == render_orchestrator_settings([])
