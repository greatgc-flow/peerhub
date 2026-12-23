"""Check relative Markdown links in repository documentation."""
import argparse
from functools import cache
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
LINKS = re.compile(
    r'!?\[[^\]\n]+\]\(<?([^\s>]+?)>?(?:\s+"[^"]*")?\)'
    r'|^ {0,3}\[[^\]]+\]:[ \t]*<?([^\s>]+)>?',
    re.M,
)
FENCES = re.compile(r'^ {0,3}(`{3,}|~{3,}).*?(?:\n {0,3}\1[ \t]*$|\Z)', re.M | re.S)


def content(path: Path) -> str:
    return FENCES.sub(lambda match: '\n' * match[0].count('\n'), path.read_text(encoding='utf-8'))


def anchors(path: Path) -> set[str]:
    return anchors_of(content(path))


@cache  # by text, not by path: a changed or patched file never answers with the anchors of its old text
def anchors_of(body: str) -> set[str]:
    found = set(re.findall(r'\b(?:id|name)=["\']([^"\']+)["\']', body))
    counts: dict[str, int] = {}
    for heading in re.findall(r'^ {0,3}#{1,6}\s+(.+)$', body, re.M):
        slug = re.sub(r'[^\w\- ]', '', heading.strip().lower()).replace(' ', '-')
        count = counts.get(slug, 0)
        found.add(f'{slug}-{count}' if count else slug)
        counts[slug] = count + 1
    return found


def main(*, changed: set[Path] | None = None) -> int:
    broken = 0
    paths = {ROOT / 'README.md', *(ROOT / 'docs').rglob('*.md')}
    if changed is not None:
        paths.update(ROOT.glob('*.md'))
        paths.update(path for path in changed if path.suffix.lower() == '.md' and path.is_file())
    for path in sorted(paths):
        body = content(path)
        for match in LINKS.finditer(body):
            raw = match[1] or match[2]
            if raw.startswith(('/', '<', '`')) or re.match(r'^[\w+.-]+:', raw):
                continue
            url = urlsplit(raw)
            target = (path.parent / unquote(url.path)).resolve() if url.path else path
            if changed is not None and path not in changed and target not in changed:
                continue
            fragment = unquote(url.fragment).lower()
            if not target.exists() or (
                fragment and target.suffix.lower() == '.md' and fragment not in anchors(target)
            ):
                line = body.count('\n', 0, match.start()) + 1
                print(f'{path.relative_to(ROOT).as_posix()}:{line}: {raw}')
                broken += 1
    print(f'{broken} broken relative links')
    return int(broken > 0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--range', nargs=2, metavar=('BASE', 'HEAD'))
    args = parser.parse_args()
    changed = None
    if args.range is not None:
        from tools.ci_platform import changed_paths

        changed = {ROOT / path for path in changed_paths(ROOT, *args.range)}
    raise SystemExit(main(changed=changed))
