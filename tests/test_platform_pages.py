"""Offline regression tests for crawlable platform pages (#111)."""

import contextlib
import datetime
import html
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import build_campaigns, build_lab, build_new_wheels, build_pages, build_platform_pages
from table_checks import check_tables

ROOT = Path(__file__).resolve().parents[1]

# Declared lab coverage for these tests. The musl entry's "platform" is the interpreter's (linux-aarch64), which must
# not count as lab coverage for Linux ARM64.
LAB = {
    "3.15 win-arm64": {"runner": "r", "python": "3.15", "platform": "win-arm64", "wheel": "win_arm64"},
    "3.14 musl-aarch64": {"runner": "r", "python": "3.14", "platform": "linux-aarch64", "wheel": "x"},
}


class PlatformPageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.site = self.root / "_site"
        self.site.mkdir()
        (self.site / "sitemap.xml").write_text(
            '<?xml version="1.0"?><urlset><url><loc>https://wheelgap.github.io/tracker/</loc></url></urlset>',
            encoding="utf-8",
        )
        # Pyodide has no target for the newest Python (3.15), so its page uses 3.14.
        self.scan = {
            "schema": 1,
            "generated": "2026-11-17T03:00:00+00:00",
            "wheelgap": "0.13.0",
            "targets": [
                {"label": "3.15 win-arm64", "python": "3.15", "platform": "win-arm64"},
                {"label": "3.15 linux-x86_64", "python": "3.15", "platform": "linux-x86_64"},
                {"label": "3.14 pyodide", "python": "3.14", "platform": "pyodide"},
                {"label": "3.15t win-arm64", "python": "3.15t", "platform": "win-arm64"},
                {"label": "3.15 linux-aarch64", "python": "3.15", "platform": "linux-aarch64"},
            ],
            "packages": [
                {
                    "name": "Typing_Extensions",
                    "rank": 1,
                    "version": "4.0",
                    "error": None,
                    "results": ["source", "wheel", "bundled", "source", "wheel"],
                },
                {
                    "name": "sample",
                    "rank": 2,
                    "version": "1.1",
                    "error": None,
                    "results": ["missing", "wheel", "wheel", "missing", "wheel"],
                },
                {
                    "name": "evil",
                    "rank": 3,
                    "version": "<b>&",
                    "error": None,
                    "results": ["missing", "wheel", "missing", "missing", "wheel"],
                },
            ],
        }
        evil = {"name": "evil", "version": "<b>&", "rank": 3, "status": "missing"}
        self.wanted = {
            "generated": self.scan["generated"],
            "targets": {
                "3.15 win-arm64": [
                    {"name": "Typing_Extensions", "version": "4.0", "rank": 1, "status": "source"},
                    {"name": "sample", "version": "1.1", "rank": 2, "status": "missing"},
                    {"name": "bad<script>", "version": "<broken>", "rank": 3, "status": "missing"},
                    evil,
                ],
                "3.15 linux-x86_64": [],
                "3.14 pyodide": [evil],
                "3.15 linux-aarch64": [],
            },
        }
        self.coverage = self.root / "coverage.json"
        self.index = self.root / "most-wanted.json"
        patcher = mock.patch.dict(build_lab.TARGETS, LAB, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_build(self, config=None):
        self.coverage.write_text(json.dumps(self.scan), encoding="utf-8")
        self.index.write_text(json.dumps(self.wanted), encoding="utf-8")
        return build_platform_pages.build(self.coverage, self.index, self.site, config)

    def read(self, platform):
        return (self.site / "platforms" / platform / "index.html").read_text(encoding="utf-8")

    def test_pages_counts_links_empty_and_sitemap(self):
        self.assertEqual(self.run_build(), 4)
        root = (self.site / "platforms" / "index.html").read_text(encoding="utf-8")
        win = self.read("win-arm64")
        linux = self.read("linux-x86_64")
        sitemap = (self.site / "sitemap.xml").read_text(encoding="utf-8")
        self.assertIn("Windows ARM64", root)
        self.assertIn("0 of the top 3 PyPI packages (0.0%) have a prebuilt wheel on Windows ARM64 for Python 3.15", win)
        self.assertIn("Most-wanted wheels for Python 3.15", win)
        self.assertIn('href="../../p/typing-extensions/"', win)
        self.assertIn('<span class="status s-source">from source</span>', win)
        self.assertIn('<span class="status s-missing">can&#x27;t install</span>', win)
        self.assertEqual(win.count('<table class="matrix">'), 1)
        self.assertNotIn("<ol>", win)
        self.assertIn('<p class="meta">From the wheelgap 0.13.0 scan of 2026-11-17.</p>', win)
        self.assertIn("None of the top packages", linux)
        self.assertIn("3 of the top 3", linux)
        self.assertIn("/tracker/platforms/win-arm64/", sitemap)
        self.assertEqual(sitemap.count("<loc>https://wheelgap.github.io/tracker/platforms/win-arm64/</loc>"), 1)
        self.assertIn("default-src", win)
        self.assertIn('<link rel="alternate" type="application/atom+xml" title="New win-arm64 wheels" href="../../new/win-arm64.xml">', win)
        for page in (root, win, linux):  # the footer's link to the tool, on the index and on each platform
            self.assertIn(f"</main>\n{build_campaigns.FOOTER}\n</body>", page)
            self.assertIn('<nav class="wg-subnav" aria-label="Tracker">', page)
        # on index (root): platforms has aria-current="page", no other does
        self.assertIn('<a href="/tracker/platforms/" aria-current="page">Platforms</a>', root)
        self.assertEqual(root.count('aria-current='), 1)
        for target in ("../", "/tracker/check/", "/tracker/platforms/", "../campaigns/", "../new/", "../drops/"):
            self.assertIn(f'<a href="{target}"', root)
        # on platform page (win): platforms has aria-current="true", no other does
        self.assertIn('<a href="/tracker/platforms/" aria-current="true">Platforms</a>', win)
        # ...besides the breadcrumb's, naming the page under the index; the index has no breadcrumb.
        # The page's own name for the platform, as in its title, not the URL's slug.
        self.assertIn('<nav class="crumbs" aria-label="Breadcrumb"><a href="../">Platforms</a> <span aria-hidden="true">›</span> '
                      f'<span aria-current="page">{build_pages.PLATFORM_NAMES["win-arm64"]}</span></nav>', win)
        self.assertIn(f'without {build_pages.PLATFORM_NAMES["win-arm64"]} wheels</h1>', win)
        self.assertEqual(win.count('aria-current='), 2)
        self.assertNotIn('class="crumbs"', root)
        for target in ("../../", "/tracker/check/", "/tracker/platforms/", "../../campaigns/", "../../new/", "../../drops/"):
            self.assertIn(f'<a href="{target}"', win)

    def test_index_advertises_each_platform_pages_feed(self):
        self.run_build()
        build_new_wheels.build(self.root / "missing.json", self.coverage, self.site)
        root = (self.site / "platforms" / "index.html").read_text(encoding="utf-8")
        links = re.findall(r'<link rel="alternate" type="application/atom\+xml" title="([^"]*)" href="([^"]*)">', root)
        self.assertEqual(root.count('rel="alternate"'), len(links))
        # One per platform with a page (linux-aarch64, pyodide, linux-x86_64 and win-arm64 here), in PLATFORM_NAMES order.
        pages = [p for p in build_pages.PLATFORM_NAMES if (self.site / "platforms" / p / "index.html").exists()]
        self.assertEqual(len(pages), 4)
        self.assertEqual(links, [(f"New {p} wheels", f"../new/{p}.xml") for p in pages])
        for _title, href in links:
            with self.subTest(href=href):
                feed = (self.site / "platforms" / href).resolve()
                self.assertEqual(feed.parent, (self.site / "new").resolve())
                self.assertTrue(feed.is_file(), "build_new_wheels.build() writes it")
        # Each platform page still has just its own feed.
        self.assertEqual(self.read("win-arm64").count('rel="alternate"'), 1)

    def test_links_the_failed_building_wheel_hub_once_built(self):
        self.run_build()
        self.assertNotIn("failed-building-wheel/", self.read("win-arm64"))
        (self.site / "failed-building-wheel").mkdir()
        (self.site / "failed-building-wheel" / "index.html").write_text("", encoding="utf-8")
        self.run_build()
        self.assertIn(
            '<p>Failed building wheel on Windows ARM64? <a href="../../failed-building-wheel/#win-arm64">',
            self.read("win-arm64"),
        )
        self.assertIn('href="../../failed-building-wheel/#linux-x86_64"', self.read("linux-x86_64"))
        self.assertNotIn("failed-building-wheel/", self.read("pyodide"))  # nobody's pip builds there

    def test_escaping(self):
        self.run_build()
        win = self.read("win-arm64")
        self.assertIn('href="../../p/evil/"', win)
        self.assertIn("&lt;b&gt;&amp;", win)
        self.assertNotIn("<b>&", win)
        self.assertNotIn("bad<script>", win)
        self.assertNotIn("<script", win)

    def test_social_cards_on_platform_index_and_details(self):
        self.run_build()
        paths = ["", "win-arm64/", "linux-x86_64/", "linux-aarch64/", "pyodide/"]
        for path in paths:
            with self.subTest(path=path):
                page = (self.site / "platforms" / path / "index.html").read_text(encoding="utf-8")
                title = re.search(r"<title>(.*?)</title>", page).group(1)
                description = re.search(r'<meta name="description" content="([^"]*)">', page).group(1)
                canonical = f"https://wheelgap.github.io/tracker/platforms/{path}"
                for name, value in {
                    "type": "website", "title": title, "description": description,
                    "url": canonical, "image": "https://wheelgap.github.io/tracker/og.png",
                    "image:width": "1280", "image:height": "640",
                }.items():
                    self.assertIn(f'<meta property="og:{name}" content="{value}">', page)
                self.assertIn(f'<link rel="canonical" href="{canonical}">', page)
                self.assertIn('<meta property="og:image:alt" content="wheelgap tracker:', page)
                self.assertIn('<meta name="twitter:card" content="summary_large_image">', page)

    def test_social_cards_escape_platform_names_and_urls(self):
        friendly = 'ARM "fast" <test> & small'
        base = 'https://example.test/"<test>&/'
        with mock.patch.dict(build_pages.PLATFORM_NAMES, {"win-arm64": friendly}), \
                mock.patch.object(build_platform_pages, "BASE", base):
            self.run_build()
        page = self.read("win-arm64")
        title = f"Python 3.15 packages without {friendly} wheels"
        description = f"0 of the top 3 PyPI packages (0.0%) have a prebuilt wheel on {friendly} for Python 3.15."
        self.assertIn(f'<meta property="og:title" content="{html.escape(title)}">', page)
        self.assertIn(f'<meta property="og:description" content="{html.escape(description)}">', page)
        url = html.escape(base + "platforms/win-arm64/")
        self.assertIn(f'<meta property="og:url" content="{url}">', page)
        self.assertIn(f'<link rel="canonical" href="{url}">', page)
        self.assertNotIn('<test>', page)

    def test_python_is_per_platform(self):
        # The newest Python (3.15) has no Pyodide target: the Pyodide page uses 3.14 and isn't empty.
        self.run_build()
        pyodide = self.read("pyodide")
        self.assertIn("for Python 3.14", pyodide)
        self.assertNotIn("3.15", pyodide)
        self.assertIn("2 of the top 3 PyPI packages (66.7%) have a prebuilt wheel or a Pyodide build", pyodide)
        self.assertIn('href="../../p/evil/"', pyodide)

    def test_campaign_links_match_platform_and_name_another_python(self):
        config = self.root / "campaigns.toml"
        config.write_text(
            '[[campaign]]\nid = "win-arm64"\ntitle = "Windows on ARM"\nplatform = "win-arm64"\ntop = 500\n'
            'start = 2026-11-01\npython = "3.14"\n\n'
            '[[campaign]]\nid = "linux"\ntitle = "Linux for the newest"\nplatform = "linux-x86_64"\ntop = 500\n'
            "start = 2026-11-01\n",
            encoding="utf-8",
        )
        self.run_build(config)
        win = self.read("win-arm64")
        linux = self.read("linux-x86_64")
        self.assertIn('<a href="../../campaigns/win-arm64/">Windows on ARM (Python 3.14)</a>', win)
        self.assertIn('<a href="../../campaigns/linux/">Linux for the newest</a>', linux)
        self.assertNotIn("campaigns/linux/", win)
        self.assertNotIn("Campaign:", self.read("pyodide"))

    def test_build_lab_link_uses_declared_target_labels(self):
        self.run_build()
        self.assertIn('href="../../#lab-section"', self.read("win-arm64"))
        self.assertNotIn("lab-section", self.read("linux-aarch64"))
        self.assertNotIn("lab-section", self.read("pyodide"))

    def test_index_lists_platforms_by_share_lowest_first(self):
        # Windows ARM64 0/3, Pyodide 2/3, Linux ARM64 3/3 and Linux x86_64 3/3 (tie, by name).
        self.run_build()
        root = (self.site / "platforms" / "index.html").read_text(encoding="utf-8")
        rows = re.findall(r'<tr><td><a href="([^"]+)/">([^<]+)</a></td><td>([^<]+)</td><td>([^<]+)</td><td>([^<]+)</td></tr>', root)
        self.assertEqual([r[0] for r in rows], ["win-arm64", "pyodide", "linux-aarch64", "linux-x86_64"])
        self.assertEqual(root.count('<table class="matrix">'), 1)
        self.assertNotIn("<ul>", root)
        description = re.search(r'<meta name="description" content="([^"]*)">', root).group(1)
        self.assertEqual(description, "Windows ARM64 has the fewest wheels: 0.0% of the top 3 on Python 3.15.")
        self.assertIn(f'<p class="lede">{description}</p>', root)
        by_platform = {r[0]: r for r in rows}
        self.assertEqual(by_platform["pyodide"][2:], ("3.14", "66.7% (wheel or Pyodide build)", "1"))
        self.assertEqual(by_platform["win-arm64"][2:], ("3.15", "0.0%", "3"))
        self.assertEqual(by_platform["linux-x86_64"][2:], ("3.15", "100.0%", "0"))

    def test_index_description_says_when_the_worst_share_counts_pyodide_builds(self):
        # With Windows ARM64 fully covered, Pyodide (2/3, one of them `bundled`) is the worst.
        for package in self.scan["packages"]:
            package["results"][0] = package["results"][3] = "wheel"
        self.run_build()
        root = (self.site / "platforms" / "index.html").read_text(encoding="utf-8")
        description = re.search(r'<meta name="description" content="([^"]*)">', root).group(1)
        self.assertEqual(
            description,
            "Pyodide (browser) has the fewest wheels: 66.7% of the top 3 on Python 3.14, counting Pyodide builds.",
        )

    def test_index_rows_match_each_platform_page(self):
        self.run_build()
        root = (self.site / "platforms" / "index.html").read_text(encoding="utf-8")
        rows = re.findall(r'<tr><td><a href="([^"]+)/">[^<]+</a></td><td>([^<]+)</td><td>([0-9.]+)%', root)
        for platform, python, percent in rows:
            with self.subTest(platform=platform):
                page = self.read(platform)
                self.assertIn(f"({percent}%) have", page)
                self.assertIn(f"for Python {python}.", page)

    def test_index_leaves_out_platforms_without_a_target(self):
        self.run_build()
        root = (self.site / "platforms" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("macos", root.lower().split("<main", 1)[1])
        self.assertEqual(root.count("<tr><td>"), 4)

    def test_rejects_stale_most_wanted_data(self):
        self.wanted["generated"] = "2026-11-16T03:00:00+00:00"
        with self.assertRaises(SystemExit):
            self.run_build()


class PackagePageRowLinkTests(unittest.TestCase):
    def test_matrix_row_headings_link_to_platform_pages(self):
        package = {
            "rank": 1,
            "name": "numpy",
            "version": "2.3.1",
            "downloads": 1,
            "pure": False,
            "error": None,
            "results": ["wheel", "source"],
        }
        scan = {
            "schema": 1,
            "generated": "2026-11-16T03:20:00+00:00",
            "wheelgap": "0.11.0",
            "summary": {},
            "targets": [
                {"label": "3.13 linux-x86_64", "python": "3.13", "platform": "linux-x86_64"},
                {"label": "3.13 musl-aarch64", "python": "3.13", "platform": "musl-aarch64"},
            ],
            "packages": [package],
        }
        page = build_pages.page(package, scan, "3.13")
        self.assertIn('<th scope="row"><a href="../../platforms/linux-x86_64/">Linux x86_64</a></th>', page)
        self.assertIn('href="../../platforms/musl-aarch64/"', page)


def night(i, wheels, wheelgap="0.13.0", label="3.15 win-arm64", packages=1000, bundled=0):
    """One history.json entry, i nights after 2026-09-01."""
    date = (datetime.date(2026, 9, 1) + datetime.timedelta(days=i)).isoformat()
    return {"date": date, "wheelgap": wheelgap, "packages": packages,
            "summary": {label: {"wheel": wheels, "bundled": bundled, "source": packages - wheels - bundled}}}


class OverTimeTests(unittest.TestCase):
    """The "Over time" section and the lede's change from data/history.json (#169).
    Uses PlatformPageTests' fixture without rerunning its tests."""

    setUp = PlatformPageTests.setUp
    run_build = PlatformPageTests.run_build
    read = PlatformPageTests.read

    def build_with(self, history):
        path = self.root / "history.json"
        path.write_text(json.dumps(history), encoding="utf-8")
        self.coverage.write_text(json.dumps(self.scan), encoding="utf-8")
        self.index.write_text(json.dumps(self.wanted), encoding="utf-8")
        build_platform_pages.build(self.coverage, self.index, self.site, None, path)
        return self.read("win-arm64")

    @staticmethod
    def names(page):
        section = page.split("<h2>Over time</h2>", 1)[1]
        return re.findall(r"<tr><td>([^<]+)</td><td>(\d{4}-\d\d-\d\d)</td>", section)

    def test_one_night(self):
        page = self.build_with([night(0, 500)])
        self.assertEqual(self.names(page), [("Latest", "2026-09-01")])
        self.assertIn("500 / 1,000</td><td>50.0%", page)
        self.assertIn("for Python 3.15.", page)  # one night: no change in the lede

    def test_eight_nights(self):
        page = self.build_with([night(i, 500 + i) for i in range(8)])
        self.assertEqual(self.names(page), [
            ("Latest", "2026-09-08"), ("Night before", "2026-09-07"), ("7 nights before", "2026-09-01"),
        ])  # 7 nights before is also the first night, so it isn't repeated
        self.assertIn("for Python 3.15, up 0.7 points since 2026-09-01.", page)

    def test_every_table_is_named_and_keyboard_scrollable(self):
        # #184: a platform page's most-wanted and Over time tables, and the index's table.
        page = self.build_with([night(i, 500 + i) for i in range(8)])
        self.assertEqual(check_tables(page), ["Most-wanted wheels for Python 3.15 on Windows ARM64", "Coverage over time"])
        self.assertEqual(page.count("<table"), 2)
        index = (self.site / "platforms" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(check_tables(index), ["Wheel coverage by platform"])

    def test_forty_nights(self):
        history = [night(i, 500 + i) for i in range(40)]
        page = self.build_with(history)
        self.assertEqual(self.names(page), [
            ("Latest", "2026-10-10"), ("Night before", "2026-10-09"), ("7 nights before", "2026-10-03"),
            ("30 nights before", "2026-09-10"), ("First recorded", "2026-09-01"),
        ])
        self.assertIn("53.9%", page)  # 539 / 1000
        self.assertIn("for Python 3.15, up 3.0 points in 30 nights.", page)
        # The shares are trend()'s for that label.
        trend = build_platform_pages.build_campaigns.trend(history, "3.15 win-arm64", "")
        for row in (trend[-1], trend[-2], trend[-8], trend[-31], trend[0]):
            self.assertIn(f"<td>{row['percent']:.1f}%</td>", page)

    def test_down_and_unchanged(self):
        self.assertIn(", down 1.0 points since 2026-09-01.", self.build_with([night(0, 510), night(1, 500)]))
        self.assertIn(", unchanged since 2026-09-01.", self.build_with([night(0, 500), night(1, 500)]))

    def test_lede_change_matches_the_shares_shown(self):
        # 1,000 / 3,000 is 33.3% and 1,004 / 3,000 is 33.5%: the lede says 0.2, not the unrounded 0.13 rounded to 0.1.
        page = self.build_with([night(0, 1000, packages=3000), night(1, 1004, packages=3000)])
        self.assertIn("<td>33.3%</td>", page)
        self.assertIn("<td>33.5%</td>", page)
        self.assertIn(", up 0.2 points since 2026-09-01.", page)

    def test_upgrade_marks_rows_and_drops_the_lede_change(self):
        history = [night(i, 500 + i, wheelgap="0.12.0" if i < 5 else "0.13.0") for i in range(8)]
        page = self.build_with(history)
        section = page.split("<h2>Over time</h2>", 1)[1]
        rows = re.findall(r"<tr>(.*?)</tr>", section)
        marked = [build_platform_pages.NOT_LIKE_FOR_LIKE in r for r in rows[1:]]  # skip the heading row
        self.assertEqual(marked, [False, False, True])  # latest, night before, 7 nights before (0.12.0)
        self.assertIn("for Python 3.15.", page)
        self.assertNotIn(" points ", page.split("</header>", 1)[0])

    def test_pyodide_counts_bundled(self):
        page = self.build_with([night(0, 100, label="3.14 pyodide", bundled=700)])
        pyodide = self.read("pyodide")
        self.assertIn("Wheels and Pyodide builds", pyodide)
        self.assertIn("800 / 1,000</td><td>80.0%", pyodide)
        self.assertNotIn("<h2>Over time</h2>", page)  # no night has win-arm64

    def test_no_history_leaves_the_pages_as_they_were(self):
        self.run_build()
        before = {p: self.read(p) for p in ("win-arm64", "pyodide")}
        for history in ([], [None, {"date": "x"}]):
            with self.subTest(history=history):
                with mock.patch("sys.stdout"):
                    self.build_with(history)
                self.assertEqual({p: self.read(p) for p in before}, before)

    def test_cli_history_flag(self):
        self.coverage.write_text(json.dumps(self.scan), encoding="utf-8")
        self.index.write_text(json.dumps(self.wanted), encoding="utf-8")
        history = self.root / "history.json"
        history.write_text(json.dumps([night(0, 500), night(1, 510)]), encoding="utf-8")
        script = Path(__file__).resolve().parent.parent / "scripts" / "build_platform_pages.py"
        subprocess.run([sys.executable, str(script), str(self.coverage), str(self.index), str(self.site),
                        "--history", str(history)], check=True, capture_output=True)
        self.assertIn("up 1.0 points since 2026-09-01", self.read("win-arm64"))


class BlockersSectionTests(unittest.TestCase):
    """The "Blocking the most installs" section from build_blockers.py's blockers.json (#183).
    Uses PlatformPageTests' fixture without rerunning its tests."""

    setUp = PlatformPageTests.setUp
    read = PlatformPageTests.read
    HEADING = "<h2>Blocking the most installs on Python 3.14</h2>"

    def blockers(self):
        """Whole-tree installs are checked for 3.14 (and 3.13), not the pages' 3.15; linux-aarch64 isn't checked."""
        for platform in ("win-arm64", "linux-x86_64"):
            for python in ("3.14", "3.13"):
                self.scan["targets"].append({"label": f"{python} {platform}", "python": python, "platform": platform})
                for package in self.scan["packages"]:
                    package["results"].append("wheel")
        many = [{"name": f"extra{i}", "count": 1, "examples": ["sample"]} for i in range(12)]
        return {
            "generated": self.scan["generated"],
            "targets": {
                "3.14 win-arm64": {
                    "checked": 1498,
                    "blockers": [
                        {"name": "Typing_Extensions", "count": 1029, "examples": ["sample", "not-scanned", "evil"]},
                        {"name": "outside<b>", "count": 9, "examples": ["bad<script>", 5]},
                        "cryptography",
                        {"name": "no-count", "examples": []},
                        {"name": "bool-count", "count": True, "examples": []},
                        {"name": "no-examples", "count": 3},
                        {"count": 3, "examples": []},
                        *many,
                    ],
                },
                "3.13 win-arm64": {"checked": 7, "blockers": [{"name": "older-python", "count": 7, "examples": []}]},
                "3.14t win-arm64": {"checked": 7, "blockers": [{"name": "free-threaded", "count": 7, "examples": []}]},
                "3.14 linux-x86_64": {"checked": 497, "blockers": []},
                "3.14 pyodide": {"checked": 0, "blockers": []},
            },
        }

    def build_with(self, blockers, *, raw=None, write=True):
        path = self.root / "blockers.json"
        if write:
            path.write_text(json.dumps(blockers) if raw is None else raw, encoding="utf-8")
        self.coverage.write_text(json.dumps(self.scan), encoding="utf-8")
        self.index.write_text(json.dumps(self.wanted), encoding="utf-8")
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            count = build_platform_pages.build(self.coverage, self.index, self.site, None, None, path)
        self.assertEqual(count, 4)  # the pages are always built
        return printed.getvalue()

    def test_section_lists_blockers_with_counts_examples_and_links(self):
        self.assertEqual(self.build_with(self.blockers()), "")
        win = self.read("win-arm64")
        section = win.split(self.HEADING, 1)[1].split("</section>", 1)[0]
        self.assertIn("Most-wanted wheels for Python 3.15", win)  # the page's own Python is still 3.15
        rows = re.findall(r"<tr><td>(.*?)</td><td>(.*?)</td><td>(.*?)</td></tr>", section)
        # Up to 10, in the file's order; the entries that aren't usable are skipped.
        self.assertEqual(len(rows), 10)
        self.assertEqual(
            rows[0],
            (
                '<a href="../../p/typing-extensions/">Typing_Extensions</a>',
                "1,029",
                '<a href="../../p/sample/">sample</a>, not-scanned, <a href="../../p/evil/">evil</a>',
            ),
        )
        # A name the scan has no page for is shown, escaped, without a link.
        self.assertEqual(rows[1], ("outside&lt;b&gt;", "9", "bad&lt;script&gt;"))
        self.assertEqual([r[0] for r in rows[2:]], [f"extra{i}" for i in range(8)])
        for skipped in ("cryptography", "no-count", "bool-count", "no-examples", "older-python", "free-threaded"):
            self.assertNotIn(skipped, win)
        self.assertIn("on 3.14 win-arm64 because", section)
        self.assertIn("1,498 trees were checked.", section)
        self.assertIn('<a href="../../data/blockers.json">data/blockers.json</a>', section)
        # The page is about 3.15 and the trees were checked on 3.14: the section says so, from the data (#15).
        self.assertIn(
            "Whole dependency trees are checked for Python 3.14 here, not 3.15, so this section is for Python 3.14.",
            section,
        )
        self.assertNotIn("<script", win)

    def test_none_blocked_line(self):
        self.build_with(self.blockers())
        linux = self.read("linux-x86_64")
        section = linux.split(self.HEADING, 1)[1].split("</section>", 1)[0]
        self.assertIn(
            "On Python 3.14, none of the 497 top-500 packages checked here is held back by another "
            "package's missing wheel.",
            section,
        )
        self.assertNotIn("<table", section)

    def test_platform_without_an_entry_or_checked_trees_has_no_section(self):
        self.build_with(self.blockers())
        self.assertNotIn("Blocking the most installs", self.read("linux-aarch64"))  # no entry
        self.assertNotIn("Blocking the most installs", self.read("pyodide"))  # nothing checked

    def test_without_blockers_the_pages_are_unchanged(self):
        self.blockers()
        self.coverage.write_text(json.dumps(self.scan), encoding="utf-8")
        self.index.write_text(json.dumps(self.wanted), encoding="utf-8")
        build_platform_pages.build(self.coverage, self.index, self.site)
        before = {p: self.read(p) for p in ("win-arm64", "linux-x86_64", "linux-aarch64", "pyodide")}
        self.assertIn("warning", self.build_with(None, write=False))
        self.assertEqual(before, {p: self.read(p) for p in before})

    def test_unusable_file_warns_and_leaves_the_section_out(self):
        good = self.blockers()
        cases = {
            "missing file": {"write": False},
            "invalid JSON": {"raw": "{not json"},
            "not an object": {"raw": "[]"},
            "targets not an object": {"raw": json.dumps({"generated": good["generated"], "targets": []})},
            "another scan": {"raw": json.dumps({**good, "generated": "2026-11-16T03:00:00+00:00"})},
        }
        for label, how in cases.items():
            with self.subTest(label):
                printed = self.build_with(None, **how)
                self.assertEqual(printed.count("::warning::build_platform_pages: "), 1)
                self.assertIn("so the platform pages have no blockers section", printed)
                for platform in ("win-arm64", "linux-x86_64"):
                    self.assertNotIn("Blocking the most installs", self.read(platform))
                    self.assertIn("Most-wanted wheels for Python 3.15", self.read(platform))

    def test_blockers_list_with_no_usable_entry_gives_no_section(self):
        """Skipping every entry must not turn into the "none ... is held back" line."""
        blockers = self.blockers()
        blockers["targets"]["3.14 linux-x86_64"]["blockers"] = ["cryptography", {"name": "no-count", "examples": []}]
        printed = self.build_with(blockers)
        self.assertEqual(printed.count("::warning::"), 1)
        self.assertIn("blockers.json has 1 target entry of another shape", printed)
        self.assertNotIn("Blocking the most installs", self.read("linux-x86_64"))
        self.assertNotIn("is held back", self.read("linux-x86_64"))
        self.assertIn(self.HEADING, self.read("win-arm64"))

    def test_table_has_an_accessible_name_and_column_header_scopes(self):
        self.build_with(self.blockers())
        section = self.read("win-arm64").split(self.HEADING, 1)[1].split("</section>", 1)[0]
        # Named and keyboard-scrollable like the page's other tables (#184), with a caption id of its own.
        self.assertIn("Packages blocking the most installs on Python 3.14", check_tables(self.read("win-arm64")))
        self.assertIn('<caption id="caption-blockers" class="visually-hidden">', section)
        self.assertEqual(
            re.findall(r"<th\b[^>]*>.*?</th>", section),
            ['<th scope="col">Package</th>', '<th scope="col">Other top-500 installs blocked</th>',
             '<th scope="col">For example</th>'],
        )

    def test_target_entry_of_another_shape_is_left_out_with_a_warning(self):
        blockers = self.blockers()
        for label, entry in (
            ("3.14 win-arm64", ["cryptography"]),
            ("3.13 win-arm64", {"checked": "7", "blockers": []}),
            ("3.14t win-arm64", {"checked": 7, "blockers": {}}),
        ):
            blockers["targets"][label] = entry
        printed = self.build_with(blockers)
        self.assertEqual(printed.count("::warning::"), 1)
        self.assertIn("blockers.json has 3 target entries of another shape", printed)
        self.assertNotIn("Blocking the most installs", self.read("win-arm64"))
        self.assertIn(self.HEADING, self.read("linux-x86_64"))

    def test_command_line_takes_blockers_with_history_in_either_order(self):
        path = self.root / "blockers.json"
        path.write_text(json.dumps(self.blockers()), encoding="utf-8")
        self.coverage.write_text(json.dumps(self.scan), encoding="utf-8")
        self.index.write_text(json.dumps(self.wanted), encoding="utf-8")
        history = self.root / "history.json"
        history.write_text(json.dumps([night(0, 500), night(1, 510)]), encoding="utf-8")
        script = Path(__file__).resolve().parent.parent / "scripts" / "build_platform_pages.py"
        subprocess.run([sys.executable, str(script), str(self.coverage), str(self.index), str(self.site),
                        "--blockers", str(path), "--history", str(history)], check=True, capture_output=True)
        win = self.read("win-arm64")
        self.assertIn(self.HEADING, win)
        self.assertIn("up 1.0 points since 2026-09-01", win)
        missing = subprocess.run([sys.executable, str(script), str(self.coverage), str(self.index), str(self.site),
                                  "--blockers"], capture_output=True, text=True)
        self.assertIn("--blockers needs a path", missing.stderr)
        self.assertNotEqual(missing.returncode, 0)

    def test_publish_step_builds_blockers_before_the_platform_pages(self):
        root = Path(__file__).resolve().parent.parent
        for name in (".github/workflows/scan.yml", "README.md"):
            with self.subTest(name):
                text = (root / name).read_text(encoding="utf-8")
                made = text.index("python3 scripts/build_blockers.py data/coverage.json _site/data/blockers.json")
                used = text.index("python3 scripts/build_platform_pages.py ")
                self.assertLess(made, used)
                line = text[used:].split("\n", 1)[0]
                self.assertIn("--blockers _site/data/blockers.json", line)


if __name__ == "__main__":
    unittest.main()


class RowsFoldTests(unittest.TestCase):
    """rows_fold(): a long table shows its first SHOWN_ROWS rows, with no script; style.css hides the rest."""

    def test_short_tables_are_unchanged_and_long_ones_get_the_links(self):
        table = "<table><tbody><tr id=\"a\"></tr></tbody></table>"
        self.assertEqual(build_platform_pages.rows_fold(table, build_platform_pages.SHOWN_ROWS), table)
        folded = build_platform_pages.rows_fold(table, 120)
        self.assertTrue(folded.startswith(f'<div class="rows-fold" id="all-packages">{table}'))
        self.assertIn('The first 30 of 120. <a href="#all-packages">Show all 120 packages</a>', folded)
        self.assertIn('<a href="#packages">Show the first 30 only</a>', folded)

    def test_the_stylesheet_hides_the_same_number_of_rows(self):
        css = (ROOT / "site/style.css").read_text(encoding="utf-8")
        n = build_platform_pages.SHOWN_ROWS + 1
        # Shown again when the table is the target ("Show all") or one of its rows is (#numpy), so anchors still work.
        self.assertIn(f".rows-fold:not(:target):not(:has(tr:target)) tbody tr:nth-child(n+{n}) {{ display: none; }}", css)
