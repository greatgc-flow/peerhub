from pathlib import Path

import pytest

from peerhub.extensions.adapters.ag import AgSpec
from peerhub.extensions.adapters.profiles import packaged_profile_layer, resolve_profile

AG_PROFILES = sorted(name for name in packaged_profile_layer()["profiles"] if name.startswith("ag."))
assert AG_PROFILES, "no packaged ag profiles"  # an empty layer must fail, not skip (#1145)


@pytest.mark.parametrize("profile", AG_PROFILES)
def test_packaged_ag_profiles_pin_effort_in_the_slug(profile: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1145: agy takes the effort from the model slug suffix and rejects a different `--effort` beside it.

    Every packaged ag profile must keep a suffixed slug and launch with `--model <slug>` and no `--effort`.
    """
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "config"))
    spec = AgSpec()
    model, effort = resolve_profile("ag", profile, tmp_path)
    assert model is not None and effort is None
    suffix = spec.profile_effort(model, None)
    assert suffix is not None and model.endswith(f"-{suffix}")
    assert spec.supported_profile_efforts(model) == frozenset({suffix})
    argv = spec.argv(model, effort, "PONG")
    assert argv[argv.index("--model") + 1] == model
    assert "--effort" not in argv


def test_none_effort_model_slug() -> None:
    spec = AgSpec()
    slug = "gemini-example-none"
    assert spec.profile_model_family(slug) == "gemini-example"
    assert spec.profile_effort(slug, None) == "none"
    assert spec.profile_effort(slug, "low") == "low"
    assert spec.parse_model_catalog(f"{slug}\tExample", "") == {slug: frozenset({"none"})}
