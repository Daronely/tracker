"""Versioned URLs for the site's own stylesheets and scripts.

    python3 scripts/assets.py _site

GitHub Pages lets a browser reuse a file for 10 minutes, so right after a deploy a returning visitor could get the new
HTML with the old brand.css. So every page links the site's own CSS and JS as `name?v=<first 10 hex of its sha256>`:
a changed file gets a new URL, which no browser has cached.

The generated pages call url() as they write their <link> tags. The hand-written pages and modules in site/
(index.html, 404.html, check/) stay plain in the repository, and the deploy stamps its copy of them (the command above,
right after site/ is copied to _site): stamp() adds the version to each same-site .css, .js, .mjs or .py URL in their
<link href>, <script src> and module imports, after first stamping what that file itself loads, so a change to
check-logic.mjs also gives worker.mjs, check.mjs and check/index.html new URLs. Already-versioned URLs are left as
they are, so stamping twice changes nothing.
"""

from __future__ import annotations

import functools
import hashlib
import re
import sys
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent / "site"
# The site's path on wheelgap.github.io, which 404.html's URLs start with (GitHub serves it at any depth).
SITE_PATH = "/tracker/"
LENGTH = 10
# <link href> and <script src> in a page; an `a href` to a .js file would be versioned too, which is harmless.
HTML_URL = re.compile(r'\b(href|src)="([^"?#:]+\.(?:css|js|mjs))"')
# A relative string literal in a module: import ... from "./x.mjs", new URL("./worker.mjs", import.meta.url), and
# the worker's new URL("./driver.py", import.meta.url).
MODULE_URL = re.compile(r'(["\'])(\.\.?/[^"\'?#:]+\.(?:js|mjs|py))\1')


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:LENGTH]


@functools.cache
def version(name: str) -> str:
    """The version of site/<name>, a file that loads nothing itself (a stylesheet)."""
    return digest((SITE / name).read_bytes())


def url(name: str, root: str = "") -> str:
    """`<root><name>?v=<version>`: the URL a generated page links site/<name> with, root being the way up to the
    site's top ("../" from a page one folder down)."""
    return f"{root}{name}?v={version(name)}"


def stylesheets(root: str) -> str:
    """The two stylesheets every generated page links: the shared brand.css, then the tracker's style.css."""
    return (
        f'  <link rel="stylesheet" href="{url("brand.css", root)}">\n'
        f'  <link rel="stylesheet" href="{url("style.css", root)}">'
    )


def stamp(site: Path) -> list[Path]:
    """Version the same-site asset URLs in every .html and .mjs file under `site`; returns the files it changed. A URL
    to a file that isn't there raises FileNotFoundError, so a broken link stops the build."""
    site = site.resolve()
    versions: dict[Path, str] = {}
    pending: set[Path] = set()
    changed: list[Path] = []

    def target(owner: Path, ref: str) -> Path | None:
        if ref.startswith(SITE_PATH):
            return site / ref[len(SITE_PATH) :]
        if ref.startswith("/"):
            return None  # another site on wheelgap.github.io
        return (owner.parent / ref).resolve()

    def version_of(path: Path) -> str:
        if path in versions:
            return versions[path]
        if path in pending:
            raise ValueError(f"{path}: loads itself through its imports")
        if not path.is_file():
            raise FileNotFoundError(f"{path.relative_to(site)} is linked but isn't in the site")
        pending.add(path)
        rewrite(path)
        pending.discard(path)
        versions[path] = digest(path.read_bytes())
        return versions[path]

    def rewrite(path: Path) -> None:
        pattern = {".html": HTML_URL, ".mjs": MODULE_URL}.get(path.suffix)
        if pattern is None:
            return
        text = path.read_text(encoding="utf-8")

        def add(m: re.Match) -> str:
            ref = m.group(2)
            dest = target(path, ref)
            if dest is None:
                return m.group(0)
            return m.group(0).replace(ref, f"{ref}?v={version_of(dest)}", 1)

        new = pattern.sub(add, text)
        if new != text:
            path.write_text(new, encoding="utf-8")
            changed.append(path)

    for path in sorted(site.rglob("*")):
        if path.suffix in (".html", ".mjs"):
            version_of(path.resolve())
    return changed


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: python3 scripts/assets.py SITE_DIR", file=sys.stderr)
        return 2
    for path in stamp(Path(argv[0])):
        print(f"versioned the asset URLs in {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
