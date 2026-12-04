"""Publish the "Failed building wheel?" hub from the nightly scan (data/coverage.json): for each platform, the top
packages pip builds from source there on a regular Python (the ones whose package page is titled "Failed building
wheel for NAME?"), and those with no wheel and no source (titled "No matching distribution found for NAME?"), each
linking its package page, with the release that has a wheel where the scan found one. The lists lead with the newest
Python the scan checks whole installs on (headline_python()); gaps only on a newer Python, or only on an older one,
are folded apart.

    python3 scripts/build_failed_building_wheel.py data/coverage.json _site

Writes <site>/failed-building-wheel/index.html and adds it to <site>/sitemap.xml, so run it after build_pages.py, which
writes the sitemap and the package pages that link back here, and before build_install_builds.py, which links it once
it's built. Reads the committed coverage file only, never the network. Plain HTML, no JavaScript, under the site's usual
CSP; every value from the file is escaped. A file of another shape stops with an error.
"""

from __future__ import annotations

import html
import json
import sys
from pathlib import Path

if __package__:  # imported as scripts.build_failed_building_wheel (the tests)
    from . import build_campaigns, build_pages, install_results
else:
    import build_campaigns
    import build_pages
    import install_results

BASE = build_pages.BASE_URL
PATH = "failed-building-wheel/"
URL = f"{BASE}{PATH}"
ROOT = "../"
TITLE = "Failed building wheel? Which PyPI packages build from source on your platform"
# The native platforms, in the package pages' order. Pyodide is left out: nobody's pip builds there.
PLATFORM_NAMES = {k: v for k, v in build_pages.PLATFORM_NAMES.items() if k != "pyodide"}
COMMAND = "pip install -r requirements.txt 2>&1 | uvx wheelgap --from-log - -p 3.14 -t linux-x86_64"


def regular(target: dict) -> bool:
    """A target the package pages' titles count: a native platform on a regular (not free-threaded) Python."""
    return target["platform"] in PLATFORM_NAMES and not target["python"].endswith("t")


def missing_id(platform: str) -> str:
    """The anchor of a platform's "No matching distribution found" list (its "Failed building wheel" section's is
    the platform itself)."""
    return f"missing-{platform}"


def check(data: object) -> list[str]:
    """What's wrong with a coverage file for this page, or []."""
    if not isinstance(data, dict):
        return ["not a JSON object"]
    problems = []
    if data.get("schema") != build_pages.SCAN_SCHEMA:
        problems.append(f"schema {data.get('schema')!r}, expected {build_pages.SCAN_SCHEMA}")
    targets = data.get("targets")
    packages = data.get("packages")
    if not isinstance(targets, list) or not all(
        isinstance(t, dict) and all(isinstance(t.get(k), str) for k in ("label", "python", "platform")) for t in targets
    ):
        problems.append("targets isn't a list of targets with labels, Pythons and platforms")
        targets = None
    elif not any(regular(t) for t in targets):
        problems.append("no regular Python on a native platform")
    if not isinstance(packages, list):
        problems.append("packages isn't a list")
    elif targets is not None:
        for p in packages:
            if not isinstance(p, dict) or not isinstance(p.get("name"), str) or type(p.get("rank")) is not int:
                problems.append("a package has no name or rank")
                break
            results = p.get("results")
            if not isinstance(results, list) or len(results) != len(targets):
                problems.append(f"{p['name']}: results don't match the targets")
                break
    return problems


def newest_python(targets: list[dict]) -> str:
    return max({t["python"] for t in targets if regular(t)}, key=build_pages.python_key)


def headline_python(data: dict) -> str:
    """The Python the per-platform lists lead with: the newest regular Python with a checked whole-install result
    (install_results.install_python() across the scan), which the package pages' install summaries and example
    commands prefer; the newest regular Python in the scan if none was checked. A newer Python's gaps are mostly wheels
    its packages haven't uploaded yet, so they're listed apart."""
    targets = data["targets"]
    checked = {
        t["python"]
        for p in data["packages"]
        if not p.get("error")
        for t, result in install_results.native_install(p, targets)
        if result.get("status") in install_results.CHECKED and regular(t)
    }
    return max(checked, key=build_pages.python_key) if checked else newest_python(targets)


def _hint(package: dict, labels: dict[str, str], headline: str) -> str:
    """The way out the package page's cell shows (scan_way_out.py's hint): the headline Python's when it has one,
    else the newest of the package's other Pythons there that has one, naming that Python."""
    way_out, _ = build_pages.clean_way_out(package.get("way_out", {}))
    order = sorted(labels, key=lambda py: (py == headline, build_pages.python_key(py)), reverse=True)
    for py in order:
        if hint := way_out.get(labels[py]):
            text = (
                f"{hint['release']} is the last release with a wheel here"
                if hint["kind"] == "older"
                else f"Upgrade to {hint['release']} for a wheel here"
            )
            return text if py == headline else f"{text} (Python {py})"
    return ""


def _where(pythons: list[str], headline: str) -> str:
    """Which list an entry goes in: `headline` when that Python has the gap, `newer` when only Pythons newer than it
    do (mostly wheels not uploaded yet), `older` otherwise."""
    if headline in pythons:
        return "headline"
    if all(build_pages.python_key(py) > build_pages.python_key(headline) for py in pythons):
        return "newer"
    return "older"


def groups(data: dict) -> dict[str, dict[str, list[dict]]]:
    """Per platform, the packages that build from source (`source`) and those with no wheel and no source
    (`missing`) on a regular Python there, by rank: exactly the package pages whose answer section links that
    platform. Each entry: the package, the regular Pythons with that status there (oldest first), which list it
    goes in (_where(), against headline_python()) and the way-out hint."""
    targets = data["targets"]
    headline = headline_python(data)
    platforms = [pl for pl in PLATFORM_NAMES if any(t["platform"] == pl and regular(t) for t in targets)]
    out: dict[str, dict[str, list[dict]]] = {pl: {"source": [], "missing": []} for pl in platforms}
    for p in sorted(data["packages"], key=lambda p: p["rank"]):
        if p.get("error"):
            continue  # its page has no answer section either
        for pl in platforms:
            labels: dict[str, dict[str, str]] = {"source": {}, "missing": {}}
            for t, status in zip(targets, p["results"]):
                if t["platform"] == pl and regular(t) and status in labels:
                    labels[status][t["python"]] = t["label"]
            for status, found in labels.items():
                if not found:
                    continue
                pythons = sorted(found, key=build_pages.python_key)
                out[pl][status].append({
                    "package": p,
                    "pythons": pythons,
                    "where": _where(pythons, headline),
                    "hint": _hint(p, found, headline),
                })  # fmt: skip
    return out


def _entry(item: dict, page_names: set[str], headline: str) -> str:
    """One package on one line: its name (linking its page when it has one), version, rank, the Pythons and the hint."""
    e = html.escape
    p = item["package"]
    slug = build_pages.canonical(p["name"])
    name = (
        f'<a href="{ROOT}p/{e(slug)}/">{e(p["name"])}</a>'
        if slug in page_names and build_pages.SAFE_NAME.fullmatch(slug)
        else e(p["name"])
    )
    version = f" {e(str(p['version']))}" if p.get("version") else ""
    others = [py for py in item["pythons"] if py != headline]
    if item["where"] != "headline":
        pythons = f"Python {', '.join(item['pythons'])} only"
    elif others:
        pythons = f"also Python {', '.join(others)}"
    else:
        pythons = f"Python {headline} only"
    parts = [f"#{p['rank']:,}", e(pythons)] + ([e(item["hint"])] if item["hint"] else [])
    return f"<li>{name}{version} · {' · '.join(parts)}</li>"


def _list(items: list[dict], page_names: set[str], headline: str) -> str:
    return "<ul>" + "".join(_entry(item, page_names, headline) for item in items) + "</ul>"


def _fold(summary: str, body: str, fold_id: str = "") -> str:
    attr = f' id="{html.escape(fold_id, quote=True)}"' if fold_id else ""
    return f'<details class="fold"{attr}><summary><h3>{html.escape(summary)}</h3></summary>{body}</details>'


def _split(items: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """The headline, newer-only and older-only entries."""
    return tuple([item for item in items if item["where"] == where] for where in ("headline", "newer", "older"))


def _newer(pythons: list[str], headline: str) -> str:
    """The Pythons newer than the headline one, for "only on Python 3.15"."""
    return ", ".join(py for py in pythons if build_pages.python_key(py) > build_pages.python_key(headline))


def _summary_table(grouped: dict, headline: str, newer: str) -> str:
    e = html.escape
    rows = []
    for pl, g in grouped.items():
        current, later, _ = _split(g["source"])
        missing = len(g["missing"])
        missing_cell = f'<a href="#{e(missing_id(pl))}">{missing:,}</a>' if missing else "0"
        newer_cell = f"<td>{len(later):,}</td>" if newer else ""
        rows.append(
            f'<tr><th scope="row"><a href="#{e(pl)}">{e(PLATFORM_NAMES[pl])}</a></th>'
            f"<td>{len(current):,}</td>{newer_cell}<td>{len(g['source']):,}</td><td>{missing_cell}</td></tr>"
        )
    newer_head = f'<th scope="col">Only on Python {e(newer)}</th>' if newer else ""
    return (
        build_campaigns.table_open("Top packages that fail to install from a wheel, per platform", "caption-summary")
        + '<thead><tr><th scope="col">Platform</th>'
        f'<th scope="col">Build from source on Python {e(headline)}</th>{newer_head}'
        '<th scope="col">On any regular Python</th>'
        '<th scope="col">No matching distribution</th></tr></thead>'
        "<tbody>" + "".join(rows) + "</tbody></table></div>"
    )


def _platform_section(pl: str, items: list[dict], page_names: set[str], headline: str, pythons: list[str]) -> str:
    e = html.escape
    name = PLATFORM_NAMES[pl]
    current, later, older = _split(items)
    newer = _newer(pythons, headline)
    everywhere = sum(len(item["pythons"]) == len(pythons) for item in current)
    every = f"; {everywhere:,} of them on every regular Python the scan checks ({e(', '.join(pythons))})"
    text = (
        f"<p>{len(current):,} of the top packages have no wheel for Python {e(headline)} on {e(name)}, so pip builds "
        f"them from source"
        + (every if len(pythons) > 1 else "")
        + "."
        + (
            f" {len(later):,} more build from source here only on Python {e(newer)}, mostly because their wheels "
            "for it aren't uploaded yet."
            if later
            else ""
        )
        + (f" {len(older):,} more not on Python {e(headline)} but on an older one." if older else "")
        + "</p>"
    )
    lists = ""
    if current:
        lists += _fold(
            f"The {len(current):,} on Python {headline}, most downloaded first", _list(current, page_names, headline)
        )
    if later:
        lists += _fold(
            f"Only on Python {newer} (wheels not uploaded yet): {len(later):,}", _list(later, page_names, headline)
        )
    if older:
        lists += _fold(
            f"Not on Python {headline} but on an older one: {len(older):,}", _list(older, page_names, headline)
        )
    return f'<section aria-labelledby="{e(pl)}"><h2 id="{e(pl)}">{e(name)}</h2>{text}{lists}</section>'


def _missing_fold(pl: str, items: list[dict], page_names: set[str], headline: str, newer: str) -> str:
    """A platform's "No matching distribution found" fold: the headline Python's first, then the rest."""
    current, later, older = _split(items)
    body = _list(current, page_names, headline) if current else ""
    for rest, words in ((later, f"Only on Python {newer}"), (older, f"Not on Python {headline} but on an older one")):
        if rest:
            body += f"<p>{html.escape(words)}:</p>{_list(rest, page_names, headline)}"
    summary = f"{PLATFORM_NAMES[pl]}: {len(current):,} on Python {headline}" + (
        f", {len(items) - len(current):,} more on other Pythons" if len(items) > len(current) else ""
    )
    return _fold(summary, body, missing_id(pl))


def description(grouped: dict, total: int, headline: str) -> str:
    items = [item for g in grouped.values() for item in g["source"]]
    building = {item["package"]["name"] for item in items}
    on_headline = {item["package"]["name"] for item in items if item["where"] == "headline"}
    return (
        f"pip's \"Failed building wheel\" means no wheel fits your platform and Python. The {len(on_headline):,} of "
        f"PyPI's top {total:,} packages that build from source on Python {headline} ({len(building):,} on any Python), "
        "per platform, and the fix."
    )


def page(data: dict, page_names: set[str]) -> str:
    """page_names: the canonical names that have a package page (build_pages.py writes one per safe, unique name)."""
    e = html.escape
    grouped = groups(data)
    headline = headline_python(data)
    pythons = sorted({t["python"] for t in data["targets"] if regular(t)}, key=build_pages.python_key)
    newer = _newer(pythons, headline)
    total = len(data["packages"])
    summary = description(grouped, total, headline)
    lede = (
        "pip and uv install a prebuilt wheel when one fits your platform and Python. When none does, they download "
        "the package's source and build it on your machine, which needs a compiler and the libraries the package "
        "links against; without them the install stops with &quot;Failed building wheel for NAME&quot;. Where a "
        "package has no wheel and no source either, pip stops with &quot;No matching distribution found&quot;."
    )
    meta = (
        f'<p class="meta">From the nightly scan of {e(str(data.get("generated", ""))[:10])} of PyPI\'s {total:,} most '
        f"downloaded packages, with wheelgap {e(str(data.get('wheelgap', '')))}.</p>"
    )
    ways = (
        '<section aria-labelledby="ways-out"><h2 id="ways-out">The ways out</h2>'
        "<p>Easiest first:</p><ul>"
        "<li>Use a Python and platform that has a wheel: each package's page shows which do.</li>"
        "<li>Install a release that has one: the lists below name it where the scan found one.</li>"
        "<li>Give the build what it needs: a compiler and the package's system libraries.</li>"
        "</ul>"
        '<aside class="check-box" aria-label="Find the failing dependency">'
        "<p><strong>Which dependency failed?</strong> In a whole install the failing package is often one you never "
        "asked for. Pipe pip's output to wheelgap and it names the dependency and the release with a wheel:</p>"
        f"<p><code>{e(COMMAND)}</code></p>"
        "<p>Set <code>-p</code> and <code>-t</code> to the Python and platform the install ran on, such as "
        "<code>-t linux-aarch64</code>, <code>musl-x86_64</code> for Alpine, <code>macos-arm64</code> or "
        "<code>win-arm64</code>. "
        '<a href="/wheelgap/cli/">How it works <span aria-hidden="true">→</span></a></p>'
        "</aside></section>"
    )
    sections = "".join(
        _platform_section(pl, g["source"], page_names, headline, pythons) for pl, g in grouped.items()
    )
    missing = "".join(
        _missing_fold(pl, g["missing"], page_names, headline, newer) for pl, g in grouped.items() if g["missing"]
    )
    newer_note = (
        f" Packages that build from source only on Python {e(newer)} are listed apart: that's mostly wheels not "
        "uploaded for it yet."
        if newer
        else ""
    )
    content = (
        ways
        + '<section aria-labelledby="by-platform"><h2 id="by-platform">By platform</h2>'
        f"<p>How many of the top packages have no wheel that fits, per platform. The lists lead with Python "
        f"{e(headline)}, the newest Python the scan checks whole installs on.{newer_note} <strong>Regular</strong> "
        f"Pythons are {e(', '.join(pythons))}: free-threaded builds and Pyodide aren't counted.</p>"
        + _summary_table(grouped, headline, newer)
        + "</section>"
        + sections
        + '<section aria-labelledby="no-distribution"><h2 id="no-distribution">No matching distribution found</h2>'
        "<p>These have no wheel that fits and no source to build, so pip has nothing to install. An unpinned install "
        "falls back to an older release that has a file for the platform, if there is one (named where the scan "
        "found it); otherwise pip stops with &quot;No matching distribution found&quot;.</p>"
        + (missing or "<p>None on any platform in this scan.</p>")
        + "</section>"
        + '<section aria-labelledby="method"><h2 id="method">What this counts</h2>'
        "<p>Each package's latest release on PyPI, checked the way pip and uv pick files, for each Python and "
        "platform. A package builds from source on a target when no wheel it publishes fits there and it has a "
        "source distribution. Dependencies aren't counted here: each package's page shows its whole install.</p>"
        f'<p>Source data: <a href="{ROOT}data/coverage.json">data/coverage.json</a>.</p>'
        "</section>"
        f'<p><a href="{ROOT}platforms/">Wheel coverage by platform</a> · <a href="{ROOT}check/">Check a repo</a>'
        f' · <a href="{ROOT}">Search packages</a></p>'
    )
    ld = build_pages.json_ld_block({
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": TITLE,
        "description": summary,
        "url": URL,
        "isPartOf": {"@type": "WebSite", "name": "wheelgap tracker", "url": BASE},
    })  # fmt: skip
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="{e(build_pages.CSP, quote=True)}">
  <title>{e(TITLE)}</title>
  <meta name="description" content="{e(summary, quote=True)}">
{build_campaigns.og_tags(TITLE, summary, URL)}
  <link rel="canonical" href="{e(URL, quote=True)}">
{build_campaigns.stylesheets(ROOT)}
  <link rel="icon" href="{ROOT}favicon.svg" type="image/svg+xml">
</head>
<body>
{build_campaigns.site_header(ROOT)}
  <header class="wrap" id="page_content">
    <h1>{e(TITLE)}</h1>
    <p class="lede">{lede}</p>
    {meta}
  </header>
  <main class="wrap">{content}</main>
{build_campaigns.FOOTER}
{ld}</body></html>
"""


def build(coverage_path: Path, site: Path) -> Path:
    try:
        data = json.loads(coverage_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        sys.exit(f"build_failed_building_wheel: {coverage_path}: {err}")
    if problems := check(data):
        sys.exit(f"build_failed_building_wheel: {coverage_path}: " + "; ".join(problems[:5]))
    page_names = {build_pages.canonical(p["name"]) for p in data["packages"]}
    out = site / PATH
    out.mkdir(parents=True, exist_ok=True)
    path = out / "index.html"
    path.write_text(page(data, page_names), encoding="utf-8")
    build_campaigns.add_to_sitemap(site, [URL])
    return path


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: build_failed_building_wheel.py COVERAGE SITE")
    written = build(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"failed building wheel: wrote {written}")
