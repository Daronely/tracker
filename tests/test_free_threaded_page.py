"""Offline tests for the free-threaded page (build_free_threaded.py) and its links, and the committed seed data.
Standard library only."""

import json
import re
import tempfile
import unittest
from pathlib import Path

from scripts import (
    build_free_threaded,
    build_platform_history,
    build_platform_pages,
    build_upstream_fixes,
    build_windows_arm,
)
from table_checks import check_tables

ROOT = Path(__file__).resolve().parent.parent
SHA = "0123456789abcdef0123456789abcdef01234567"


def record(name="pkg", change="diff", **extra):
    base = {
        "rank": 3, "name": name, "version": "1.0", "repo": "owner/repo", "repo_url": "https://github.com/owner/repo",
        "sha": SHA, "default_branch": "main", "archived": False, "pushed_at": None, "subdir": ".",
        "builder": "cibuildwheel", "builder_version": "v3.2.1", "needs_builder": None, "workflow": "pyproject.toml",
        "workflow_url": f"https://github.com/owner/repo/blob/{SHA}/pyproject.toml", "job": "build_wheels",
        "change": change, "summary": "remove `*t-*` from the cibuildwheel skip setting (pyproject.toml)",
        "notes": [], "diff": '--- a/pyproject.toml\n+++ b/pyproject.toml\n@@ -1 +1 @@\n-skip = "*t-*"\n+skip = ""\n'
        if change == "diff" else None, "evidence": [], "related": [],
    }  # fmt: skip
    base.update(extra)
    return build_upstream_fixes.add_lab(base, {}, "freethreaded")


def data(*records):
    return {"schema": 1, "target": "freethreaded", "generated": "2026-11-28T20:00:00+00:00", "fetched": None,
            "top": len(records), "candidates": 253, "method": "m", "packages": list(records)}  # fmt: skip


def lab(gil):
    return build_upstream_fixes.lab_results({"results": [{
        "name": "pkg", "version": "1.0", "target": "3.14t linux-x86_64", "outcome": "built", "seconds": 30,
        "wheel": "cp314-cp314t-linux_x86_64", "extensions": 2, "import": "ok", "gil": gil,
        "gil_module": "pkg._speedups" if gil == "re-enabled" else None, "reason": None, "date": "2026-11-20",
        "log": "https://github.com/wheelgap/tracker/actions/runs/1",
    }]}, build_upstream_fixes.FT_LAB_TARGETS)  # fmt: skip


class PageTests(unittest.TestCase):
    def test_statuses_and_wording_follow_the_lab(self):
        text = build_free_threaded.page(data(record()), lab("re-enabled"), {"pkg"})
        self.assertIn("ready, GIL turns on", text)
        self.assertIn("Linux x86-64: builds in 30 s, but importing it turns the GIL back on", text)
        self.assertIn("Windows ARM64: no result yet", text)
        ok = build_free_threaded.page(data(record()), lab("kept-off"), {"pkg"})
        self.assertIn('<span class="status s-wheel">ready</span>', ok)
        self.assertIn("GIL stays off", ok)
        self.assertIn("Building isn't the hard part", ok)
        self.assertIn("Py_MOD_GIL_NOT_USED", ok)
        self.assertNotIn("<script", ok)
        self.assertNotIn("Proof on 3.14t", ok)  # no proofs, no column
        check_tables(ok)

    def test_only_free_threaded_proofs_show(self):
        proof = {
            "key": "freethreaded:owner/repo@" + SHA, "target": "freethreaded", "repo": "owner/repo", "pr": None,
            "sha": SHA, "dir": ".", "run_id": 9, "run_url": "https://github.com/wheelgap/tracker/actions/runs/9",
            "date": "2026-11-29T10:00:00Z", "outcome": "built", "cp314t_wheels": 1, "tests_ran": True,
            "tests_passed": True, "seconds": 60, "cibuildwheel": "4.3.5",
            "tests_summary": "=== 12 passed in 1.00s ===", "note": None, "harness": 2, "workflow_job": "w.yml:b",
            "workflow_env_applied": [], "skipped_env": [], "workflow_note": None, "import_check": "ok",
            "gil_enabled_after_import": True, "gil_module": "pkg._speedups", "extensions_total": 2,
            "extensions_checked": 2,
        }  # fmt: skip
        windows = {**proof, "key": "owner/repo@" + SHA, "target": "win_arm64", "arm64_wheels": 1}
        for k in ("cp314t_wheels", "import_check", "gil_enabled_after_import", "gil_module", "extensions_total",
                  "extensions_checked"):
            del windows[k]
        self.assertEqual(__import__("scripts.record_proofs").record_proofs.check(
            {"schema": 1, "proofs": [proof, windows]}), [])  # fmt: skip
        text = build_free_threaded.page(data(record()), {}, set(), [proof, windows])
        self.assertIn("default branch at 0123456: builds for 3.14t, its own tests pass (12 passed), but importing "
                      "it turns the GIL back on (module pkg._speedups)", text)  # fmt: skip
        self.assertEqual(text.count("default branch at 0123456"), 1)
        self.assertEqual(build_windows_arm.proofs_for(record(), [proof]), [])  # the Windows page doesn't show it
        self.assertEqual(build_windows_arm.verified_prs([record()], [proof | {"pr": 5}]), (0, 0))

    def test_a_maturin_proof(self):
        proof = {
            "key": "freethreaded:owner/repo@" + SHA, "target": "freethreaded", "repo": "owner/repo", "pr": None,
            "sha": SHA, "dir": ".", "run_id": 9, "run_url": "https://github.com/wheelgap/tracker/actions/runs/9",
            "date": "2026-11-29T10:00:00Z", "outcome": "built", "cp314t_wheels": 1, "tests_ran": False,
            "tests_passed": False, "seconds": 60, "builder": "maturin", "maturin": "1.16.0", "rustc": "1.99.0",
            "tests_note": "maturin projects' tests aren't run", "workflow_args_applied": ["--release"],
            "skipped_args": ["--compatibility"], "workflow_inputs_unused": ["before-script-linux", "manylinux"],
            "tests_summary": None, "note": None, "harness": 2, "workflow_job": "w.yml:linux",
            "workflow_env_applied": ["RUSTFLAGS"], "skipped_env": [], "workflow_note": None, "import_check": "ok",
            "gil_enabled_after_import": False, "gil_module": None, "extensions_total": 1, "extensions_checked": 1,
        }  # fmt: skip
        self.assertEqual(__import__("scripts.record_proofs").record_proofs.check({"schema": 1, "proofs": [proof]}), [])
        text = build_free_threaded.page(data(record()), {}, set(), [proof])
        self.assertIn("default branch at 0123456: builds for 3.14t with maturin (tests not run for maturin "
                      "projects), and importing it keeps the GIL off", text)  # fmt: skip
        self.assertIn("built with maturin on the ubuntu-24.04 runner, not in the project's manylinux container", text)
        failed = {**proof, "outcome": "failed", "cp314t_wheels": 0, "import_check": None,
                  "gil_enabled_after_import": None, "extensions_total": None, "extensions_checked": None}  # fmt: skip
        self.assertEqual(build_free_threaded.proof_words(failed),
                         "didn't build with its maturin settings alone, before-script-linux not run")  # fmt: skip
        self.assertEqual(build_free_threaded.gil_off_prs([record()], [proof | {"pr": 5}])[0], 0)  # not a linked PR
        check_tables(text)

    def test_hostile_values_are_escaped(self):
        bad = record(summary="<img src=x onerror=alert(1)>", notes=["<b>x</b>"])
        text = build_free_threaded.page(data(bad), {}, set())
        self.assertNotIn("<img src=x", text)
        self.assertIn("&lt;img src=x", text)

    def test_the_wrong_file_stops_the_page(self):
        with tempfile.TemporaryDirectory() as temp:
            site = Path(temp)
            windows = site / "w.json"
            windows.write_text((ROOT / "data" / "upstream-fixes.json").read_text(encoding="utf-8"), encoding="utf-8")
            with self.assertRaises(SystemExit):
                build_free_threaded.build(windows, ROOT / "data/builds.json", ROOT / "data/coverage.json", site)
            with self.assertRaises(SystemExit):
                build_windows_arm.build(ROOT / "data/upstream-fixes-freethreaded.json", ROOT / "data/builds.json",
                                        ROOT / "data/coverage.json", site)  # fmt: skip

    def test_linked_from_the_platform_pages_once_it_exists(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            self.assertNotIn("free-threaded/", build_platform_pages._history_link(out))
            (out / "free-threaded").mkdir()
            (out / "free-threaded" / "index.html").write_text("x")
            self.assertIn('<a href="free-threaded/">', build_platform_pages._history_link(out))
        timeline = json.loads((ROOT / "data" / "timeline.json").read_text(encoding="utf-8"))
        self.assertIn("platforms/free-threaded/", build_platform_history.page(timeline, set(), 5000, free_threaded=True))
        self.assertNotIn("platforms/free-threaded/", build_platform_history.page(timeline, set(), 5000))
        win = json.loads((ROOT / "data" / "upstream-fixes.json").read_text(encoding="utf-8"))
        self.assertIn("platforms/free-threaded/", build_windows_arm.page(win, {}, set(), free_threaded=True))
        self.assertNotIn("platforms/free-threaded/", build_windows_arm.page(win, {}, set()))

    def test_breadcrumbs_name_each_page_by_its_short_name(self):
        # Platforms › the page's own short name (the same constant as its link preview card's, and the start of its
        # title), never its URL slug.
        def crumb(name):
            return ('<nav class="crumbs" aria-label="Breadcrumb"><a href="../">Platforms</a> <span aria-hidden="true">›</span> '
                    f'<span aria-current="page">{name}</span></nav>')

        timeline = json.loads((ROOT / "data" / "timeline.json").read_text(encoding="utf-8"))
        win = json.loads((ROOT / "data" / "upstream-fixes.json").read_text(encoding="utf-8"))
        pages = [
            (build_free_threaded, build_free_threaded.page(data(record()), {}, {"pkg"}), "Free-threaded Python"),
            (build_windows_arm, build_windows_arm.page(win, {}, set()), "Windows on ARM"),
            (build_platform_history, build_platform_history.page(timeline, set(), 5000), "Platform history"),
        ]
        for module, page, name in pages:
            with self.subTest(name):
                self.assertEqual(module.NAME, name)
                self.assertIn(crumb(name), page)
                self.assertNotRegex(page, r'aria-current="page">(free-threaded|windows-arm|history)<')
        self.assertTrue(build_free_threaded.TITLE.startswith(f"{build_free_threaded.NAME}: "))
        self.assertTrue(build_windows_arm.TITLE.startswith(f"{build_windows_arm.NAME}: "))


class CommittedTests(unittest.TestCase):
    def test_committed_file_passes_and_renders(self):
        path = ROOT / "data" / "upstream-fixes-freethreaded.json"
        committed = build_upstream_fixes.read_json(path)
        self.assertEqual(build_upstream_fixes.check(committed), [])
        self.assertEqual(committed["target"], "freethreaded")
        self.assertEqual(build_upstream_fixes.check_file(path, path, "freethreaded"), 0)
        self.assertEqual(build_upstream_fixes.check_file(path, ROOT / "data/upstream-fixes.json", "freethreaded"), 1)
        self.assertEqual(build_upstream_fixes.check_file(path), 1)  # it isn't the Windows on ARM file
        with tempfile.TemporaryDirectory() as temp:
            site = Path(temp)
            (site / "sitemap.xml").write_text('<?xml version="1.0"?><urlset></urlset>', encoding="utf-8")
            page = build_free_threaded.build(path, ROOT / "data/builds.json", ROOT / "data/coverage.json", site,
                                             ROOT / "data/upstream-proofs.json")  # fmt: skip
            text = page.read_text(encoding="utf-8")
            self.assertIn(build_free_threaded.TITLE, text)
            check_tables(text)

    def test_every_committed_diff_is_one_literal_edit(self):
        committed = json.loads((ROOT / "data" / "upstream-fixes-freethreaded.json").read_text(encoding="utf-8"))
        for p in committed["packages"]:
            if p["diff"] is None:
                continue
            with self.subTest(p["name"]):
                body = [line for line in p["diff"].split("\n") if line[:1] in "+-" and line[:3] not in ("+++", "---")]
                self.assertLessEqual(len(body), 4)
                self.assertTrue(any(re.search(r"t-\*|cp3\?\?t|3\.14t", line) for line in body), body)

    def test_publish_builds_it_first(self):
        for name in (".github/workflows/scan.yml", "README.md"):
            with self.subTest(name):
                text = (ROOT / name).read_text(encoding="utf-8")
                made = text.index("python3 scripts/build_free_threaded.py data/upstream-fixes-freethreaded.json")
                for later in ("python3 scripts/build_windows_arm.py ", "python3 scripts/build_platform_history.py ",
                              "python3 scripts/build_platform_pages.py "):  # fmt: skip
                    self.assertLess(made, text.index(later))
        self.assertIn("::warning::build_free_threaded failed", (ROOT / ".github/workflows/scan.yml").read_text())

    def test_weekly_workflow_commits_each_file_after_its_own_check(self):
        workflow = (ROOT / ".github/workflows/upstream-fixes.yml").read_text(encoding="utf-8")
        self.assertIn("python3 scripts/build_upstream_fixes.py --target freethreaded check "
                      "fixes/upstream-fixes-freethreaded.json --against data/upstream-fixes-freethreaded.json", workflow)  # fmt: skip
        self.assertIn("git add data/upstream-fixes-freethreaded.json\n", workflow)
        self.assertIn("max-parallel: 1", workflow)
        self.assertEqual(workflow.count("github.token"), 1)


if __name__ == "__main__":
    unittest.main()


class ProofsSectionTests(unittest.TestCase):
    def test_the_how_link_lands_on_an_open_section(self):
        # The verified note's "(how)" link points at #proofs; with no script on the page it must not be a closed fold.
        proof = {"repo": "owner/repo", "pr": 1}
        page = build_free_threaded.page(data(record()), {}, {"pkg"}, [proof])
        self.assertIn('<section aria-labelledby="proofs"><h2 id="proofs">How a proof is run</h2>', page)
        self.assertNotIn('<details class="fold" id="proofs">', page)
        self.assertEqual(page.count('id="proofs"'), 1)

