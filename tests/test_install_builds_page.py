"""Offline tests for the Install-time builds page (build_install_builds.py), from a small coverage file."""

import json
import re
import tempfile
import unittest
from pathlib import Path

from scripts import build_install_builds as page_mod
from table_checks import check_tables

TARGETS = [
    {"label": "3.14 linux-x86_64", "python": "3.14", "platform": "linux-x86_64", "glibc": "2.36", "musl": "1.2", "macos": "14.0"},
    {"label": "3.14 musl-x86_64", "python": "3.14", "platform": "musl-x86_64", "glibc": "2.36", "musl": "1.2", "macos": "14.0"},
    {"label": "3.14 pyodide", "python": "3.14", "platform": "pyodide", "glibc": "2.36", "musl": "1.2", "macos": "14.0"},
]  # fmt: skip


def coverage(*packages):
    return {
        "generated": "2026-12-01T21:18:52+00:00",
        "wheelgap": "0.16.0",
        "targets": TARGETS,
        "packages": [
            {"rank": rank, "name": name, "version": "1.0", "downloads": downloads, "results": results}
            for rank, name, downloads, results in packages
        ],
    }


DATA = coverage(
    (1, "haswheels", 900, ["wheel", "wheel", "wheel"]),
    (2, "alpineonly", 800, ["wheel", "source", "missing"]),
    (3, "everywhere", 700, ["source", "source", "missing"]),
    (4, "<b>odd</b>", None, ["source", "wheel", "missing"]),
    (5, "nowhere", 600, ["missing", "missing", "missing"]),
)


class InstallBuildsPage(unittest.TestCase):
    def test_counts_only_source_builds(self):
        self.assertEqual(
            page_mod.counts(DATA), {"3.14 linux-x86_64": 2, "3.14 musl-x86_64": 2, "3.14 pyodide": 0}
        )
        self.assertEqual([p["name"] for p in page_mod.building(DATA, "3.14 linux-x86_64")], ["everywhere", "<b>odd</b>"])

    def test_page_says_the_numbers_and_escapes_names(self):
        out = page_mod.page(DATA, {"everywhere"})
        self.assertIn(
            "Of PyPI&#x27;s 5 most downloaded packages, 2 do that on Python 3.14 on Linux x86_64 and 2 on Python "
            "3.14 on Alpine x86_64.</p>",
            out,
        )
        self.assertIn('<a href="../../p/everywhere/">everywhere</a>', out)
        self.assertIn("&lt;b&gt;odd&lt;/b&gt;", out)
        self.assertNotIn("<b>odd</b>", out)
        # Pyodide can't build from source, so it's neither a row nor counted in "Builds on".
        self.assertNotIn("pyodide", out.split('id="by-platform"', 1)[1].lower().split("what this counts")[0])
        self.assertIn("<td>2 of 2</td>", out)
        self.assertIn("glibc 2.36, musl 1.2, macOS 14.0", out)
        self.assertEqual(len(check_tables(out)), 2)

    def test_build_writes_the_page_and_the_sitemap(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            (site / "sitemap.xml").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n</urlset>\n',
                encoding="utf-8",
            )
            src = site / "coverage.json"
            src.write_text(json.dumps(DATA), encoding="utf-8")
            path = page_mod.build(src, site)
            self.assertEqual(path, site / "platforms" / "install-builds" / "index.html")
            self.assertIn(page_mod.URL, (site / "sitemap.xml").read_text(encoding="utf-8"))
            self.assertTrue(re.search(r"<title>Install-time builds", path.read_text(encoding="utf-8")))

    def test_the_platforms_index_links_it_once_built(self):
        from scripts import build_platform_pages

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.assertNotIn("install-builds/", build_platform_pages._history_link(out))
            (out / "install-builds").mkdir()
            (out / "install-builds" / "index.html").write_text("", encoding="utf-8")
            self.assertIn('<a href="install-builds/">Install-time builds</a>', build_platform_pages._history_link(out))

    def test_check_refuses_other_shapes(self):
        self.assertEqual(page_mod.check([]), ["not a JSON object"])
        bad = coverage((1, "x", 1, ["wheel"]))
        self.assertIn("x: results don't match the targets", page_mod.check(bad))
        no_main = dict(DATA, targets=TARGETS[1:], packages=[])
        self.assertIn("no 3.14 linux-x86_64 target", page_mod.check(no_main))
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "coverage.json"
            src.write_text("[]", encoding="utf-8")
            with self.assertRaises(SystemExit):
                page_mod.build(src, Path(tmp))


if __name__ == "__main__":
    unittest.main()
