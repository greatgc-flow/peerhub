"""An unknown profile names the command that lists the valid ones, for every peer (2026-11-13 profile restructure)."""
import pytest

from peerhub.extensions.adapters.profiles import packaged_profile_layer, resolve_profile


@pytest.mark.parametrize("peer", ["ag", "cc", "cx"])
def test_unknown_profile_error_points_to_profile_list(peer, tmp_path):
    with pytest.raises(ValueError) as excinfo:
        resolve_profile(peer, f"{peer}.terra-retired", tmp_path)
    message = str(excinfo.value)
    assert f"unknown model profile '{peer}.terra-retired'" in message
    assert "run 'peerhub profile list' to see valid profiles" in message
    assert "(retired by a release)" not in message


@pytest.mark.parametrize("name", packaged_profile_layer()["retired_profiles"])
def test_retired_packaged_profile_is_identified(name, tmp_path):
    with pytest.raises(ValueError) as excinfo:
        resolve_profile(name.split(".", 1)[0], name, tmp_path)
    assert str(excinfo.value).startswith(f"unknown model profile {name!r} (retired by a release);")
    assert "run 'peerhub profile list' to see valid profiles" in str(excinfo.value)


def test_user_profile_and_retirement_key_do_not_inherit_packaged_retirement(tmp_path, monkeypatch):
    home = tmp_path / "config"
    home.mkdir()
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(home))
    name = packaged_profile_layer()["retired_profiles"][0]
    (home / "models.toml").write_text(
        f'schema_version = 1\nretired_profiles = ["cc.never-a-real-profile"]\n'
        f'[profiles."{name}"]\nselection_mode = "pinned"\nmodel = "local-model"\n', encoding="utf-8",
    )
    assert resolve_profile(name.split(".", 1)[0], name, tmp_path)[0] == "local-model"
    with pytest.raises(ValueError) as excinfo:
        resolve_profile("cc", "cc.never-a-real-profile", tmp_path)
    assert "(retired by a release)" not in str(excinfo.value)
