"""Publish the "Install-time builds" page from the nightly scan (data/coverage.json): how many of the top packages
pip and uv build from source when they install them, and so run the package's own build code, per Python and
platform, and which ones on the most common target.

    python3 scripts/build_install_builds.py data/coverage.json _site

Writes <site>/platforms/install-builds/index.html and adds it to <site>/sitemap.xml, so run it after build_pages.py, which
writes the sitemap, and after build_lockdown_page.py and build_failed_building_wheel.py, whose pages it links once
they're built. Plain HTML, no JavaScript, under the site's usual CSP; every value from the file is escaped. A
file of another shape stops with an error, so the publish step can warn and leave the page out.
"""

from __future__ import annotations

import html
import json
import sys
from pathlib import Path

if __package__:  # imported as scripts.build_install_builds (the tests)
    from . import build_campaigns, build_pages, build_platform_pages
else:
    import build_campaigns
    import build_pages
    import build_platform_pages

BASE = build_pages.BASE_URL
URL = f"{BASE}platforms/install-builds/"
ROOT = "../../"
NAME = "Install-time builds"
TITLE = f"{NAME}: the top Python packages that run their own build code when you install them"
# The target the package list is for: the most common one people deploy to.
MAIN = "3.14 linux-x86_64"
MAIN_SHOWN = "Python 3.14 on Linux x86_64"
# Rows of the summary table, named as the package pages name them; Pyodide can't build from source.
PLATFORM_NAMES = {k: v for k, v in build_pages.PLATFORM_NAMES.items() if k != "pyodide"}
LIMITS = 50  # packages listed for MAIN


def check(data: object) -> list[str]:
    """What's wrong with a coverage file for this page, or []."""
    if not isinstance(data, dict):
        return ["not a JSON object"]
    problems = []
    targets = data.get("targets")
    packages = data.get("packages")
    if not isinstance(targets, list) or not all(
        isinstance(t, dict) and all(isinstance(t.get(k), str) for k in ("label", "python", "platform")) for t in targets
    ):
        problems.append("targets isn't a list of targets with labels, Pythons and platforms")
    if not isinstance(packages, list):
        problems.append("packages isn't a list")
    elif isinstance(targets, list):
        for p in packages:
            if not isinstance(p, dict) or not isinstance(p.get("name"), str) or not isinstance(p.get("rank"), int):
                problems.append("a package has no name or rank")
                break
            results = p.get("results")
            if not isinstance(results, list) or len(results) != len(targets):
                problems.append(f"{p['name']}: results don't match the targets")
                break
    labels = [t.get("label") for t in targets] if isinstance(targets, list) else []
    if MAIN not in labels:
        problems.append(f"no {MAIN} target")
    return problems


def counts(data: dict) -> dict[str, int]:
    """Per target label, how many of the packages build from source there (status `source`)."""
    labels = [t["label"] for t in data["targets"]]
    out = dict.fromkeys(labels, 0)
    for p in data["packages"]:
        for label, status in zip(labels, p["results"], strict=True):
            if status == "source":
                out[label] += 1
    return out


def building(data: dict, label: str) -> list[dict]:
    """The packages that build from source on `label`, by rank."""
    i = [t["label"] for t in data["targets"]].index(label)
    return sorted((p for p in data["packages"] if p["results"][i] == "source"), key=lambda p: p["rank"])


def _summary(data: dict, built: dict[str, int]) -> str:
    """Platforms down, Pythons across: how many build from source on each."""
    e = html.escape
    pythons: list[str] = []
    platforms: list[str] = []
    for t in data["targets"]:
        if t.get("platform") not in PLATFORM_NAMES:
            continue  # Pyodide can't build from source
        if t["python"] not in pythons:
            pythons.append(t["python"])
        if t["platform"] not in platforms:
            platforms.append(t["platform"])
    head = "".join(f'<th scope="col">Python {e(py)}</th>' for py in pythons)
    rows = []
    for plat in platforms:
        cells = "".join(
            f"<td>{built[f'{py} {plat}']:,}</td>" if f"{py} {plat}" in built else "<td>–</td>" for py in pythons
        )
        rows.append(f'<tr><th scope="row">{e(PLATFORM_NAMES[plat])}</th>{cells}</tr>')
    return (
        build_campaigns.table_open("Packages that build from source at install, per platform and Python", "caption-summary")
        + f'<thead><tr><th scope="col">Platform</th>{head}</tr></thead>'
        + "<tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )


def _list(packages: list[dict], page_names: set[str], data: dict) -> str:
    e = html.escape
    usable = [t for t in data["targets"] if t.get("platform") in PLATFORM_NAMES]
    labels = [t["label"] for t in data["targets"]]
    body = []
    for p in packages[:LIMITS]:
        slug = build_pages.canonical(p["name"])
        name = (
            f'<a href="{ROOT}p/{e(slug)}/">{e(p["name"])}</a>'
            if slug in page_names and build_pages.SAFE_NAME.fullmatch(slug)
            else e(p["name"])
        )
        where = sum(p["results"][labels.index(t["label"])] == "source" for t in usable)
        downloads = p.get("downloads")
        body.append(
            f"<tr><td>{p['rank']:,}</td><td>{name}</td><td>{e(str(p.get('version') or ''))}</td>"
            f"<td>{f'{downloads:,}' if isinstance(downloads, int) else '–'}</td>"
            f"<td>{where} of {len(usable)}</td></tr>"
        )
    return (
        build_campaigns.table_open(f"The most downloaded packages that build from source on {MAIN_SHOWN}", "caption-list")
        + '<thead><tr><th scope="col">Rank</th><th scope="col">Package</th><th scope="col">Version</th>'
        '<th scope="col">Downloads (30 days)</th><th scope="col">Builds on</th></tr></thead>'
        "<tbody>" + "".join(body) + "</tbody></table></div>"
    )


def _floors(data: dict) -> str:
    t = next(t for t in data["targets"] if t["label"] == MAIN)
    return f"glibc {t.get('glibc')}, musl {t.get('musl')}, macOS {t.get('macos')}"


def page(data: dict, page_names: set[str], lockdown: bool = False, hub: bool = False) -> str:
    """lockdown: whether the Lockdown page (build_lockdown_page.py) is in the site, so the page links it. hub: the same
    for the "Failed building wheel?" hub (build_failed_building_wheel.py)."""
    e = html.escape
    built = counts(data)
    total = len(data["packages"])
    main = building(data, MAIN)

    places = [
        f"{built[label]:,} {words}"
        for label, words in (
            (MAIN, "do that on Python 3.14 on Linux x86_64"),
            ("3.14 musl-x86_64", "on Python 3.14 on Alpine x86_64"),
            ("3.14 win-arm64", "on Python 3.14 on Windows ARM64"),
            ("3.15t linux-x86_64", "on free-threaded Python 3.15 on Linux x86_64"),
        )
        if label in built
    ]
    said = places[0] if len(places) == 1 else ", ".join(places[:-1]) + " and " + places[-1]
    lede = (
        "When a package has no wheel for your Python and platform, pip and uv build it from its source "
        "distribution, running the package's own build code on your machine as it installs. Of PyPI's "
        f"{total:,} most downloaded packages, {said}."
    )
    meta = (
        f'<p class="meta">From the nightly scan of {e(str(data.get("generated", ""))[:10])}, with wheelgap '
        f"{e(str(data.get('wheelgap', '')))}.</p>"
    )
    content = (
        '<aside class="check-box" aria-label="Stop it in your project">'
        "<p><strong>Stop it in your project.</strong> uv and pip can refuse to build anything at install "
        "(<code>no-build</code>, <code>--only-binary :all:</code>), but switching that on breaks any package that "
        "has to build on a platform you ship to. <code>wheelgap lockdown</code> works out which those are and "
        "prints the settings that refuse every other build:</p>"
        "<p><code>uvx wheelgap@latest lockdown uv.lock -p 3.14 -t linux-x86_64,linux-aarch64</code></p>"
        '<p><a href="/wheelgap/cli/#lockdown">How it works <span aria-hidden="true">→</span></a>'
        + (
            f' · <a href="{ROOT}lockdown/">What it takes on popular projects <span aria-hidden="true">→</span></a>'
            if lockdown
            else ""
        )
        + "</p></aside>"
        '<section aria-labelledby="by-platform"><h2 id="by-platform">By platform and Python</h2>'
        f"<p>How many of the top {total:,} packages build from source at install on each target.</p>"
        + _summary(data, built)
        + "</section>"
        + f'<section aria-labelledby="packages"><h2 id="packages">On {e(MAIN_SHOWN)}</h2>'
        + f"<p>The {min(len(main), LIMITS):,} most downloaded of the {len(main):,} packages that build from source "
        "there, and on how many of the targets above each does.</p>"
        + build_platform_pages.rows_fold(_list(main, page_names, data), min(len(main), LIMITS))
        + (
            f'<p>Every top package that builds from source, on each platform, with the release that has a wheel where there is one: '
            f'<a href="{ROOT}failed-building-wheel/">Failed building wheel?</a></p>'
            if hub
            else ""
        )
        + "</section>"
        + '<section aria-labelledby="method"><h2 id="method">What this counts</h2>'
        "<p>Each package's latest release on PyPI, checked the way pip and uv pick files, for each Python and "
        f"platform ({e(_floors(data))}). A package builds from source on a target when no wheel it publishes fits "
        "there and it has a source distribution, so the installer builds one, running the package's build backend "
        "and any <code>setup.py</code>. Pyodide is left out, since it can't build from source. A package that "
        "doesn't install at all there (no wheel and no source) isn't counted.</p>"
        "<p>A wheel-only install stops that code from running during install. It doesn't make a package safe: "
        "the code you install still runs when you import it, and a wheel can ship a <code>.pth</code> file that "
        "runs when Python starts.</p>"
        f'<p>Source data: <a href="{ROOT}data/coverage.json">data/coverage.json</a>.</p>'
        "</section>"
        f'<p><a href="{ROOT}platforms/">Wheel coverage by platform</a> · <a href="{ROOT}">Search packages</a></p>'
    )
    return build_platform_pages._page(TITLE, lede, meta, content, URL, ROOT, crumb=NAME)


def build(coverage_path: Path, site: Path) -> Path:
    try:
        data = json.loads(coverage_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        sys.exit(f"build_install_builds: {coverage_path}: {err}")
    if problems := check(data):
        sys.exit(f"build_install_builds: {coverage_path}: " + "; ".join(problems[:5]))
    page_names = {build_pages.canonical(p["name"]) for p in data["packages"]}
    out = site / "platforms" / "install-builds"
    out.mkdir(parents=True, exist_ok=True)
    path = out / "index.html"
    # The Lockdown page is built first (scan.yml); linked only once it's there, so a failed build leaves no dead link.
    lockdown = (site / "lockdown" / "index.html").is_file()
    hub = (site / "failed-building-wheel" / "index.html").is_file()
    path.write_text(page(data, page_names, lockdown, hub), encoding="utf-8")
    build_campaigns.add_to_sitemap(site, [URL])
    return path


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: build_install_builds.py COVERAGE SITE")
    written = build(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"install-time builds: wrote {written}")
