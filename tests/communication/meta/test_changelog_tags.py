"""Verify that CHANGELOG.md release headings match git tags."""

import re
from pathlib import Path

import pytest

from tools import lint_changelog
from tools.lint_changelog import lint_changelog_tags


def test_changelog_release_headings_match_git_tags() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    missing = lint_changelog_tags(repo_root)
    assert not missing, f"CHANGELOG.md contains release headings missing git tags: {missing}"


def test_repository_changelog_uses_fragments() -> None:
    lint_changelog.lint_pending_changelog(Path(__file__).resolve().parents[3])


@pytest.mark.parametrize("name", ["x.MD", "x.txt", "sub/x.md", ".md", "folder.md/"])
def test_lint_rejects_entries_outside_the_fragment_format(tmp_path: Path, name: str) -> None:
    (tmp_path / "CHANGELOG.md").write_text("## [Unreleased]\n\n## [1.2.3]\n\n- Old.\n", encoding="utf-8")
    path = tmp_path / "changelog.d" / name
    if name.endswith("/"):
        path.mkdir(parents=True)
    else:
        path.parent.mkdir(parents=True)
        path.write_text("- Valid bullet.\n", encoding="utf-8")
    entry = f"changelog.d/{name.split('/')[0]}"
    with pytest.raises(ValueError, match=re.escape(entry)):
        lint_changelog.lint_pending_changelog(tmp_path)


def test_fragment_path_requires_a_name_before_the_extension() -> None:
    assert lint_changelog.is_fragment_path("changelog.d/example.md")
    assert not lint_changelog.is_fragment_path("changelog.d/.md")


@pytest.mark.parametrize("body", ["", "\n", "- \n", "### Heading\n- Entry.\n", "- Entry.\ncontinued\n",
                                  "- Entry.\n\n- Another.\n", "* Entry.\n"])
def test_fragment_requires_nonempty_bullet_lines(body: str) -> None:
    with pytest.raises(ValueError, match=r"changelog\.d/example\.md"):
        lint_changelog.fragment_bullets("changelog.d/example.md", body)


@pytest.mark.parametrize(
    ("headings", "tags", "expected"),
    [
        (["0.15.0", "0.14.0", "0.13.0"], {"v0.13.0"}, ["0.14.0"]),
        (["0.15.0", "0.14.0"], {"v0.14.0"}, []),
        (["Unreleased", "0.14.0"], {"v0.14.0"}, []),
        (["0.16.0", "0.14.0"], {"v0.14.0"}, ["0.16.0"]),
        (["0.14.0"], {"0.14.0"}, []),
    ],
    ids=["missing-historical-tag", "pending-current-release", "unreleased",
         "future-release-needs-tag", "unprefixed-tag"],
)
def test_changelog_tag_policy(
    monkeypatch: pytest.MonkeyPatch,
    headings: list[str], tags: set[str], expected: list[str],
) -> None:
    repo_root = Path("pending-release")
    files = {
        repo_root / "peerhub" / "_version.py": '__version__ = "0.15.0"\n',
        repo_root / "CHANGELOG.md": "".join(
            f"## [{version}]\n\nRelease notes.\n\n" for version in headings
        ),
    }
    read_text = Path.read_text

    def read_fixture(path: Path, *args, **kwargs) -> str:
        if path in files:
            return files[path]
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_fixture)
    monkeypatch.setattr(lint_changelog, "get_git_tags", lambda _root: tags)
    assert lint_changelog_tags(repo_root) == expected
