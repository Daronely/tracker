"""scripts/assets.py: every page links the site's own CSS and JS with a ?v= that is the hash of the file it gets."""

import hashlib
import re
import shutil
from pathlib import Path

import pytest

from scripts import assets, build_campaigns

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
# A same-site stylesheet or script URL, versioned or not, in a page or a module.
ANY_URL = re.compile(
    r'\b(?:href|src)="([^"#:?]+\.(?:css|js|mjs)(?:\?v=\w+)?)"|(["\'])(\.\.?/[^"\'#:?]+\.(?:js|mjs|py)(?:\?v=\w+)?)\2'
)


def sha10(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


def refs(path: Path) -> list[str]:
    return [m.group(1) or m.group(3) for m in ANY_URL.finditer(path.read_text(encoding="utf-8"))]


def resolve(site: Path, owner: Path, ref: str) -> Path:
    ref = ref.split("?")[0]
    return site / ref.removeprefix("/tracker/") if ref.startswith("/tracker/") else (owner.parent / ref).resolve()


@pytest.fixture
def stamped(tmp_path):
    site = tmp_path / "site"
    shutil.copytree(SITE, site)
    assets.stamp(site)
    return site.resolve()


def test_generated_pages_link_the_hash_of_the_stylesheet():
    links = build_campaigns.stylesheets("../")
    assert f'href="../brand.css?v={sha10(SITE / "brand.css")}"' in links
    assert f'href="../style.css?v={sha10(SITE / "style.css")}"' in links
    assert links.index("brand.css") < links.index("style.css")  # style.css overrides brand.css, as before


def test_no_generator_writes_an_unversioned_link():
    # A new page template has to use build_campaigns.stylesheets() or assets.url(), not a plain href.
    plain = re.compile(r'(?:href|src)="(?:\{root\}|\.\./|/tracker/)?[\w./-]*\.(?:css|m?js)"')
    found = [
        f"{path.name}:{n}"
        for path in sorted((ROOT / "scripts").glob("*.py"))
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if plain.search(line)
    ]
    assert found == []


def test_stamp_versions_every_same_site_asset_with_its_own_hash(stamped):
    checked = 0
    for page in [*stamped.rglob("*.html"), *stamped.rglob("*.mjs")]:
        for ref in refs(page):
            assert "?v=" in ref, f"{page.relative_to(stamped)}: {ref} isn't versioned"
            assert ref.split("?v=")[1] == sha10(resolve(stamped, page, ref)), f"{page.name}: {ref} is stale"
            checked += 1
    # The pages and modules this is about: the home page's scripts, the 404 page's absolute URLs, the checker's modules.
    home, not_found, check = (refs(stamped / p) for p in ("index.html", "404.html", "check/index.html"))
    assert {r.split("?")[0] for r in home} >= {"brand.css", "home.css", "logic.js", "app.js", "lab.js"}
    assert {r.split("?")[0] for r in not_found} >= {"/tracker/brand.css", "/tracker/style.css", "/tracker/not-found.js"}
    assert {r.split("?")[0] for r in check} >= {"../brand.css", "check.css", "check.mjs"}
    assert {r.split("?")[0] for r in refs(stamped / "check/worker.mjs")} >= {"./check-logic.mjs", "./driver.py"}
    assert {r.split("?")[0] for r in refs(stamped / "check/check.mjs")} >= {"./check-logic.mjs", "./worker.mjs"}
    assert checked >= 18


def test_stamp_is_idempotent_and_a_module_change_reaches_the_page(stamped):
    before = {p: p.read_bytes() for p in stamped.rglob("*") if p.is_file()}
    assert assets.stamp(stamped) == []
    assert before == {p: p.read_bytes() for p in stamped.rglob("*") if p.is_file()}

    # A changed check-logic.mjs gives worker.mjs and check.mjs new URLs, and so the page loads a new check.mjs.
    fresh = stamped.parent / "fresh"
    shutil.copytree(SITE, fresh)
    with (fresh / "check" / "check-logic.mjs").open("a", encoding="utf-8") as f:
        f.write("\n// changed\n")
    assets.stamp(fresh)
    page = (stamped / "check/index.html").read_text(encoding="utf-8")
    changed = (fresh / "check/index.html").read_text(encoding="utf-8")
    assert re.search(r'check\.mjs\?v=(\w+)', page)[1] != re.search(r'check\.mjs\?v=(\w+)', changed)[1]
    assert re.search(r'brand\.css\?v=(\w+)', page)[1] == re.search(r'brand\.css\?v=(\w+)', changed)[1]


def test_stamp_stops_on_a_link_to_a_missing_file(tmp_path):
    (tmp_path / "index.html").write_text('<link rel="stylesheet" href="gone.css">', encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="gone.css"):
        assets.stamp(tmp_path)


def test_stamp_leaves_other_sites_and_versioned_urls_alone(tmp_path):
    (tmp_path / "a.css").write_text("a{}", encoding="utf-8")
    page = (
        '<link rel="stylesheet" href="/wheelgap/x.css"><script src="https://cdn.example/x.js"></script>'
        '<link rel="stylesheet" href="a.css?v=0123456789">'
    )
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    assert assets.stamp(tmp_path) == []


def test_the_deploy_stamps_the_hand_written_pages_right_after_copying_them():
    scan = (ROOT / ".github/workflows/scan.yml").read_text(encoding="utf-8")
    lines = [line.strip() for line in scan.splitlines() if line.strip() and not line.strip().startswith("#")]
    at = lines.index("cp -r site/. _site/")
    assert lines[at + 1] == "python3 scripts/assets.py _site"
