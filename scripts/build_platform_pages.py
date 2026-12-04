"""Publish crawlable, JavaScript-free pages of the most-wanted missing wheels by platform.

    python3 scripts/build_platform_pages.py data/coverage.json _site/data/most-wanted.json _site campaigns.toml \
        --history data/history.json --blockers _site/data/blockers.json

Runs after the package and campaign pages so all platform URLs can be added to the same sitemap.
With --history, each platform page also says how its share has moved over time (#169).
With --blockers (build_blockers.py's output), each also lists the packages blocking the most installs (#183).
Each native platform's page links its section of the "Failed building wheel?" hub once build_failed_building_wheel.py
has built it.
"""

from __future__ import annotations

import html
import json
import sys
from pathlib import Path

if __package__:
    from . import build_campaigns, build_lab, build_pages, update_history
else:
    import build_campaigns
    import build_lab
    import build_pages
    import update_history

BASE = build_pages.BASE_URL
CSP = build_pages.CSP
SCAN_SCHEMA = 1
OK = ("wheel", "bundled")  # counted as covered, as on the home page


def _page(
    title: str,
    lede: str,
    meta: str,
    content: str,
    canonical: str,
    root: str,
    feeds: list[tuple[str, str]] | None = None,
    card: dict | None = None,
    crumb: str | None = None,
) -> str:
    """feeds: (title, href) of each Atom feed the page advertises to feed readers. card: the page's own link preview
    (share_card()), when its image is in the site; otherwise the site's og.png. crumb: the page's short name, for
    a page inside platforms/, whose breadcrumb then names the index as its parent (the index itself passes none)."""
    e = html.escape
    feed = "".join(
        f'\n  <link rel="alternate" type="application/atom+xml" title="{e(feed_title)}" href="{e(feed_href)}">'
        for feed_title, feed_href in feeds or []
    )
    crumbs = build_campaigns.breadcrumb("../", "Platforms", crumb) + "\n" if crumb else ""
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="{e(CSP, quote=True)}">
  <title>{e(title)}</title>
  <meta name="description" content="{e(lede, quote=True)}">
{build_campaigns.og_tags(title, lede, canonical, card)}
  <link rel="canonical" href="{e(canonical, quote=True)}">{feed}
{build_campaigns.stylesheets(root)}
  <link rel="icon" href="{root}favicon.svg" type="image/svg+xml">
</head>
<body>
{build_campaigns.site_header(root, current="platforms", inside=root != "../")}
  <header class="wrap" id="page_content">
{crumbs}    <h1>{e(title)}</h1>
    <p class="lede">{e(lede)}</p>
    {meta}
  </header>
  <main class="wrap">{content}</main>
{build_campaigns.FOOTER}
</body></html>
"""


# A long table on a platform page shows its first SHOWN_ROWS rows, and the rest on "Show all" (style.css's .rows-fold
# rules, which use the same number). No script: the link targets the table, and a link to one of its rows (#numpy)
# shows them all too, so every row's anchor still works.
SHOWN_ROWS = 30


def rows_fold(table: str, total: int, what: str = "packages") -> str:
    """`table` (a table_open() table of `total` rows) showing its first SHOWN_ROWS rows until the visitor asks for
    all of them. A table that short is returned as it is."""
    if total <= SHOWN_ROWS:
        return table
    return (
        f'<div class="rows-fold" id="all-{what}">{table}'
        f'<p class="rows-more">The first {SHOWN_ROWS} of {total:,}. <a href="#all-{what}">Show all {total:,} {what}</a></p>'
        f'<p class="rows-less"><a href="#{what}">Show the first {SHOWN_ROWS} only</a></p></div>'
    )


def share_card(
    url: str, eyebrow: str, headline: str, lines: list[str], colour: str, emphasis: str = "",
    chart: dict | None = None,
) -> dict:
    """What a page's link preview card (og:image) says, as data: share_cards.py draws it and checks a drawn card
    against it, and the page's og:image:alt says the same. url: the page's address; the card is its og.png. colour:
    the --c-<colour> of the site's stylesheet the card is drawn in. emphasis: the start of the headline drawn in that
    colour. chart: the history card's lines (build_platform_history.card())."""
    alt = f"{eyebrow}: {headline}." + "".join(f" {line.replace(' · ', '; ')}." for line in lines)
    if chart:
        ends = ", ".join(f"{line['name']} {line['end']}" for line in chart["lines"])
        alt = f"Line chart: {headline}. {chart['note']}, {chart['from']} to {chart['to']}: {ends}."
    return {
        "page": url.removeprefix(BASE).strip("/"), "image": f"{url}og.png", "address": url.removeprefix("https://"),
        "eyebrow": eyebrow, "headline": headline, "emphasis": emphasis, "lines": lines, "colour": colour,
        "chart": chart, "alt": alt,
    }  # fmt: skip


def check_box(root: str, query: str, what: str, command: str) -> str:
    """The box at the top of a platform page that sends a reader to the repo checker (site/check/) with the page's
    platform or Python already picked (`query`, read by check-logic.mjs's presetFromQuery()), and gives the command
    that checks the same from a terminal."""
    e = html.escape
    return (
        '<aside class="check-box" aria-label="Check your project">'
        f'<p><strong>Is your project affected?</strong> <a href="{e(root)}check/?{e(query, quote=True)}">Paste a GitHub '
        f"repo and see which of your dependencies lack a wheel for {e(what)}, in your browser "
        '<span aria-hidden="true">→</span></a></p>'
        f"<p>Or from a terminal: <code>{e(command)}</code></p></aside>"
    )


def _table(rows: list, caption: str) -> str:
    e = html.escape
    body = []
    for item in rows:
        if not isinstance(item, dict) or item.get("status") not in ("source", "missing"):
            continue
        name = item.get("name")
        if not isinstance(name, str):
            continue
        slug = build_pages.canonical(name)
        if not build_pages.SAFE_NAME.fullmatch(slug):
            continue
        status = item["status"]
        body.append(
            f"<tr><td>{e(str(item.get('rank', '')))}</td>"
            f'<td><a href="../../p/{e(slug)}/">{e(name)}</a></td>'
            f"<td>{e(str(item.get('version', '')))}</td>"
            f'<td><span class="status s-{e(status)}">{e(build_pages.STATUS_TEXT[status])}</span></td></tr>'
        )
    if not body:
        return '<p class="note">None of the top packages is missing a wheel here.</p>'
    return (
        f"{build_campaigns.table_open(caption, 'caption-wanted')}"
        '<thead><tr><th scope="col">Rank</th><th scope="col">Package</th><th scope="col">Version</th>'
        '<th scope="col">Status</th></tr></thead>'
        "<tbody>" + "".join(body) + "</tbody></table></div>"
    )


# Rows of the "Over time" table: how many nights before the latest one, and what the row is called.
OVER_TIME_ROWS = ((0, "Latest"), (1, "Night before"), (7, "7 nights before"), (30, "30 nights before"))
NOT_LIKE_FOR_LIKE = "different wheelgap version, not like for like"


def over_time(rows: list[dict]) -> list[tuple[str, dict, bool]]:
    """(name, trend row, whether a wheelgap upgrade falls between it and the latest night) for the
    latest night, the night before, 7 and 30 nights before, and the first night recorded, skipping
    any that don't exist or repeat. rows is build_campaigns.trend() for the label, oldest first."""
    if not rows:
        return []
    last = len(rows) - 1
    picked: list[tuple[str, int]] = []
    for back, name in OVER_TIME_ROWS + ((last, "First recorded"),):
        i = last - back
        if i >= 0 and all(i != j for _, j in picked):
            picked.append((name, i))
    return [(name, rows[i], any(r["upgrade"] for r in rows[i + 1 :])) for name, i in picked]


def change_note(rows: list[dict]) -> str:
    """The change in share over the last 30 nights (or since the first night, with fewer), for the
    lede: "" when there's only one night or a wheelgap upgrade falls in the span."""
    if len(rows) < 2:
        return ""
    start = max(0, len(rows) - 1 - 30)
    if any(r["upgrade"] for r in rows[start + 1 :]):
        return ""
    span = "in 30 nights" if start > 0 or len(rows) == 31 else f"since {rows[start]['date']}"
    # From the one-decimal shares the table shows, so the lede and the table never differ by a rounding.
    points = round(float(f"{rows[-1]['percent']:.1f}") - float(f"{rows[start]['percent']:.1f}"), 1)
    if points == 0:
        return f", unchanged {span}"
    return f", {'up' if points > 0 else 'down'} {abs(points):.1f} points {span}"


def _over_time_table(picked: list[tuple[str, dict, bool]], pyodide: bool) -> str:
    e = html.escape
    counted = "Wheels and Pyodide builds" if pyodide else "Wheels"
    body = []
    for name, row, upgraded in picked:
        note = f' <span class="note">({NOT_LIKE_FOR_LIKE})</span>' if upgraded else ""
        body.append(
            f"<tr><td>{e(name)}</td><td>{e(str(row['date']))}</td>"
            f"<td>{row['wheels']:,} / {row['packages']:,}</td><td>{row['percent']:.1f}%{note}</td></tr>"
        )
    return (
        f"{build_campaigns.table_open('Coverage over time', 'caption-over-time')}"
        f'<thead><tr><th scope="col">Night</th><th scope="col">Date</th><th scope="col">{counted}</th>'
        '<th scope="col">Share</th></tr></thead>'
        "<tbody>" + "".join(body) + "</tbody></table></div>"
    )


BLOCKERS_SHOWN = 10


def read_blockers(path: Path, generated: object) -> dict[str, dict] | None:
    """blockers.json's targets as {label: {"checked": int, "blockers": [{name, count, examples}, ...]}}, or
    None (with a warning) when the file is missing, isn't JSON, has another shape, or is from another scan.

    It's an extra on the page, so nothing here stops the build. A target whose entry has another shape is
    left out with a warning; a blocker that isn't an object, or lacks a string `name`, an int `count` or a
    list `examples`, is skipped."""

    def warn(why: str) -> None:
        print(f"::warning::build_platform_pages: {why}, so the platform pages have no blockers section")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        warn(f"can't read {path.name}")
        return None
    targets = data.get("targets") if isinstance(data, dict) else None
    if not isinstance(targets, dict):
        warn(f"{path.name} isn't {{\"targets\": {{...}}}}")
        return None
    if data.get("generated") != generated:
        warn(f"{path.name} is not from the same scan as coverage.json")
        return None

    def is_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    kept: dict[str, dict] = {}
    for label, entry in targets.items():
        if not isinstance(entry, dict) or not is_int(entry.get("checked")) or not isinstance(entry.get("blockers"), list):
            continue
        blockers = [
            {"name": b["name"], "count": b["count"], "examples": [x for x in b["examples"] if isinstance(x, str)]}
            for b in entry["blockers"]
            if isinstance(b, dict)
            and isinstance(b.get("name"), str)
            and is_int(b.get("count"))
            and isinstance(b.get("examples"), list)
        ]
        if entry["blockers"] and not blockers:
            # Nothing usable in a list that isn't empty: leaving it in would print "none is held back".
            continue
        kept[label] = {"checked": entry["checked"], "blockers": blockers}
    if len(kept) < len(targets):
        skipped = len(targets) - len(kept)
        print(
            f"::warning::build_platform_pages: {path.name} has {skipped} target "
            f"{'entry' if skipped == 1 else 'entries'} of another shape, left out of the platform pages"
        )
    return kept


def _blockers_section(python: str, label: str, entry: dict, page_names: set[str], page_python: str | None = None) -> str:
    """The "Blocking the most installs" section for one target's blockers.json entry ("" with no trees checked).
    A name links to its package page only when the scan has that package, so the link can't be dead.
    page_python: the Python the rest of the page is about; when the checked trees are for another (whole trees are
    checked for fewer Pythons than the scan has), the section says so, so the page never mixes versions unexplained."""
    e = html.escape
    checked = entry["checked"]
    if checked <= 0:
        return ""
    source = 'From <a href="../../data/blockers.json">data/blockers.json</a>.'
    if page_python and page_python != python:
        source = (f"Whole dependency trees are checked for Python {e(python)} here, not {e(page_python)}, so this "
                  f"section is for Python {e(python)}. {source}")  # fmt: skip

    def linked(name: str) -> str:
        slug = build_pages.canonical(name)
        if build_pages.SAFE_NAME.fullmatch(slug) and slug in page_names:
            return f'<a href="../../p/{e(slug)}/">{e(name)}</a>'
        return e(name)

    heading = f"<section><h2>Blocking the most installs on Python {e(python)}</h2>"
    if not entry["blockers"]:
        return (
            f"{heading}<p class=\"note\">On Python {e(python)}, none of the {checked:,} top-500 packages checked "
            f"here is held back by another package's missing wheel. {source}</p></section>"
        )
    body = "".join(
        f"<tr><td>{linked(b['name'])}</td><td>{b['count']:,}</td>"
        f"<td>{', '.join(linked(x) for x in b['examples'])}</td></tr>"
        for b in entry["blockers"][:BLOCKERS_SHOWN]
    )
    return (
        f"{heading}"
        f"{build_campaigns.table_open(f'Packages blocking the most installs on Python {python}', 'caption-blockers')}"
        '<thead><tr><th scope="col">Package</th><th scope="col">Other top-500 installs blocked</th>'
        '<th scope="col">For example</th></tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
        f'<p class="note">Each count is how many other top-500 packages can\'t install from wheels alone on '
        f"{e(label)} because this package, somewhere in their dependency tree, has no wheel there. "
        f"{checked:,} trees were checked. {source}</p></section>"
    )


def _index_table(rows: list) -> str:
    """The platform index: each platform's share of the top packages with a wheel, lowest first."""
    e = html.escape
    body = []
    for friendly, platform, python, ok, percent, gaps in rows:
        # Pyodide's share counts its own builds (`bundled`), as its page does.
        share = f"{percent}% (wheel or Pyodide build)" if platform == "pyodide" else f"{percent}%"
        body.append(
            f'<tr><td><a href="{e(platform)}/">{e(friendly)}</a></td><td>{e(python)}</td>'
            f"<td>{e(share)}</td><td>{gaps:,}</td></tr>"
        )
    return (
        f"{build_campaigns.table_open('Wheel coverage by platform', 'caption-platforms')}"
        '<thead><tr><th scope="col">Platform</th><th scope="col">Python</th><th scope="col">Share with a wheel</th>'
        '<th scope="col">Packages without one</th></tr></thead>'
        "<tbody>" + "".join(body) + "</tbody></table></div>"
    )


def _history_link(out: Path) -> str:
    """The index's links to the Platform history page (build_platform_history.py), the Windows on ARM fixes page
    (build_windows_arm.py), the free-threaded page (build_free_threaded.py), the Install-time builds page
    (build_install_builds.py) and the Lockdown page beside platforms/ (build_lockdown_page.py), which the publish step
    runs first,
    each only once it exists, so a failed build of one can't leave a dead link."""
    links = ""
    if (out / "history" / "index.html").is_file():
        links += (
            '<p><a href="history/">Python\'s platform shifts since 2019</a>: how many compiled packages shipped a wheel '
            "for Intel and Apple Silicon Macs, Windows and Linux on ARM, and free-threaded Python, month by month.</p>"
        )
    if (out / "windows-arm" / "index.html").is_file():
        links += (
            '<p><a href="windows-arm/">Windows on ARM: where the top Python packages stand</a>: top packages that ship Windows x64 '
            "wheels but not ARM64 ones, how each builds them, and the change that adds win_arm64.</p>"
        )
    if (out / "free-threaded" / "index.html").is_file():
        links += (
            '<p><a href="free-threaded/">Free-threaded Python: where the top packages stand</a>: top packages that ship '
            "CPython 3.14 wheels but not free-threaded 3.14t ones, how each builds them, the change that adds cp314t, "
            "and whether importing it keeps the GIL off.</p>"
        )
    if (out / "install-builds" / "index.html").is_file():
        links += (
            '<p><a href="install-builds/">Install-time builds</a>: how many top packages pip and uv build from source '
            "when installing, running the package's own build code, on each platform and Python.</p>"
        )
    if (out.parent / "lockdown" / "index.html").is_file():
        links += (
            '<p><a href="../lockdown/">Refusing install-time builds on popular Python projects</a>: what '
            "<code>wheelgap lockdown</code> finds in well-known projects' uv.lock, and the few packages each must still "
            "let build from source.</p>"
        )
    return links


def build(
    coverage_path: Path,
    wanted_path: Path,
    site: Path,
    config_path: Path | None = None,
    history_path: Path | None = None,
    blockers_path: Path | None = None,
) -> int:
    """Write the platform pages; with history_path (data/history.json), each also gets an "Over time"
    section and its change over 30 nights in the lede. Without it, or with an empty history, neither.
    With blockers_path (build_blockers.py's blockers.json), each platform with an entry there gets a
    "Blocking the most installs" section; a file that can't be used warns and leaves the section out."""
    scan = json.loads(coverage_path.read_text(encoding="utf-8"))
    history = update_history.read_history(history_path) if history_path is not None else []
    wanted = json.loads(wanted_path.read_text(encoding="utf-8"))
    if scan.get("schema") != SCAN_SCHEMA:
        sys.exit(f"build_platform_pages: coverage.json schema {scan.get('schema')!r}, expected {SCAN_SCHEMA}")
    if wanted.get("generated") != scan.get("generated") or not isinstance(wanted.get("targets"), dict):
        sys.exit("build_platform_pages: most-wanted.json is not from the same scan as coverage.json")
    e = html.escape
    targets = scan["targets"]
    packages = scan["packages"]
    total = len(packages)
    meta = f'<p class="meta">From the wheelgap {e(str(scan["wheelgap"]))} scan of {e(str(scan["generated"])[:10])}.</p>'
    campaigns = build_campaigns.load_campaigns(config_path) if config_path is not None and config_path.exists() else []
    newest = build_pages.newest_non_free_threaded(targets)
    blockers = (read_blockers(blockers_path, scan.get("generated")) if blockers_path is not None else None) or {}
    # The names build_pages.py writes a page for, so a blocker outside the scan isn't linked.
    page_names = {build_pages.canonical(p["name"]) for p in packages if isinstance(p.get("name"), str)}
    # Declared lab coverage. A label's platform part, not TARGETS[...]["platform"] (that's the interpreter's platform).
    lab_platforms = {label.split(" ", 1)[1] for label in build_lab.TARGETS}
    out = site / "platforms"
    out.mkdir(parents=True, exist_ok=True)
    urls = [f"{BASE}platforms/"]
    index_rows = []  # (friendly, platform, python, ok, percent, gaps) for the index table
    built = set()  # the platforms that got a page

    for platform, friendly in build_pages.PLATFORM_NAMES.items():
        # The newest non-free-threaded Python this platform has a target for (Pyodide lags behind).
        platform_targets = [t for t in targets if t["platform"] == platform and not str(t["python"]).endswith("t")]
        if not platform_targets:
            continue
        python = build_pages.newest_non_free_threaded(platform_targets)
        index = next(i for i, t in enumerate(targets) if t["python"] == python and t["platform"] == platform)
        label = targets[index]["label"]
        ok = sum(p["results"][index] in OK for p in packages)
        gaps = sum(p["results"][index] in ("source", "missing") for p in packages)
        percent = f"{ok * 100 / total:.1f}" if total else "0.0"
        what = "a prebuilt wheel or a Pyodide build" if platform == "pyodide" else "a prebuilt wheel"
        trend = build_campaigns.trend(history, label, "") if history else []
        lede = (
            f"{ok:,} of the top {total:,} PyPI packages ({percent}%) have {what} on {friendly} "
            f"for Python {python}{change_note(trend)}."
        )
        source = wanted["targets"].get(label, [])
        caption = f"Most-wanted wheels for Python {python} on {friendly}"
        table = _table(source[:50] if isinstance(source, list) else [], caption)

        campaign_links = []
        for c in campaigns:
            if c["platform"] != platform:
                continue
            c_python = c.get("python") or newest
            text = c["title"] if c_python == python else f"{c['title']} (Python {c_python})"
            campaign_links.append(f'<a href="../../campaigns/{e(c["id"])}/">{e(text)}</a>')
        extras = ("<p>Campaign: " + " · ".join(campaign_links) + "</p>") if campaign_links else ""
        if platform in lab_platforms:
            extras += '<p><a href="../../#lab-section">See build lab results</a> for this platform.</p>'

        title = f"Python {python} packages without {friendly} wheels"
        # The "Failed building wheel?" hub's section for this platform (build_failed_building_wheel.py, which the
        # publish step runs first), once it's built. Pyodide has none: nobody's pip builds there.
        hub = (
            f"<p>Failed building wheel on {e(friendly)}? "
            f'<a href="../../failed-building-wheel/#{e(platform)}">Every top package that builds from source here, '
            "and the fix</a></p>"
            if platform != "pyodide" and (site / "failed-building-wheel" / "index.html").is_file()
            else ""
        )
        content = (
            f"{hub}<section><h2>Most-wanted wheels for Python {e(python)}</h2>{table}{extras}"
            '<p><a href="../../">Search every package</a></p></section>'
        )
        # Whole-tree installs are only checked for some Pythons: the newest one with an entry for this platform.
        checked_targets = [t for t in platform_targets if t["label"] in blockers]
        if checked_targets:
            blockers_python = build_pages.newest_non_free_threaded(checked_targets)
            blockers_label = next(t["label"] for t in checked_targets if t["python"] == blockers_python)
            content += _blockers_section(blockers_python, blockers_label, blockers[blockers_label], page_names, python)
        picked = over_time(trend)
        if picked:
            content += (
                f"<section><h2>Over time</h2>{_over_time_table(picked, platform == 'pyodide')}"
                f'<p class="note">Nightly scan totals for {e(label)}, from data/history.json. A row marked'
                f" &ldquo;{NOT_LIKE_FOR_LIKE}&rdquo; was scanned with an earlier wheelgap than the latest night,"
                " so the difference can come from wheelgap rather than the packages.</p></section>"
            )
        url = f"{BASE}platforms/{platform}/"
        folder = out / platform
        folder.mkdir(exist_ok=True)
        (folder / "index.html").write_text(
            _page(
                title,
                lede,
                meta,
                content,
                url,
                "../../",
                feeds=[(f"New {platform} wheels", f"../../new/{platform}.xml")],
                crumb=friendly,
            ),
            encoding="utf-8",
        )
        index_rows.append((friendly, platform, python, ok, percent, gaps))
        built.add(platform)
        urls.append(url)

    # Worst first, as on the home page's leaderboard; ties by name.
    index_rows.sort(key=lambda row: (row[3] / total if total else 0.0, row[0]))
    if index_rows:
        worst = index_rows[0]
        counting = ", counting Pyodide builds" if worst[1] == "pyodide" else ""  # its share counts `bundled`
        lede = f"{worst[0]} has the fewest wheels: {worst[4]}% of the top {total:,} on Python {worst[2]}{counting}."
    else:
        lede = "The most-downloaded PyPI packages without a wheel, one page per platform."
    main = _page(
        "Wheel coverage by platform",
        lede,
        meta,
        f"<section><h2>Platforms</h2>{_index_table(index_rows)}{_history_link(out)}</section>",
        f"{BASE}platforms/",
        "../",
        # Every platform page's feed, so a feed reader pointed at the index finds them. PLATFORM_NAMES order.
        feeds=[(f"New {p} wheels", f"../new/{p}.xml") for p in build_pages.PLATFORM_NAMES if p in built],
    )
    (out / "index.html").write_text(main, encoding="utf-8")
    build_campaigns.add_to_sitemap(site, urls)
    return len(urls) - 1


if __name__ == "__main__":
    args = sys.argv[1:]
    options: dict[str, Path | None] = {"--history": None, "--blockers": None}
    for option in options:
        if option in args:
            at = args.index(option)
            if at + 1 >= len(args):
                sys.exit(f"build_platform_pages: {option} needs a path")
            options[option] = Path(args[at + 1])
            del args[at : at + 2]
    coverage, wanted, site = (Path(p) for p in args[0:3])
    config = Path(args[3]) if len(args) > 3 else None
    count = build(coverage, wanted, site, config, options["--history"], options["--blockers"])
    print(f"platforms: {count} pages in {site / 'platforms'}")
