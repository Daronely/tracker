"""Offline checks for the campaign pages and their index."""

import contextlib
import io
import re
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import build_campaigns, build_pages, update_changes, update_history
from table_checks import check_tables


CONFIG = """
[[campaign]]
id = "musl-aarch64"
title = "musllinux aarch64 wheels for the top 500"
platform = "musl-aarch64"
top = 5
start = "2026-11-10"
how_to = "https://github.com/wheelgap/tracker/blob/main/docs/adding-wheels-upstream.md"
"""


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.coverage = self.root / "coverage.json"
        self.history = self.root / "history.json"
        self.changes = self.root / "changes.json"
        self.config = self.root / "campaigns.toml"
        self.site = self.root / "_site"
        self.config.write_text(CONFIG, encoding="utf-8")
        self.scan = {
            "schema": 1,
            "generated": "2026-11-11T00:00:00+00:00",
            "wheelgap": "0.8.0",
            "targets": [
                {"label": "3.13 linux-x86_64", "python": "3.13", "platform": "linux-x86_64"},
                {"label": "3.13 musl-aarch64", "python": "3.13", "platform": "musl-aarch64"},
                {"label": "3.14t musl-aarch64", "python": "3.14t", "platform": "musl-aarch64"},
                {"label": "3.15 musl-aarch64", "python": "3.15", "platform": "musl-aarch64"},
                {"label": "3.15 linux-x86_64", "python": "3.15", "platform": "linux-x86_64"},
                {"label": "3.15 pyodide", "python": "3.15", "platform": "pyodide"},
            ],
            # Top 5: NumPy and requests have the wheel; psycopg2 is a real musl-aarch64 gap; newpy has no
            # 3.15 wheel on any platform (only Pyodide doesn't count); failed couldn't be looked up.
            "packages": [
                {"rank": 1, "name": "NumPy", "version": "2.0", "error": None, "pure": False,
                 "results": ["wheel", "source", "source", "wheel", "wheel", "source"]},
                {"rank": 2, "name": "psycopg2", "version": "2.9", "error": None, "pure": False,
                 "results": ["wheel", "source", "source", "source", "wheel", "source"]},
                {"rank": 3, "name": "requests", "version": "2.32", "error": None, "pure": True,
                 "results": ["wheel", "wheel", "wheel", "wheel", "wheel", "wheel"]},
                {"rank": 4, "name": "newpy", "version": "1.0", "error": None, "pure": False,
                 "results": ["wheel", "wheel", "source", "source", "source", "wheel"]},
                {"rank": 5, "name": "failed", "version": None, "error": "lookup failed", "pure": False,
                 "results": ["unknown", "unknown", "unknown", "unknown", "unknown", "unknown"]},
                {"rank": 6, "name": "outside-top", "version": "1.0", "error": None, "pure": False,
                 "results": ["wheel", "missing", "missing", "missing", "wheel", "missing"]},
            ],
        }
        self.history_data = [
            {"date": "2026-11-09", "wheelgap": "0.8.0", "packages": 100,
             "summary": {"3.15 musl-aarch64": {"wheel": 80, "source": 15, "missing": 5, "unknown": 0}}},
            {"date": "2026-11-11", "wheelgap": "0.8.0", "packages": 100,
             "summary": {"3.15 musl-aarch64": {"wheel": 85, "source": 10, "missing": 5, "unknown": 0}}},
        ]
        self.changes_data = [
            {"date": "2026-11-09", "gained": [
                {"name": "NumPy", "version": "1.9", "target": "3.15 musl-aarch64", "from": "source", "to": "wheel"},
            ], "lost": []},
            {"date": "2026-11-11", "gained": [
                {"name": "NumPy", "version": "2.0", "target": "3.15 musl-aarch64", "from": "source", "to": "wheel"},
                {"name": "outside-top", "version": "1.0", "target": "3.15 musl-aarch64", "from": "missing", "to": "wheel"},
                {"name": "psycopg2", "version": "2.9", "target": "3.15 linux-x86_64", "from": "source", "to": "wheel"},
                {"name": "newpy", "version": "1.0", "target": "3.15 musl-aarch64", "from": "missing", "to": "wheel"},
            ], "lost": []},
        ]

    def write_inputs(self):
        self.coverage.write_text(json.dumps(self.scan), encoding="utf-8")
        self.history.write_text(json.dumps(self.history_data), encoding="utf-8")
        self.changes.write_text(json.dumps(self.changes_data), encoding="utf-8")

    def built_page(self) -> str:
        self.write_inputs()
        self.assertEqual(
            build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site),
            1,
        )
        return (self.site / "campaigns" / "musl-aarch64" / "index.html").read_text(encoding="utf-8")

    def test_campaign_page_has_open_graph_and_twitter_card_tags(self):
        page = self.built_page()

        def meta(prefix, key):
            match = re.search(rf'<meta {prefix}="{key}" content="([^"]*)">', page)
            self.assertIsNotNone(match, key)
            return match.group(1)

        self.assertEqual(meta("property", "og:type"), "website")
        self.assertEqual(meta("property", "og:title"), "musllinux aarch64 wheels for the top 500")
        self.assertEqual(
            meta("property", "og:url"), "https://wheelgap.github.io/tracker/campaigns/musl-aarch64/"
        )
        self.assertEqual(meta("property", "og:image"), "https://wheelgap.github.io/tracker/og.png")
        self.assertEqual(meta("property", "og:image:width"), "1280")
        self.assertEqual(meta("property", "og:image:height"), "640")
        self.assertEqual(meta("name", "twitter:card"), "summary_large_image")

    def test_campaign_page_and_index_end_with_the_footer_that_links_the_tool(self):
        page = self.built_page()
        index = (self.site / "campaigns" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<a href="https://github.com/wheelgap/wheelgap">wheelgap (GitHub)</a>', build_campaigns.FOOTER)
        for html in (page, index):
            self.assertIn(f"</main>\n{build_campaigns.FOOTER}\n</body>", html)
            self.assertEqual(html.count("<footer"), 1)

    def test_campaigns_index_has_open_graph_and_twitter_card_tags(self):
        self.write_inputs()
        self.assertEqual(
            build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site),
            1,
        )
        page = (self.site / "campaigns" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<meta property="og:type" content="website">', page)
        self.assertIn('<meta property="og:title" content="Campaigns · wheelgap tracker">', page)
        self.assertIn(
            '<meta property="og:url" content="https://wheelgap.github.io/tracker/campaigns/">', page
        )
        self.assertIn('<meta name="twitter:card" content="summary_large_image">', page)

    def todo(self, page: str) -> str:
        return (
            page.split(">To do</h2>", 1)[1].split("Left out:", 1)[0].split(">Has an alternative</h2>", 1)[0]
            .split(">Done</h2>", 1)[0]
        )

    def set_aside(self, page: str) -> str:
        if ">Has an alternative</h2>" not in page:
            return ""
        return page.split(">Has an alternative</h2>", 1)[1].split(">Done</h2>", 1)[0]

    def page_with_note(self, kind, platforms='["musl-aarch64"]', versions=None, python=None) -> str:
        notes = self.root / "notes"
        notes.mkdir(exist_ok=True)
        extra = f'versions = "{versions}"\n' if versions else ""
        extra += f"python = {python}\n" if python else ""
        (notes / "psycopg2.toml").write_text(
            "[[note]]\n"
            f"platforms = {platforms}\n"
            f'kind = "{kind}"\n'
            'text = "Use psycopg2-binary."\n'
            'links = ["https://www.psycopg.org/docs/install.html"]\n'
            f"{extra}"
            "updated = 2026-11-11\n",
            encoding="utf-8",
        )
        self.write_inputs()
        build_campaigns.build(
            self.coverage, self.history, self.changes, self.config, self.site, notes_dir=notes
        )
        return (self.site / "campaigns" / "musl-aarch64" / "index.html").read_text(encoding="utf-8")

    def test_uses_newest_non_free_threaded_python_and_top_n(self):
        page = self.built_page()
        # 3.15, not 3.14t or 3.13. Of the 4 looked up, NumPy and requests have the wheel: 2 of 4.
        self.assertIn("Python 3.15", page)
        self.assertNotIn("3.14t", page)
        self.assertIn("<strong>50%</strong>", page)
        self.assertIn("(2 of 4)", page)
        self.assertIn("psycopg2", self.todo(page))
        self.assertIn("from source", page)
        self.assertNotIn("outside-top", page)

    def test_headline_also_counts_compiled_packages_only(self):
        page = self.built_page()
        # requests is pure Python; NumPy, psycopg2 and newpy have compiled code, and only NumPy has the wheel.
        self.assertIn("Of the 3 with compiled code, <strong>33.3%</strong> have one (1 of 3)", page)

    def test_alternative_note_moves_the_row_out_of_to_do(self):
        page = self.page_with_note("alternative")
        self.assertNotIn("psycopg2", self.todo(page))
        moved = self.set_aside(page)
        self.assertIn("psycopg2", moved)
        self.assertIn(
            '<a href="https://github.com/wheelgap/tracker/blob/main/notes/psycopg2.toml">has a note</a>', moved
        )
        self.assertIn("0 to ask about.", page)  # psycopg2 was the only to-do row
        self.assertIn(
            "Nothing to ask about: every package here without the wheel has an alternative", self.todo(page)
        )
        self.assertNotIn("already has a wheel", page)
        self.assertNotIn("A package with a note links it", page)  # the set-aside row doesn't count
        self.assertIn("Packages set aside under Has an alternative stay on the starting list", page)
        self.assertIn("(1 more with an alternative is listed below)", page)
        index = (self.site / "campaigns" / "index.html").read_text(encoding="utf-8")
        self.assertIn("<td>0</td></tr>", index)

    def test_all_platforms_alternative_note_also_moves_the_row(self):
        page = self.page_with_note("alternative", platforms='["all"]')
        self.assertNotIn("psycopg2", self.todo(page))
        self.assertIn("psycopg2", self.set_aside(page))

    def test_alternative_note_for_the_campaigns_python_moves_the_row(self):
        # The campaign is on Python 3.15 (the newest non-free-threaded one in the scan).
        page = self.page_with_note("alternative", python='["3.15"]')
        self.assertNotIn("psycopg2", self.todo(page))
        self.assertIn("psycopg2", self.set_aside(page))

    def test_alternative_note_for_another_python_leaves_the_row_in_to_do(self):
        # A note limited to 3.14t is about a free-threaded campaign, not this 3.15 one: it neither sets
        # psycopg2 aside nor shows up as a marker here.
        for python in ('["3.14t"]', '["3.13"]', '["3.13", "3.14t"]'):
            with self.subTest(python=python):
                page = self.page_with_note("alternative", python=python)
                self.assertIn("psycopg2", self.todo(page))
                self.assertNotIn("has a note", page)
                self.assertNotIn("Has an alternative", page)

    def test_informational_note_for_another_python_has_no_marker(self):
        page = self.page_with_note("workaround", python='["3.14t"]')
        self.assertIn("psycopg2", self.todo(page))
        self.assertNotIn("has a note", page)

    def test_informational_note_for_the_campaigns_python_keeps_the_marker(self):
        page = self.page_with_note("workaround", python='["3.15"]')
        self.assertIn('notes/psycopg2.toml">has a note</a>', self.todo(page))

    def test_informational_note_keeps_the_row_with_the_marker(self):
        for kind in ("workaround", "upstream-issue", "other-source"):
            with self.subTest(kind=kind):
                page = self.page_with_note(kind)
                todo = self.todo(page)
                self.assertIn("psycopg2", todo)
                self.assertIn("notes/psycopg2.toml\">has a note</a>", todo)
                self.assertIn("A package with a note links it", page)
                self.assertNotIn("Has an alternative", page)
                self.assertIn("1 to ask about.", page)
                self.assertNotIn("Packages set aside", page)

    def test_note_for_another_platform_or_version_is_ignored(self):
        # psycopg2 lacks a pyodide wheel too, so that note is current, just not for this campaign.
        for platforms, versions in (('["pyodide"]', None), ('["musl-aarch64"]', "<2")):
            with self.subTest(platforms=platforms, versions=versions):
                page = self.page_with_note("alternative", platforms=platforms, versions=versions)
                self.assertIn("psycopg2", self.todo(page))
                self.assertNotIn("has a note", page)
                self.assertNotIn("Has an alternative", page)
                self.assertNotIn("A package with a note links it", page)

    def test_note_marker_href_is_escaped(self):
        item = {"rank": 1, "name": "x", "version": "1", "status": "source", "canonical": "x",
                "note": 'https://example.com/a?b=1&c="<x>'}
        row = build_campaigns.rows_html([item], kind="todo", include_source=False, caption="To do", caption_id="c")
        self.assertIn('<a href="https://example.com/a?b=1&amp;c=&quot;&lt;x&gt;">has a note</a>', row)

    def test_every_table_is_named_and_keyboard_scrollable(self):
        # #184: the trend, To do, Has an alternative and Done tables of a campaign page, and the index's table.
        title = "musllinux aarch64 wheels for the top 500"
        trend, done = "Nightly scan totals for 3.15 musl-aarch64", f"{title}: packages done"
        page = self.built_page()
        self.assertEqual(check_tables(page), [trend, f"{title}: packages to do, most-downloaded first", done])
        self.assertEqual(page.count("<table"), 3)
        # With the note, the only package to do has an alternative: its row moves to that section's table.
        page = self.page_with_note("alternative")
        self.assertEqual(check_tables(page), [trend, f"{title}: packages with an alternative", done])
        index = (self.site / "campaigns" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(check_tables(index), ["All campaigns"])

    def test_table_captions_are_escaped(self):
        opened = build_campaigns.table_open('a<b> & "c"', 'x"y')
        self.assertIn('<caption id="x&quot;y" class="visually-hidden">a&lt;b&gt; &amp; &quot;c&quot;</caption>', opened)
        self.assertIn('aria-labelledby="x&quot;y"', opened)

    def test_cli_reads_the_repo_notes(self):
        # The CLI passes NOTES_DIR. Give the scan every platform the repo's psycopg2 note lists, so the
        # checker accepts that file, and check its marker reaches the page.
        note = build_campaigns.NOTES_DIR / "psycopg2.toml"
        self.assertTrue(note.exists(), "this test relies on the repo's notes/psycopg2.toml")
        known = {t["platform"] for t in self.scan["targets"]}
        for platform in build_campaigns.PLATFORM_NAMES:
            if platform not in known:
                self.scan["targets"].append({"label": f"3.15 {platform}", "python": "3.15", "platform": platform})
                for p in self.scan["packages"]:
                    p["results"].append("unknown" if p["error"] else "wheel")
        self.write_inputs()
        subprocess.run(
            [sys.executable, str(Path(build_campaigns.__file__)),
             str(self.coverage), str(self.history), str(self.changes),
             str(self.config), str(self.site)],
            capture_output=True, text=True, check=True,
        )
        page = (self.site / "campaigns" / "musl-aarch64" / "index.html").read_text(encoding="utf-8")
        self.assertIn('notes/psycopg2.toml">has a note</a>', page)

    def test_lookup_errors_are_left_out_and_said(self):
        page = self.built_page()
        self.assertIn("1 couldn't be looked up in this scan and aren't counted", page)
        self.assertNotIn("failed", self.todo(page))
        self.assertNotIn("s-error", page)

    def test_packages_with_no_wheels_for_the_python_are_left_out_of_to_do(self):
        page = self.built_page()
        todo = self.todo(page)
        self.assertNotIn("newpy", todo)
        left_out = page.split("Left out:", 1)[1].split("</p>", 1)[0]
        self.assertIn("1 package has no Python 3.15 wheel for any Linux platform yet (newpy)", left_out)

    def test_only_wheels_for_the_same_os_count_as_started(self):
        # A Windows wheel doesn't make a Linux-wide gap a musllinux one.
        self.scan["targets"].append({"label": "3.15 win-amd64", "python": "3.15", "platform": "win-amd64"})
        for package in self.scan["packages"]:
            package["results"].append("wheel")
        page = self.built_page()
        self.assertNotIn("newpy", self.todo(page))
        self.assertIn("(newpy)", page.split("Left out:", 1)[1])

    def test_campaign_python_overrides_the_newest(self):
        self.config.write_text(CONFIG + 'python = "3.13"\n', encoding="utf-8")
        page = self.built_page()
        self.assertIn("using Python 3.13 (set by the campaign)", page)
        # On 3.13 musl-aarch64 only requests and newpy have the wheel, so NumPy (a wheel on 3.15) is to do.
        self.assertIn("(2 of 4)", page)
        self.assertIn("NumPy", self.todo(page))

    def test_new_python_campaign_compares_with_the_python_before(self):
        # compare = "python": a gap is a 3.15 musl-aarch64 wheel missing where 3.13 (the newest older
        # non-free-threaded Python; 3.14t doesn't count) has one. newpy is that; psycopg2 has neither, so it's
        # left out, the reverse of the default campaign.
        self.config.write_text(CONFIG + 'python = "3.15"\ncompare = "python"\n', encoding="utf-8")
        page = self.built_page()
        todo = self.todo(page)
        self.assertIn("newpy", todo)
        self.assertNotIn("psycopg2", todo)
        self.assertIn("1 of the top 5 packages have an Alpine ARM64 wheel for Python 3.13 but not for 3.15", page)
        left_out = page.split("Left out:", 1)[1].split("</p>", 1)[0]
        self.assertIn("1 package has no Alpine ARM64 wheel for Python 3.13 or 3.15 (psycopg2)", left_out)

    def test_previous_python_is_on_the_campaigns_platform(self):
        # An older Python elsewhere doesn't count: with none on the platform, a new-Python campaign refuses to build.
        targets = [
            {"label": "3.13 macos-arm64", "python": "3.13", "platform": "macos-arm64"},
            {"label": "3.15 linux-x86_64", "python": "3.15", "platform": "linux-x86_64"},
        ]
        self.assertIsNone(build_campaigns.previous_python(targets, "3.15", "linux-x86_64"))
        self.assertEqual(build_campaigns.previous_python(targets, "3.15"), "3.13")
        with self.assertRaises(SystemExit):
            build_campaigns.compare_indexes(targets, "3.15", "linux-x86_64", "python")

    def test_previous_python_skips_free_threaded_and_newer(self):
        targets = self.scan["targets"] + [{"label": "3.16 linux-x86_64", "python": "3.16", "platform": "linux-x86_64"}]
        self.assertEqual(build_campaigns.previous_python(targets, "3.15"), "3.13")
        self.assertEqual(build_campaigns.previous_python(targets, "3.16"), "3.15")
        self.assertIsNone(build_campaigns.previous_python(targets, "3.13"))

    def test_new_python_campaign_baseline_and_todo_lists(self):
        self.recordable('python = "3.15"\ncompare = "python"\n')
        self.assertEqual(self.record(), ["musl-aarch64"])
        baseline = json.loads((self.root / "campaigns" / "musl-aarch64.json").read_text(encoding="utf-8"))
        # NumPy gained the wheel after the start but had no 3.13 musl-aarch64 wheel either, so it wasn't to do.
        self.assertEqual([p["name"] for p in baseline["packages"]], ["newpy"])
        scan = json.loads(self.coverage.read_text(encoding="utf-8"))
        campaign = build_campaigns.load_campaigns(self.config)[0]
        todo, _ = build_campaigns.todo_lists(
            build_campaigns.top_packages(scan, 4), scan, "3.15", "musl-aarch64", None, campaign["compare"]
        )
        self.assertEqual([item["name"] for item in todo], ["newpy"])

    GIL = 'python = "3.14t"\ncompare = "gil"\n'

    def add_regular_314(self):
        """A 3.14 musl-aarch64 target beside the fixture's 3.14t one: NumPy, newpy and requests have its wheel,
        psycopg2 doesn't. On 3.14t only requests has one."""
        self.scan["targets"].append({"label": "3.14 musl-aarch64", "python": "3.14", "platform": "musl-aarch64"})
        for package, result in zip(self.scan["packages"], ["wheel", "source", "wheel", "wheel", "unknown", "wheel"]):
            package["results"].append(result)

    def test_free_threaded_campaign_compares_with_the_gil_build(self):
        # compare = "gil" (#182): a gap is a 3.14t musl-aarch64 wheel missing where 3.14 has one. NumPy and newpy
        # are that. psycopg2 has neither, so it's left out. No package has a 3.14t wheel on another Linux
        # platform, so the platform rule would have asked about none of them.
        self.add_regular_314()
        self.config.write_text(CONFIG + self.GIL, encoding="utf-8")
        page = self.built_page()
        todo = self.todo(page)
        self.assertIn("NumPy", todo)
        self.assertIn("newpy", todo)
        self.assertNotIn("psycopg2", todo)
        self.assertNotIn("requests", todo)
        self.assertIn(
            "2 of the top 5 packages have an Alpine ARM64 wheel for Python 3.14 but not for free-threaded "
            "Python 3.14t, most-downloaded first",
            page,
        )
        left_out = page.split("Left out:", 1)[1].split("</p>", 1)[0]
        self.assertIn("1 package has no Alpine ARM64 wheel for Python 3.14 either (psycopg2).", left_out)
        self.assertIn("a missing Python 3.14t wheel isn't a free-threading gap", left_out)
        # The page says which Python its counts are for: 3.14 has more wheels here than 3.14t.
        self.assertIn("of the top 5 packages have an Alpine ARM64 wheel for Python 3.14t today (1 of 4)", page)
        self.assertIn("using Python 3.14t (set by the campaign)", page)
        status = json.loads((self.site / "data" / "campaigns" / "musl-aarch64.json").read_text(encoding="utf-8"))
        self.assertEqual(
            (status["compare"], status["python"], status["target"]), ("gil", "3.14t", "3.14t musl-aarch64")
        )
        self.assertEqual([row["name"] for row in status["todo"]], ["NumPy", "newpy"])
        self.assertEqual((status["wheels"], status["total"]), (1, 4))
        index = (self.site / "campaigns" / "index.html").read_text(encoding="utf-8")
        self.assertIn("<td>3.14t</td><td><strong>25%</strong> <span class=\"ver\">1 of 4</span></td><td>2</td>", index)
        self.assertIn("for a free-threaded campaign", index)

    def test_compare_indexes_for_gil(self):
        self.add_regular_314()
        targets = self.scan["targets"]
        labels = [targets[i]["label"] for i in build_campaigns.compare_indexes(targets, "3.14t", "musl-aarch64", "gil")]
        self.assertEqual(sorted(labels), ["3.14 musl-aarch64", "3.14t musl-aarch64"])
        # The regular build has to be scanned on the campaign's own platform, and the python has to be free-threaded.
        with self.assertRaisesRegex(SystemExit, "needs a free-threaded python with 3.14 on linux-x86_64"):
            build_campaigns.compare_indexes(
                targets + [{"label": "3.14t linux-x86_64", "python": "3.14t", "platform": "linux-x86_64"}],
                "3.14t", "linux-x86_64", "gil",
            )
        with self.assertRaises(SystemExit):
            build_campaigns.compare_indexes(targets, "3.14", "musl-aarch64", "gil")

    def test_free_threaded_python_and_gil_need_each_other(self):
        self.add_regular_314()
        for extra, message in (
            ('python = "3.14t"\n', 'free-threaded, so it needs compare = "gil"'),
            ('python = "3.14t"\ncompare = "platform"\n', 'free-threaded, so it needs compare = "gil"'),
            ('python = "3.14t"\ncompare = "python"\n', 'free-threaded, so it needs compare = "gil"'),
            ('python = "3.14"\ncompare = "gil"\n', 'compare = "gil" needs a free-threaded python'),
            ('compare = "gil"\n', 'compare = "gil" needs a free-threaded python'),
            ('python = "3.14tt"\ncompare = "gil"\n', "python must be like"),
        ):
            with self.subTest(extra=extra):
                self.config.write_text(CONFIG + extra, encoding="utf-8")
                with self.assertRaisesRegex(SystemExit, message):
                    build_campaigns.load_campaigns(self.config)
        self.config.write_text(CONFIG + self.GIL, encoding="utf-8")
        campaign = build_campaigns.load_campaigns(self.config)[0]
        self.assertEqual((campaign["python"], campaign["compare"]), ("3.14t", "gil"))

    def test_free_threaded_campaign_baseline_records_gil(self):
        self.add_regular_314()
        # requests gained the 3.14t wheel after the start, when it already had the 3.14 one: it was to do then,
        # so the reconstructed starting list has it beside today's to-do list (NumPy and newpy).
        self.changes_data.append({"date": "2026-11-11", "gained": [
            {"name": "requests", "version": "2.32", "target": "3.14t musl-aarch64", "from": "source", "to": "wheel"},
        ], "lost": []})
        self.recordable(self.GIL)
        self.assertEqual(self.record(), ["musl-aarch64"])
        baseline = json.loads((self.root / "campaigns" / "musl-aarch64.json").read_text(encoding="utf-8"))
        self.assertEqual((baseline["compare"], baseline["target"]), ("gil", "3.14t musl-aarch64"))
        self.assertEqual([p["name"] for p in baseline["packages"]], ["NumPy", "requests", "newpy"])
        done = self.done(self.built_page())
        self.assertIn("<strong>1 of the 3</strong> packages on the to-do list at the start (2026-11-10) now has an "
                      "Alpine ARM64 wheel for Python 3.14t.", done)
        self.assertIn("requests", done)
        # A list recorded by another rule isn't counted against this campaign.
        (self.root / "campaigns" / "musl-aarch64.json").unlink()
        self.write_baseline(compare="platform", target="3.14t musl-aarch64", top=4)
        self.assertIn("was recorded for other settings (compare platform)", self.done(self.built_page()))

    def test_recorded_baseline_keeps_its_compare(self):
        # #103: the rule a starting list was built by is recorded with it.
        self.recordable('python = "3.15"\ncompare = "python"\n')
        self.assertEqual(self.record(), ["musl-aarch64"])
        baseline = json.loads((self.root / "campaigns" / "musl-aarch64.json").read_text(encoding="utf-8"))
        self.assertEqual(baseline["compare"], "python")
        self.recordable()
        (self.root / "campaigns" / "musl-aarch64.json").unlink()
        self.assertEqual(self.record(), ["musl-aarch64"])
        baseline = json.loads((self.root / "campaigns" / "musl-aarch64.json").read_text(encoding="utf-8"))
        self.assertEqual(baseline["compare"], "platform")

    def test_baseline_for_another_compare_shows_no_count(self):
        # Recorded by the platform rule, read by a new-Python campaign: Done would count against the wrong list.
        self.config.write_text(CONFIG + 'python = "3.15"\ncompare = "python"\n', encoding="utf-8")
        self.write_baseline(compare="platform")
        done = self.done(self.built_page())
        self.assertIn("was recorded for other settings (compare platform)", done)
        self.assertNotIn("<strong>", done)

    def test_baseline_from_before_compare_isnt_checked_on_it(self):
        # The 3.15 campaign's list may be recorded before #103 lands, by the python rule but with no compare field:
        # that must not show as a mismatch.
        self.config.write_text(CONFIG + 'python = "3.15"\ncompare = "python"\n', encoding="utf-8")
        self.write_baseline()
        done = self.done(self.built_page())
        self.assertNotIn("No progress to show", done)

    def test_baseline_without_compare_still_matches_a_platform_campaign(self):
        self.write_baseline()  # no compare, as every baseline recorded before #103
        done = self.done(self.built_page())
        self.assertNotIn("No progress to show", done)
        self.assertIn("<strong>", done)

    def test_bad_baseline_compare_is_rejected(self):
        self.write_baseline(compare="os")
        self.write_inputs()
        with self.assertRaisesRegex(SystemExit, "compare must be one of"):
            build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site)

    def test_bad_compare_is_rejected(self):
        for extra, message in (('compare = "os"\n', "compare must be one of"),
                               ('compare = "python"\n', "needs a python")):
            with self.subTest(extra=extra):
                self.config.write_text(CONFIG + extra, encoding="utf-8")
                self.write_inputs()
                with self.assertRaisesRegex(SystemExit, message):
                    build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site)

    def test_bad_campaign_values_are_rejected(self):
        for line in ('python = "3.14t"', "python = 3.14", 'start = "2026-13-45"', "top = true",
                     'how_to = "http://example.com"', "description = 1"):
            with self.subTest(line=line):
                key = line.split(" ", 1)[0]
                config = "\n".join(x for x in CONFIG.splitlines() if not x.startswith(key + " "))
                self.config.write_text(config + "\n" + line + "\n", encoding="utf-8")
                self.write_inputs()
                with self.assertRaises(SystemExit):
                    build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site)

    def test_bare_toml_date_for_start(self):
        self.config.write_text(CONFIG.replace('start = "2026-11-10"', "start = 2026-11-10"), encoding="utf-8")
        done = self.built_page().split(">Done</h2>", 1)[1]
        self.assertIn("2026-11-11", done)

    def test_names_are_escaped(self):
        self.scan["packages"][1]["name"] = "<script>alert(1)</script>"
        page = self.built_page()
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;", page)
        # Not a name build_pages.py makes a page for, so no link to one.
        self.assertNotIn('href="../../p/&lt;', page)

    def test_description_replaces_the_default_lede(self):
        self.config.write_text(CONFIG + 'description = "Alpine on Graviton & friends."\n', encoding="utf-8")
        page = self.built_page()
        self.assertIn('<p class="lede">Alpine on Graviton &amp; friends.</p>', page)
        self.assertIn('href="../../p/numpy/"', page)
        self.assertIn('href="https://pypi.org/project/psycopg2/"', page)
        self.assertNotIn("Source</th>", page)

    def trend(self, page: str) -> str:
        return page.split(">Coverage</h2>", 1)[1].split(">To do</h2>", 1)[0]

    def test_trend_uses_history_for_the_badge_python_label(self):
        trend = self.trend(self.built_page())
        self.assertIn("85 / 100", trend)
        self.assertIn("Nightly scan totals for 3.15 musl-aarch64 since the campaign started on 2026-11-10", trend)

    def test_trend_starts_at_the_campaign_start(self):
        trend = self.trend(self.built_page())
        # 9 Nov is before the 10 Nov start.
        self.assertNotIn("2026-11-09", trend)
        self.assertNotIn("80 / 100", trend)
        self.assertIn("<td>2026-11-11</td>", trend)

    def test_trend_shows_the_latest_night_before_any_since_start(self):
        self.config.write_text(CONFIG.replace('start = "2026-11-10"', 'start = "2026-12-01"'), encoding="utf-8")
        trend = self.trend(self.built_page())
        self.assertNotIn("2026-11-09", trend)
        self.assertIn("<td>2026-11-11</td>", trend)
        self.assertIn(
            "on the latest night that has them (2026-11-11), as no night from the campaign's start on 2026-12-01 "
            "has them yet", trend
        )

    def test_trend_start_night_is_included(self):
        self.config.write_text(CONFIG.replace('start = "2026-11-10"', 'start = "2026-11-11"'), encoding="utf-8")
        self.history_data.append({"date": "2026-11-12", "wheelgap": "0.8.0", "packages": 100,
                                  "summary": {"3.15 musl-aarch64": {"wheel": 86}}})
        trend = self.trend(self.built_page())
        # The start night itself is a row, not only the nights after it.
        self.assertIn("<td>2026-11-11</td>", trend)
        self.assertIn("<td>2026-11-12</td>", trend)
        self.assertNotIn("2026-11-09", trend)
        self.assertIn("since the campaign started on 2026-11-11", trend)

    def test_trend_falls_back_when_nights_since_start_lack_the_label(self):
        # 12 Nov is after the start but has no totals for this target.
        self.config.write_text(CONFIG.replace('start = "2026-11-10"', 'start = "2026-11-12"'), encoding="utf-8")
        self.history_data.append({"date": "2026-11-12", "wheelgap": "0.8.0", "packages": 100, "summary": {}})
        trend = self.trend(self.built_page())
        self.assertIn("on the latest night that has them (2026-11-11)", trend)

    def marks(self, history):
        return [(r["date"], r["upgrade"]) for r in build_campaigns.trend(history, "L", "2000-01-01")]

    def test_trend_marker_logic(self):
        def night(date, version, label=True):
            return {"date": date, "wheelgap": version, "packages": 10, "summary": {"L": {"wheel": 1}} if label else {}}
        # No marker on the first row, even with a version.
        self.assertEqual(self.marks([night("d1", "0.7.0")]), [("d1", "")])
        # A blank version isn't marked and doesn't reset what the next row is compared with.
        self.assertEqual(
            self.marks([night("d1", "0.7.0"), night("d2", ""), night("d3", "0.7.0")]),
            [("d1", ""), ("d2", ""), ("d3", "")],
        )
        self.assertEqual(
            self.marks([night("d1", "0.7.0"), night("d2", ""), night("d3", "0.9.0")]),
            [("d1", ""), ("d2", ""), ("d3", "0.9.0")],
        )
        # The upgrade night lacks the label: the next row for the label is still marked.
        self.assertEqual(
            self.marks([night("d1", "0.7.0"), night("d2", "0.9.0", label=False), night("d3", "0.9.0")]),
            [("d1", ""), ("d3", "0.9.0")],
        )
        # A night without the label doesn't count as the previous row.
        self.assertEqual(
            self.marks([night("d1", "0.7.0"), night("d2", "0.9.0", label=False), night("d3", "0.7.0")]),
            [("d1", ""), ("d3", "")],
        )

    def test_trend_date_and_upgrade_are_escaped(self):
        self.history_data[0]["wheelgap"] = "0.7.0"
        self.history_data[1]["wheelgap"] = "0.9<i>"
        trend = self.trend(self.built_page())
        self.assertIn("<td>wheelgap 0.9&lt;i&gt;</td>", trend)
        # A date that isn't YYYY-MM-DD is left out by update_history.read_history (#168), so it never reaches the page.
        self.history_data[1]["date"] = "2026-11-11<b>"
        with contextlib.redirect_stdout(io.StringIO()) as out:
            trend = self.trend(self.built_page())
        self.assertIn("::warning::", out.getvalue())
        self.assertNotIn("2026-11-11", trend)
        self.assertNotIn("<b>", trend)
        self.assertNotIn("<i>", trend)

    def test_unsafe_campaign_id_is_rejected(self):
        for ident in ("../x", "x/y", "X", "a--b", ""):
            with self.subTest(ident=ident):
                self.config.write_text(CONFIG.replace('id = "musl-aarch64"', f'id = "{ident}"'), encoding="utf-8")
                self.write_inputs()
                with self.assertRaisesRegex(SystemExit, "invalid campaign id"):
                    build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site)
        self.assertFalse((self.root / "x").exists())

    def test_title_version_and_left_out_names_are_escaped(self):
        self.config.write_text(CONFIG.replace(
            'title = "musllinux aarch64 wheels for the top 500"', 'title = "Alpine <ARM> & co"'
        ), encoding="utf-8")
        self.scan["packages"][1]["version"] = "2.9<x>"
        self.scan["packages"][3]["name"] = "new<py>"
        page = self.built_page()
        self.assertIn("<h1>Alpine &lt;ARM&gt; &amp; co</h1>", page)
        self.assertIn('<span class="ver">2.9&lt;x&gt;</span>', self.todo(page))
        self.assertIn("(new&lt;py&gt;)", page.split("Left out:", 1)[1])
        for raw in ("<ARM>", "<x>", "new<py>"):
            self.assertNotIn(raw, page)

    def test_trend_marks_a_wheelgap_version_change(self):
        self.history_data[1]["wheelgap"] = "0.9.0"
        self.history_data.append(
            {"date": "2026-11-12", "wheelgap": "0.9.0", "packages": 100,
             "summary": {"3.15 musl-aarch64": {"wheel": 86, "source": 9, "missing": 5, "unknown": 0}}}
        )
        trend = self.trend(self.built_page())
        self.assertIn('<th scope="col">Note</th>', trend)
        # 11 Nov is the first 0.9.0 night (9 Nov, before start, was 0.8.0); 12 Nov is unchanged.
        self.assertIn("<tr><td>2026-11-11</td><td>85 / 100</td><td>85%</td><td>wheelgap 0.9.0</td></tr>", trend)
        self.assertIn("<tr><td>2026-11-12</td><td>86 / 100</td><td>86%</td><td></td></tr>", trend)
        self.assertIn("can come from the tool", trend)

    def test_trend_has_no_note_column_without_a_version_change(self):
        trend = self.trend(self.built_page())
        self.assertNotIn("Note</th>", trend)
        self.assertNotIn("wheelgap 0.8.0", trend)
        self.assertNotIn("can come from the tool", trend)

    def test_done_is_gains_on_or_after_start_in_the_current_top_n(self):
        page = self.built_page()
        # 11 Nov gain for NumPy is in; 9 Nov is before start; outside-top is rank 6; linux-x86_64 is wrong target.
        done = page.split(">Done</h2>", 1)[1]
        self.assertIn("NumPy", done)
        self.assertIn("2026-11-11", done)
        self.assertNotIn("2026-11-09", done)
        self.assertNotIn("outside-top", done)
        self.assertNotIn("psycopg2", done)
        # newpy gained the wheel on 11 Nov but no longer has it: not done.
        self.assertNotIn("newpy", done)
        self.assertIn("<td>from source</td>", done)
        self.assertIn("keeps the last 90 days", done)

    def write_baseline(self, **fields):
        # Matches CONFIG: same campaign, top, start and target.
        baseline = {
            "schema": 1, "campaign": "musl-aarch64", "target": "3.15 musl-aarch64", "top": 5,
            "start": "2026-11-10", "recorded": "2026-11-10", "wheelgap": "0.8.0",
            "packages": [
                {"name": "NumPy", "rank": 1, "status": "source"},
                {"name": "psycopg2", "rank": 2, "status": "source"},
                {"name": "newpy", "rank": 4, "status": "missing"},
            ],
        }
        baseline.update(fields)
        (self.root / "campaigns").mkdir(exist_ok=True)
        (self.root / "campaigns" / "musl-aarch64.json").write_text(json.dumps(baseline), encoding="utf-8")

    def done(self, page: str) -> str:
        return page.split(">Done</h2>", 1)[1]

    def set_start(self, start: str):
        self.config.write_text(CONFIG.replace('start = "2026-11-10"', f'start = "{start}"'), encoding="utf-8")

    def recordable(self, extra: str = ""):
        # Top 4 leaves out "failed", whose lookup failed, so a baseline can be recorded.
        self.config.write_text(CONFIG.replace("top = 5", "top = 4") + extra, encoding="utf-8")
        self.write_inputs()

    def record(self, **kwargs):
        return build_campaigns.record_baselines(
            self.coverage, self.changes, self.config, self.root / "campaigns", **kwargs
        )

    def test_done_comes_from_the_recorded_baseline(self):
        self.write_baseline()
        done = self.done(self.built_page())
        # NumPy has the wheel now; its latest gain (11 Nov) is still in the change log.
        self.assertIn("<td>2026-11-11</td>", done)
        self.assertIn("NumPy", done)
        # psycopg2 never gained it; newpy gained it on 11 Nov and lost it again.
        self.assertNotIn("psycopg2", done)
        self.assertNotIn("newpy", done)
        self.assertIn(
            "<strong>1 of the 3</strong> packages on the to-do list at the start (2026-11-10) now has an", done
        )
        self.assertIn("The starting list is recorded in data/campaigns/musl-aarch64.json.", done)
        self.assertNotIn("reconstructed", done)
        self.assertIn("new to the top", done)
        self.assertIn("<td>from source</td>", done)

    def test_done_counts_a_package_that_left_the_top_n(self):
        # outside-top (rank 6) was on the list at the start, then gained the wheel and slipped out of the top 5.
        self.scan["packages"][5]["results"][3] = "wheel"
        self.write_baseline(packages=[{"name": "outside-top", "rank": 5, "status": "missing"}])
        done = self.done(self.built_page())
        self.assertIn("<strong>1 of the 1</strong> package on the to-do list", done)
        self.assertIn("outside-top", done)

    def test_done_ignores_errored_packages(self):
        self.scan["packages"][4]["results"][3] = "wheel"  # "failed" has an error; its results don't count
        self.write_baseline(packages=[{"name": "failed", "rank": 5, "status": "source"}])
        done = self.done(self.built_page())
        self.assertIn("<strong>0 of the 1</strong> package on the to-do list at the start (2026-11-10) now have", done)
        self.assertNotIn("failed", done.split("</p>", 2)[2])

    def test_done_dates_come_from_the_campaign_target_only(self):
        # psycopg2 has a wheel now; its only logged gain is on 3.15 linux-x86_64, not this target.
        self.scan["packages"][1]["results"][3] = "wheel"
        self.write_baseline(packages=[{"name": "psycopg2", "rank": 2, "status": "source"}])
        done = self.done(self.built_page())
        self.assertIn("<td>not in the log</td>", done)
        self.assertNotIn("2026-11-11", done)

    def test_gain_older_than_the_change_log_still_counts_as_done(self):
        self.set_start("2026-08-01")
        self.write_baseline(start="2026-08-01", recorded="2026-08-01")
        # NumPy's gain has aged out of the 90-day log: it's still done, dated before the oldest night kept.
        for entry in self.changes_data:
            entry["gained"] = [g for g in entry["gained"] if g["name"] != "NumPy"]
        done = self.done(self.built_page())
        self.assertIn("NumPy", done)
        self.assertIn("<td>before 2026-11-09</td>", done)
        self.assertIn("<strong>1 of the 3</strong>", done)

    def test_gain_on_a_night_the_log_skipped(self):
        # The log covers the whole campaign but has no gain for NumPy (a wheelgap upgrade night).
        self.write_baseline()
        for entry in self.changes_data:
            entry["gained"] = [g for g in entry["gained"] if g["name"] != "NumPy"]
        done = self.done(self.built_page())
        self.assertIn("<td>not in the log</td>", done)

    def test_baseline_for_other_settings_shows_no_count(self):
        for fields, said in (({"target": "3.14 <musl>"}, "target 3.14 &lt;musl&gt;"),
                             ({"start": "2026-11-01<s>"}, "start 2026-11-01&lt;s&gt;"),
                             ({"top": 500}, "top 500"),
                             ({"campaign": "other"}, "campaign other")):
            with self.subTest(fields=fields):
                self.write_baseline(**fields)
                done = self.done(self.built_page())
                self.assertIn("No progress to show: data/campaigns/musl-aarch64.json was recorded for other settings", done)
                self.assertIn(said, done)
                self.assertIn("Delete it to record a new starting list", done)
                self.assertNotIn("<strong>", done)
                self.assertNotIn("NumPy", done)
                self.assertNotIn("<s>", done)
                self.assertNotIn("<musl>", done)

    def status(self) -> dict:
        self.built_page()
        return json.loads((self.site / "data" / "campaigns" / "musl-aarch64.json").read_text(encoding="utf-8"))

    def test_status_file_has_the_page_numbers_and_lists(self):
        self.write_baseline()
        status = self.status()
        self.assertEqual(
            {k: status[k] for k in ("schema", "generated", "campaign", "target", "platform", "python", "top", "start",
                                    "share", "wheels", "total")},
            {"schema": 1, "generated": "2026-11-11T00:00:00+00:00", "campaign": "musl-aarch64",
             "target": "3.15 musl-aarch64", "platform": "musl-aarch64", "python": "3.15", "top": 5,
             "start": "2026-11-10", "share": 50.0, "wheels": 2, "total": 4},
        )
        self.assertEqual(status["url"], "https://wheelgap.github.io/tracker/campaigns/musl-aarch64/")
        self.assertEqual(status["todo"], [{"rank": 2, "name": "psycopg2", "version": "2.9", "status": "source"}])
        self.assertEqual(status["has_alternative"], [])
        self.assertEqual(status["done"], [{"name": "NumPy", "version": "2.0", "date": "2026-11-11", "was": "source"}])
        self.assertEqual(status["baseline"]["recorded"], "2026-11-10")
        self.assertEqual(status["baseline"]["mismatch"], [])
        self.assertEqual([p["name"] for p in status["baseline"]["packages"]], ["NumPy", "psycopg2", "newpy"])
        index = json.loads((self.site / "data" / "campaigns.json").read_text(encoding="utf-8"))
        self.assertEqual(index["schema"], 1)
        self.assertEqual(
            index["campaigns"],
            [{"id": "musl-aarch64", "title": "musllinux aarch64 wheels for the top 500", "platform": "musl-aarch64",
              "python": "3.15", "share": 50.0, "wheels": 2, "total": 4, "todo": 1,
              "url": "https://wheelgap.github.io/tracker/campaigns/musl-aarch64/",
              "data": "https://wheelgap.github.io/tracker/data/campaigns/musl-aarch64.json"}],
        )

    def test_status_file_moves_alternatives_and_keeps_note_links(self):
        self.page_with_note("alternative")
        status = json.loads((self.site / "data" / "campaigns" / "musl-aarch64.json").read_text(encoding="utf-8"))
        self.assertEqual(status["todo"], [])
        self.assertEqual(
            status["has_alternative"],
            [{"rank": 2, "name": "psycopg2", "version": "2.9", "status": "source",
              "note": "https://github.com/wheelgap/tracker/blob/main/notes/psycopg2.toml"}],
        )

    def test_status_file_for_a_baseline_with_other_settings_has_no_done_list(self):
        self.write_baseline(top=500)
        status = self.status()
        self.assertIsNone(status["done"])
        self.assertEqual(status["baseline"]["mismatch"], ["top 500"])

    def test_status_file_without_a_baseline_yet(self):
        status = self.status()
        self.assertIsNone(status["baseline"]["recorded"])
        self.assertEqual(status["baseline"]["mismatch"], [])
        # Today's to-do list plus the packages that gained the wheel since the start.
        self.assertEqual([p["name"] for p in status["baseline"]["packages"]], ["NumPy", "psycopg2"])
        self.assertEqual([d["name"] for d in status["done"]], ["NumPy"])

    def test_pages_link_the_status_files(self):
        page = self.built_page()
        self.assertIn('<a href="../../data/campaigns/musl-aarch64.json">', page)
        index = (self.site / "campaigns" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<a href="../data/campaigns.json">', index)

    def test_campaign_pages_have_site_nav(self):
        page = self.built_page()
        self.assertIn(build_campaigns.site_header("../../", current="campaigns", inside=True), page)
        # The shared header marks Tracker, the tracker's row marks Campaigns.
        self.assertIn('<a href="/tracker/" aria-current="true">Tracker</a>', page)
        self.assertIn('<a href="../../campaigns/" aria-current="true">Campaigns</a>', page)
        # The third is the breadcrumb's, naming this page under its parent (no "wheelgap tracker" eyebrow any more).
        self.assertIn(
            '<nav class="crumbs" aria-label="Breadcrumb"><a href="../">Campaigns</a> <span aria-hidden="true">›</span> '
            '<span aria-current="page">musl-aarch64</span></nav>', page)
        self.assertEqual(page.count("aria-current="), 3)
        self.assertNotIn('class="eyebrow"', page)
        for target in ("../../", "/tracker/check/", "/tracker/platforms/", "../../campaigns/", "../../new/", "../../drops/"):
            self.assertIn(f'<a href="{target}"', page)

        index = (self.site / "campaigns" / "index.html").read_text(encoding="utf-8")
        self.assertIn(build_campaigns.site_header("../", current="campaigns"), index)
        self.assertIn('<a href="../campaigns/" aria-current="page">Campaigns</a>', index)
        self.assertEqual(index.count("aria-current="), 2)
        for target in ("../", "/tracker/check/", "/tracker/platforms/", "../campaigns/", "../new/", "../drops/"):
            self.assertIn(f'<a href="{target}"', index)

    def test_site_nav_helper_behavior(self):
        # Package page / default: no aria-current
        nav = build_campaigns.site_nav("../../")
        self.assertIn('<nav class="wg-subnav" aria-label="Tracker">', nav)
        self.assertNotIn("aria-current", nav)
        self.assertIn('<a href="../../">Search packages</a>', nav)
        self.assertIn('<a href="../../campaigns/">Campaigns</a>', nav)
        self.assertIn('<a href="../../new/">New wheels</a>', nav)
        self.assertIn('<a href="../../drops/">Dropped platforms</a>', nav)
        # The links in their own box, which scrolls sideways in one row on a phone
        self.assertIn('<div class="wg-subnav-inner">\n      <div class="wg-subnav-links">\n        <a href="../../">', nav)

        # A section's own page in the row
        nav_new = build_campaigns.site_nav("../", current="new")
        self.assertIn('<a href="../new/" aria-current="page">New wheels</a>', nav_new)
        self.assertEqual(nav_new.count("aria-current"), 1)

        # Check a repo and Platforms are in the shared header, which marks them instead of Tracker
        head = build_campaigns.site_header("../", current="platforms")
        self.assertIn('<a href="/tracker/platforms/" aria-current="page">Platforms</a>', head)
        self.assertEqual(head.count("aria-current"), 1)
        head_sub = build_campaigns.site_header("../../", current="platforms", inside=True)
        self.assertIn('<a href="/tracker/platforms/" aria-current="true">Platforms</a>', head_sub)
        self.assertEqual(head_sub.count("aria-current"), 1)

        # A package page: Tracker, and nothing in the row
        head_pkg = build_campaigns.site_header("../../")
        self.assertIn('<a href="/tracker/" aria-current="true">Tracker</a>', head_pkg)
        self.assertEqual(head_pkg.count("aria-current"), 1)
        self.assertTrue(head_pkg.startswith('  <a class="wg-skip" href="#page_content">'))

        # Every link of the shared header, in order
        bar = build_campaigns.site_bar()
        self.assertEqual(re.findall(r'<a href="([^"]+)">([^<]+)</a>', bar), [
            ("/tracker/check/", "Check a repo"), ("/tracker/", "Tracker"), ("/tracker/platforms/", "Platforms"),
            ("/wheelgap/", "Docs"), ("/wheels/", "Gap wheels"), ("https://github.com/wheelgap/wheelgap", "GitHub"),
        ])
        self.assertIn('<a class="wg-brand" href="/"', bar)
        # On a phone the links are a popover behind the menu button, which comes right before them (no script)
        self.assertIn('<button class="wg-menu-btn" type="button" popovertarget="wg-nav" aria-label="Menu"><svg ', bar)
        self.assertIn('</svg></button>\n      <nav class="wg-nav" id="wg-nav" popover aria-label="wheelgap">', bar)
        self.assertEqual(bar.count('id="wg-nav"'), 1)
        # Its first child closes it (a tap outside the links), out of the tab order and hidden from screen readers
        self.assertIn('popover aria-label="wheelgap">\n        <button class="wg-menu-close" type="button" '
                      'popovertarget="wg-nav" popovertargetaction="hide" tabindex="-1" aria-hidden="true"></button>', bar)

        # A misspelt section fails the build rather than quietly marking nothing
        with self.assertRaises(ValueError):
            build_campaigns.site_nav("../", current="platform")
        with self.assertRaises(ValueError):
            build_campaigns.site_bar("platform")

    def test_bad_baseline_is_rejected(self):
        for fields in ({"schema": 2}, {"packages": [{"rank": 1}]}, {"start": None}, {"campaign": None},
                       {"top": "5"}, {"top": True}):
            with self.subTest(fields=fields):
                self.write_baseline(**fields)
                self.write_inputs()
                with self.assertRaises(SystemExit):
                    build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site)

    def test_empty_baseline(self):
        self.write_baseline(packages=[])
        done = self.done(self.built_page())
        self.assertIn("Nothing was on the to-do list at the start (2026-11-10).", done)
        self.assertIn("None yet.", done)

    def test_hand_edited_duplicates_count_once(self):
        self.write_baseline(packages=[{"name": "NumPy", "status": "source"}, {"name": "numpy", "status": "source"},
                                      {"name": "psycopg2", "status": "source"}])
        done = self.done(self.built_page())
        self.assertIn("<strong>1 of the 2</strong> packages", done)
        self.assertEqual(done.count('href="../../p/numpy/"'), 1)

    def test_baseline_values_in_the_done_table_are_escaped(self):
        self.write_baseline(recorded="2026-11-12<r>", packages=[{"name": "NumPy", "status": "<s>"}])
        # A date that isn't YYYY-MM-DD is left out by update_changes.read_changes (#168), so it never reaches the page.
        self.changes_data[1]["date"] = "2026-11-11<d>"
        with contextlib.redirect_stdout(io.StringIO()) as out:
            done = self.done(self.built_page())
        self.assertIn("::warning::", out.getvalue())
        self.assertIn("reconstructed on 2026-11-12&lt;r&gt;", done)
        self.assertIn("<td>&lt;s&gt;</td>", done)
        self.assertNotIn("2026-11-11", done)
        for raw in ("<r>", "<s>", "<d>"):
            self.assertNotIn(raw, done)

    def test_without_a_baseline_the_page_says_so(self):
        done = self.done(self.built_page())
        self.assertIn("isn't recorded yet", done)
        # Today's to-do (psycopg2) plus NumPy, which gained the wheel after the start. newpy also gained it,
        # but had no Python 3.15 Linux wheel at all at the start (it was left out), so it isn't added.
        self.assertIn("<strong>1 of the 2</strong>", done)

    def test_gains_since(self):
        changes = [
            {"date": "2026-11-10", "gained": [{"name": "a", "target": "L", "from": "source", "to": "wheel"}]},
            {"date": "2026-11-11", "gained": [{"name": "b", "target": "L", "from": "missing", "to": "wheel"},
                                              {"name": "c", "target": "other", "from": "source", "to": "wheel"}]},
        ]
        # The start night's own changes are already in its scan; only later nights and this label count.
        self.assertEqual(set(build_campaigns.gains_since(changes, "L", "2026-11-10")), {"b"})
        self.assertEqual(set(build_campaigns.gains_since(changes, "L", "2026-11-09")), {"a", "b"})

    def test_record_baselines_writes_each_campaign_once(self):
        self.recordable()
        self.assertEqual(self.record(), ["musl-aarch64"])
        path = self.root / "campaigns" / "musl-aarch64.json"
        baseline = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(
            {k: baseline[k] for k in ("campaign", "target", "top", "start", "recorded")},
            {"campaign": "musl-aarch64", "target": "3.15 musl-aarch64", "top": 4, "start": "2026-11-10",
             "recorded": "2026-11-11"},
        )
        # psycopg2 is to do today; NumPy gained the wheel after the 10 Nov start (its 9 Nov gain is before
        # it). newpy gained it too but was left out at the start; outside-top is rank 6.
        self.assertEqual(
            baseline["packages"],
            [{"name": "NumPy", "rank": 1, "status": "source"}, {"name": "psycopg2", "rank": 2, "status": "source"}],
        )
        # Never rewritten, even when the scan changes.
        before = path.read_text(encoding="utf-8")
        self.scan["packages"][1]["results"][3] = "wheel"
        self.write_inputs()
        self.assertEqual(self.record(), [])
        self.assertEqual(path.read_text(encoding="utf-8"), before)
        # The page build picks it up from next to coverage.json, and says it was reconstructed after the start.
        self.write_inputs()
        build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site)
        done = self.done((self.site / "campaigns" / "musl-aarch64" / "index.html").read_text(encoding="utf-8"))
        self.assertIn("was reconstructed on 2026-11-11", done)
        self.assertIn("<strong>2 of the 2</strong> packages on the to-do list at the start (2026-11-10) now have", done)

    def test_recorder_uses_the_campaign_python(self):
        self.recordable('python = "3.13"\n')
        self.assertEqual(self.record(), ["musl-aarch64"])
        baseline = json.loads((self.root / "campaigns" / "musl-aarch64.json").read_text(encoding="utf-8"))
        self.assertEqual(baseline["target"], "3.13 musl-aarch64")
        # On 3.13 musl-aarch64, NumPy and psycopg2 lack the wheel and have one on 3.13 linux-x86_64.
        self.assertEqual([p["name"] for p in baseline["packages"]], ["NumPy", "psycopg2"])

    def test_recorder_waits_for_the_start(self):
        self.recordable()
        self.config.write_text(self.config.read_text(encoding="utf-8").replace("2026-11-10", "2026-11-12"),
                               encoding="utf-8")
        said = []
        self.assertEqual(self.record(log=said.append), [])
        self.assertFalse((self.root / "campaigns" / "musl-aarch64.json").exists())
        self.assertIn("starts on 2026-11-12, after this scan (2026-11-11)", said[0])
        # The start night itself is fine.
        self.config.write_text(self.config.read_text(encoding="utf-8").replace("2026-11-12", "2026-11-11"),
                               encoding="utf-8")
        self.assertEqual(self.record(), ["musl-aarch64"])

    def test_recorder_skips_a_scan_with_failed_lookups(self):
        # Top 5 includes "failed", whose lookup failed even though its stale results look complete.
        self.scan["packages"][4]["results"] = ["source"] * 6
        self.write_inputs()
        said = []
        self.assertEqual(self.record(log=said.append), [])
        self.assertFalse((self.root / "campaigns" / "musl-aarch64.json").exists())
        self.assertIn("1 of its top 5 couldn't be looked up (failed)", said[0])
        # An "unknown" result on the target counts as a failed lookup too.
        self.recordable()
        self.scan["packages"][1]["results"][3] = "unknown"
        self.write_inputs()
        self.assertEqual(self.record(log=said.append), [])
        self.assertIn("(psycopg2)", said[1])

    def test_cli_records_baselines(self):
        self.recordable()
        out = self.root / "baselines"
        result = subprocess.run(
            [sys.executable, str(Path(build_campaigns.__file__)), "--record-baselines",
             str(self.coverage), str(self.changes), str(self.config), str(out)],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("recorded musl-aarch64 baseline", result.stdout)
        self.assertTrue((out / "musl-aarch64.json").exists())

    def test_ask_upstream_and_how_to_link_and_no_javascript(self):
        page = self.built_page()
        self.assertIn("Pick one package, not a list", page)
        self.assertIn("Never file the same request across many projects at once", page)
        self.assertIn("https://github.com/wheelgap/tracker/blob/main/docs/adding-wheels-upstream.md", page)
        self.assertNotIn("<script", page)
        self.assertIn('href="../../style.css?v=', page)

    def test_appends_campaign_url_to_existing_sitemap(self):
        self.write_inputs()
        build_pages.build(self.coverage, self.site)
        build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site)
        sitemap = (self.site / "sitemap.xml").read_text(encoding="utf-8")
        self.assertIn("https://wheelgap.github.io/tracker/</loc>", sitemap)
        self.assertIn("https://wheelgap.github.io/tracker/p/numpy/</loc>", sitemap)
        self.assertIn("https://wheelgap.github.io/tracker/campaigns/musl-aarch64/</loc>", sitemap)

    def test_cli_writes_the_page(self):
        self.write_inputs()
        result = subprocess.run(
            [sys.executable, str(Path(build_campaigns.__file__)),
             str(self.coverage), str(self.history), str(self.changes),
             str(self.config), str(self.site)],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("1 pages", result.stdout)
        self.assertTrue((self.site / "campaigns" / "musl-aarch64" / "index.html").exists())

    def test_index_lists_every_campaign_with_escaped_titles(self):
        self.config.write_text(CONFIG + """
[[campaign]]
id = "win-arm64"
title = "Windows <ARM> & friends"
platform = "musl-aarch64"
top = 3
start = "2026-11-11"
python = "3.13"
""", encoding="utf-8")
        self.write_inputs()
        self.assertEqual(
            build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site), 2
        )
        index = (self.site / "campaigns" / "index.html").read_text(encoding="utf-8")
        rows = index.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
        first, second = [line for line in rows.splitlines() if "<tr>" in line]
        # Config order, each linked to its own page, with platform, coverage share and to-do count.
        self.assertIn('<a href="musl-aarch64/">musllinux aarch64 wheels for the top 500</a>', first)
        self.assertIn("Alpine ARM64", first)
        self.assertIn("<strong>50%</strong>", first)
        self.assertIn("<td>1</td>", first)  # psycopg2
        self.assertIn('<a href="win-arm64/">Windows &lt;ARM&gt; &amp; friends</a>', second)
        self.assertNotIn("<ARM>", index)
        # Top 3 on 3.13: requests has the wheel, NumPy and psycopg2 don't (1 of 3), both to do.
        self.assertIn("1 of 3", second)
        self.assertIn("<td>2</td>", second)
        self.assertNotIn("<script", index)
        self.assertIn('href="../style.css?v=', index)
        self.assertIn(build_campaigns.CSP, index)
        # Each campaign page links back to the index.
        page = (self.site / "campaigns" / "win-arm64" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<a href="../">Campaigns</a>', page)

    def test_index_is_in_the_sitemap(self):
        self.write_inputs()
        build_pages.build(self.coverage, self.site)
        build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site)
        sitemap = (self.site / "sitemap.xml").read_text(encoding="utf-8")
        self.assertIn("<loc>https://wheelgap.github.io/tracker/campaigns/</loc>", sitemap)

    def test_sitemap_lists_the_repo_checker_once_after_the_campaigns(self):
        self.write_inputs()
        build_pages.build(self.coverage, self.site)
        build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site)
        sitemap = (self.site / "sitemap.xml").read_text(encoding="utf-8")
        locs = re.findall(r"<loc>([^<]*)</loc>", sitemap)
        self.assertEqual(locs[:2], ["https://wheelgap.github.io/tracker/", "https://wheelgap.github.io/tracker/check/"])
        self.assertEqual(len(locs), len(set(locs)))
        self.assertIn("https://wheelgap.github.io/tracker/campaigns/", locs)
        # The URL is a real page in the published site.
        self.assertTrue((Path(__file__).resolve().parents[1] / "site" / "check" / "index.html").exists())

    def test_robots_txt_allows_all_and_names_the_sitemap(self):
        self.write_inputs()
        build_pages.build(self.coverage, self.site)
        robots = (self.site / "robots.txt").read_text(encoding="utf-8")
        self.assertEqual(
            robots.splitlines(),
            ["User-agent: *", "Allow: /", "", "Sitemap: https://wheelgap.github.io/tracker/sitemap.xml"],
        )

    def test_home_page_footer_links_the_campaigns_index(self):
        home = (Path(__file__).resolve().parents[1] / "site" / "index.html").read_text(encoding="utf-8")
        footer = home.split("<footer", 1)[1]
        self.assertIn('<a href="campaigns/">Campaigns</a>', footer)

    def test_sources_are_linked_and_escaped(self):
        self.config.write_text(
            CONFIG + 'sources = ["https://example.com/a?b=1&c=<2>", "https://example.org/"]\n', encoding="utf-8"
        )
        page = self.built_page()
        self.assertIn(
            '<p class="meta">Sources: <a href="https://example.com/a?b=1&amp;c=&lt;2&gt;">example.com/a?b=1&amp;c=&lt;2&gt;</a>'
            ' · <a href="https://example.org/">example.org/</a></p>',
            page,
        )
        for line in ('sources = ["http://example.com/"]', 'sources = "https://example.com/"', "sources = [1]"):
            with self.subTest(line=line):
                self.config.write_text(CONFIG + line + "\n", encoding="utf-8")
                with self.assertRaises(SystemExit):
                    build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site)

    def test_repo_config_has_the_win_arm64_campaign(self):
        root = Path(__file__).resolve().parents[1]
        campaigns = {c["id"]: c for c in build_campaigns.load_campaigns(root / "campaigns.toml")}
        win = campaigns["win-arm64"]
        self.assertEqual((win["platform"], win["top"], win["python"]), ("win-arm64", 500, "3.14"))
        self.assertTrue(win["description"])
        self.assertTrue(win["sources"])
        # Its starting to-do list is recorded, for the same target.
        baseline = build_campaigns.load_baseline(root / "data" / "campaigns" / "win-arm64.json")
        self.assertEqual(baseline["target"], "3.14 win-arm64")
        self.assertEqual(baseline["start"], win["start"])

    def test_repo_config_has_the_free_threaded_campaign(self):
        root = Path(__file__).resolve().parents[1]
        campaigns = {c["id"]: c for c in build_campaigns.load_campaigns(root / "campaigns.toml")}
        ft = campaigns["ft-314-linux"]
        self.assertEqual(
            (ft["platform"], ft["top"], ft["python"], ft["compare"]), ("linux-x86_64", 500, "3.14t", "gil")
        )
        self.assertTrue(ft["description"])

    def test_repo_config_how_to_links_point_at_headings_that_exist(self):
        root = Path(__file__).resolve().parents[1]
        prefix = "https://github.com/wheelgap/tracker/blob/main/"
        anchored = 0
        for campaign in build_campaigns.load_campaigns(root / "campaigns.toml"):
            how_to = campaign.get("how_to", "")
            if not how_to.startswith(prefix):
                continue
            path, _, anchor = how_to.removeprefix(prefix).partition("#")
            with self.subTest(campaign=campaign["id"]):
                text = (root / path).read_text(encoding="utf-8")
                if anchor:
                    anchored += 1
                    # GitHub's heading anchors: lowercase, punctuation dropped, spaces to hyphens.
                    anchors = {
                        re.sub(r"[^a-z0-9_ -]", "", heading.strip().lower()).replace(" ", "-")
                        for heading in re.findall(r"^#+ (.+)$", text, flags=re.M)
                    }
                    self.assertIn(anchor, anchors)
        self.assertGreaterEqual(anchored, 2)  # win-arm64 and ft-314-linux

    def test_rejects_unknown_scan_schema(self):
        self.scan["schema"] = 2
        self.write_inputs()
        with self.assertRaisesRegex(SystemExit, "schema 2.*expected 1"):
            build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site)
        self.assertFalse((self.site / "campaigns").exists())


class MalformedHistoryAndChangesTests(unittest.TestCase):
    """build_campaigns keeps going on a malformed history.json or changes.json (#168).
    Uses CampaignTests' fixture without rerunning its tests."""

    setUp = CampaignTests.setUp
    write_inputs = CampaignTests.write_inputs
    recordable = CampaignTests.recordable

    def build_quietly(self):
        self.write_inputs()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            built = build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site)
        self.assertEqual(built, 1)
        self.assertTrue((self.site / "campaigns" / "musl-aarch64" / "index.html").exists())
        return out.getvalue()

    def test_malformed_history_entries_warn_and_build(self):
        for bad in ([None], [{"date": "2026-11-17", "summary": None}], {"date": "2026-11-17"}):
            with self.subTest(bad=bad):
                self.history_data = bad
                self.assertIn("::warning::", self.build_quietly())

    def test_malformed_changes_warn_and_build(self):
        for bad in ([{"date": "2026-11-17", "gained": None, "lost": []}], [{"date": "2026-11-17"}], {"x": 1}):
            with self.subTest(bad=bad):
                self.changes_data = bad
                self.assertIn("::warning::", self.build_quietly())

    def test_invalid_json_warns_and_builds(self):
        self.write_inputs()
        self.history.write_text("[{", encoding="utf-8")
        self.changes.write_text("[{", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(build_campaigns.build(self.coverage, self.history, self.changes, self.config, self.site), 1)
        self.assertEqual(out.getvalue().count("::warning::"), 2)

    def test_record_baselines_refuses_malformed_changes(self):
        # A baseline is frozen for good, so unlike the page build the recorder doesn't drop what it
        # can't read: it records nothing (scan.yml warns) and the next scan tries again.
        self.recordable()
        out = self.root / "baselines"
        for text in ('[{"date": "2026-11-17", "gained": null, "lost": []}]', "[{", '{"x": 1}'):
            with self.subTest(text=text):
                self.changes.write_text(text, encoding="utf-8")
                with self.assertRaises(update_changes.Malformed):
                    build_campaigns.record_baselines(self.coverage, self.changes, self.config, out, log=lambda m: None)
                self.assertFalse(out.exists())

    def test_record_baselines_ignores_malformed_changes_when_nothing_is_due(self):
        self.recordable()
        out = self.root / "baselines"

        def record():
            return build_campaigns.record_baselines(self.coverage, self.changes, self.config, out)

        self.assertEqual(record(), ["musl-aarch64"])
        self.changes.write_text("[{", encoding="utf-8")
        self.assertEqual(record(), [])

    def test_record_baselines_cli_exits_nonzero_on_malformed_changes(self):
        self.recordable()
        self.changes.write_text("[{", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(Path(build_campaigns.__file__)), "--record-baselines",
             str(self.coverage), str(self.changes), str(self.config), str(self.root / "baselines")],
            capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not recording baselines", result.stderr)
        self.assertFalse((self.root / "baselines").exists())

    def test_read_history_keeps_good_entries_and_targets(self):
        good = {"date": "2026-11-16", "wheelgap": "0.9.0", "packages": 5, "summary": {"L": {"wheel": 4}}}
        self.history.write_text(json.dumps([
            good, None, {"date": "2026-11-17", "summary": {"L": {"wheel": 5}, "M": None}}, {"date": "x", "summary": {}},
        ]), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            got = update_history.read_history(self.history)
        self.assertEqual(got, [good, {"date": "2026-11-17", "summary": {"L": {"wheel": 5}}}])
        self.assertIn("::warning::", out.getvalue())

    def test_read_history_valid_file_unchanged_and_quiet(self):
        self.write_inputs()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(update_history.read_history(self.history), self.history_data)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(update_history.read_history(self.root / "missing.json"), [])


if __name__ == "__main__":
    unittest.main()
