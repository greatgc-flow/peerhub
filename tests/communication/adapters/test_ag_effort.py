from peerhub.extensions.adapters.ag import AgSpec


def test_none_effort_model_slug() -> None:
    spec = AgSpec()
    slug = "gemini-example-none"
    assert spec.profile_model_family(slug) == "gemini-example"
    assert spec.profile_effort(slug, None) == "none"
    assert spec.profile_effort(slug, "low") == "low"
    assert spec.parse_model_catalog(f"{slug}\tExample", "") == {slug: frozenset({"none"})}
