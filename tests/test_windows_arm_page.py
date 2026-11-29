"""Offline tests for the Windows on ARM fixes page (build_windows_arm.py) and the standard-library parts of
build_upstream_fixes.py: picking the repo, fetching with a fake opener, lab evidence and status, and the file check
the weekly workflow's commit job runs. No network, no PyYAML (test_upstream_fixes.py covers the analysis)."""

import html
import io
import json
import re
import tempfile
import unittest
import urllib.error
from pathlib import Path

from scripts import build_campaigns, build_platform_history, build_platform_pages, build_upstream_fixes as fixes
from scripts import build_windows_arm
from table_checks import check_tables

ROOT = Path(__file__).resolve().parent.parent
SHA = "0123456789abcdef0123456789abcdef01234567"
DIFF = (
    "--- a/.github/workflows/w.yml\n+++ b/.github/workflows/w.yml\n@@ -1,3 +1,4 @@\n"
    "         os:\n           - windows-latest\n+          - windows-11-arm\n           - macos-14\n"
)


def record(name="pkg", rank=5, change="diff", **extra):
    base = {
        "rank": rank, "name": name, "version": "1.0", "repo": "owner/repo", "repo_url": "https://github.com/owner/repo",
        "sha": SHA, "default_branch": "main", "archived": False, "builder": "cibuildwheel", "builder_version": "v3.2.1",
        "needs_builder": None, "workflow": ".github/workflows/w.yml",
        "workflow_url": f"https://github.com/owner/repo/blob/{SHA}/.github/workflows/w.yml", "job": "build",
        "change": change, "summary": "add windows-11-arm to matrix.os of job `build`", "notes": [],
        "diff": DIFF if change == "diff" else None, "evidence": [], "related": [],
    }  # fmt: skip
    base.update(extra)
    return fixes.add_lab(base, {})


def data(*records):
    return {
        "schema": 1, "generated": "2026-11-28T18:00:00+00:00", "fetched": "2026-11-28T17:00:00+00:00",
        "timeline_generated": "2026-11-28T15:37:56+00:00", "builds_updated": "2026-11-22", "top": len(records),
        "candidates": 310, "method": "m", "sources": fixes.SOURCES, "statuses": fixes.STATUSES,
        "counts": fixes.counts(list(records)), "packages": list(records),
    }  # fmt: skip


def lab_result(name, outcome="built", imported="ok", target="3.14 win-arm64", version="1.0", extensions=2, **extra):
    return {"name": name, "version": version, "target": target, "outcome": outcome, "import": imported,
            "extensions": extensions, "seconds": 40, "wheel": "cp314-cp314-win_arm64", "reason": None,
            "date": "2026-11-22", "log": "https://github.com/wheelgap/tracker/actions/runs/1", **extra}  # fmt: skip


class StatusTests(unittest.TestCase):
    def test_status_from_the_lab(self):
        lab = fixes.lab_results({"results": [
            lab_result("Works"),
            lab_result("fails", outcome="failed", imported=None, reason="needs OpenSSL"),
            lab_result("pure", extensions=0, wheel="py3-none-any"),
            lab_result("other", target="3.14 linux-x86_64"),
        ]})  # fmt: skip
        self.assertEqual(set(lab), {"works", "fails", "pure"})
        status = {name: fixes.final_status("diff", fixes.lab_summary(lab.get(name, {}).get("3.14 win-arm64")))
                  for name in ("works", "fails", "pure", "none")}  # fmt: skip
        self.assertEqual(status, {"works": "ready", "fails": "lab-failed", "pure": "ready-untested",
                                  "none": "ready-untested"})  # fmt: skip
        self.assertEqual(fixes.final_status("manual", fixes.lab_summary(lab["works"]["3.14 win-arm64"])), "manual")
        # An open pull request upstream wins over a diff: a new one would duplicate it. An issue doesn't.
        pr = {"kind": "pull request", "state": "open", "url": "https://github.com/o/r/pull/1", "title": "t"}
        issue = {**pr, "kind": "issue"}
        works = fixes.lab_summary(lab["works"]["3.14 win-arm64"])
        self.assertEqual(fixes.final_status("diff", works, [pr]), "proposed")
        self.assertEqual(fixes.final_status("diff", works, [issue]), "ready")
        self.assertEqual(fixes.final_status("diff", works, [{**pr, "state": "closed"}]), "ready")
        self.assertEqual(fixes.final_status("done-upstream", None, [pr]), "done-upstream")
        self.assertIn("needs OpenSSL", fixes.lab_summary(lab["fails"]["3.14 win-arm64"])["verdict"])

    def test_the_newest_lab_version_wins(self):
        lab = fixes.lab_results(
            {"results": [lab_result("a", version="1.10"), lab_result("a", version="1.9", outcome="failed")]}
        )
        self.assertEqual(lab["a"]["3.14 win-arm64"]["version"], "1.10")

    def test_vendor_block_from_pypi_data(self):
        self.assertIsNone(fixes.vendor_block({"license": "MIT"}))
        self.assertIn("CUDA 12", fixes.vendor_block({"cuda13": {"name": "a", "version": "1", "win_arm64": True}}))
        self.assertIn("only NVIDIA can", fixes.vendor_block({"classifiers": "License :: Other/Proprietary License",
                                                             "author": "NVIDIA"}))  # fmt: skip


class RepoTests(unittest.TestCase):
    def test_only_an_unambiguous_github_repo(self):
        pick = fixes.pick_repo
        self.assertEqual(
            pick({"project_urls": {"Source": "https://github.com/a/b", "Homepage": "https://b.org"}})[0], "a/b"
        )
        self.assertEqual(
            pick(
                {
                    "project_urls": {
                        "Repository": "https://github.com/a/b.git",
                        "Code": "https://github.com/A/B/tree/main/python",
                    }
                }
            )[0],
            "a/b",
        )
        self.assertIsNone(
            pick({"project_urls": {"Source": "https://github.com/a/b", "Homepage": "https://github.com/a/c"}})[0]
        )
        self.assertIsNone(pick({"project_urls": {"Documentation": "https://github.com/a/b"}})[0])  # not a source label
        self.assertIsNone(
            pick({"project_urls": {"Funding": "https://github.com/sponsors/a", "Source": "https://gitlab.com/a/b"}})[0]
        )
        self.assertEqual(pick({"home_page": "https://github.com/a/b", "project_urls": None})[0], "a/b")
        self.assertIsNone(pick({"project_urls": {"Source": "https://github.com/sponsors/x"}})[0])

    def test_candidates_come_from_the_timeline(self):
        timeline = {"one_config_away": {"win_arm64": [{"name": "b", "rank": 2, "latest_version": "1"},
                                                      {"name": "a", "rank": 1, "latest_version": "2"},
                                                      {"name": "../x", "rank": 3, "latest_version": "1"}]}}  # fmt: skip
        self.assertEqual(fixes.candidates(timeline, 5), [{"rank": 1, "name": "a", "version": "2"},
                                                         {"rank": 2, "name": "b", "version": "1"}])  # fmt: skip
        with self.assertRaises(SystemExit):
            fixes.candidates({}, 5)

    def test_extra_paths_are_literal_and_inside_the_repo(self):
        texts = ["package-dir: python\n  config-file: '{package}/cibuildwheel.toml'\nCIBW_CONFIG_FILE=../etc/passwd"]
        self.assertEqual(fixes.extra_paths(texts), ["python/pyproject.toml", "cibuildwheel.toml"])


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FetchTests(unittest.TestCase):
    def test_fetch_one_with_a_fake_opener(self):
        calls = []
        workflow = "on: [push]\njobs: {}\n"
        answers = {
            "https://pypi.org/pypi/pkg/1.0/json": json.dumps({"info": {"project_urls": {"Source": "https://github.com/o/r"}}}),
            "https://api.github.com/repos/o/r": json.dumps({"full_name": "o/r", "default_branch": "main", "archived": False}),
            "https://api.github.com/repos/o/r/commits/main": SHA,
            f"https://api.github.com/repos/o/r/contents/.github/workflows?ref={SHA}": json.dumps(
                [{"type": "file", "path": ".github/workflows/w.yml", "size": 20},
                 {"type": "file", "path": ".github/workflows/../../x.yml", "size": 20}]),  # fmt: skip
            f"https://raw.githubusercontent.com/o/r/{SHA}/.github/workflows/w.yml": workflow,
            "search": json.dumps({"items": [
                {"title": "Windows ARM64 wheels", "html_url": "https://github.com/o/r/issues/3", "state": "open", "number": 3},
                {"title": "Linux aarch64 crash", "html_url": "https://github.com/o/r/issues/4", "state": "open", "number": 4},
                {"title": "Add win_arm64", "html_url": "https://evil.example/o/r/pull/5", "state": "open", "number": 5},
            ]}),
        }  # fmt: skip

        def opener(request, timeout):
            url = request.full_url
            calls.append((url, request.get_header("Authorization")))
            key = "search" if "/search/issues" in url else url
            if key not in answers:
                raise urllib.error.HTTPError(url, 404, "not found", {}, None)
            return FakeResponse(answers[key].encode())

        with tempfile.TemporaryDirectory() as temp:
            fetcher = fixes.Fetcher(Path(temp), "tok", opener=opener, sleep=lambda s: None)
            bundle = fixes.fetch_one(fetcher, {"name": "pkg", "rank": 1, "version": "1.0"}, pytorch=set())
            self.assertIsNone(bundle["error"])
            self.assertEqual(bundle["repo"]["sha"], SHA)
            self.assertEqual(list(bundle["files"]), [".github/workflows/w.yml"])  # the ../ path isn't fetched
            self.assertEqual(sorted(bundle["absent"]), ["cibuildwheel.toml", "pyproject.toml"])
            self.assertEqual([r["number"] for r in bundle["related"]], [3])
            # The token goes to api.github.com only.
            for url, auth in calls:
                self.assertEqual(auth is not None, url.startswith("https://api.github.com/"), url)
            # A second run comes from the cache.
            count = len(calls)
            fixes.fetch_one(fetcher, {"name": "pkg", "rank": 1, "version": "1.0"}, pytorch=set())
            self.assertEqual(len(calls), count)

    def test_an_archived_repo_that_moved_is_followed(self):
        meta = {"full_name": "g/old", "default_branch": "main", "archived": True,
                "description": "This library has moved to https://github.com/g/mono/tree/main/packages/pkg"}  # fmt: skip
        answers = {
            "https://pypi.org/pypi/pkg/1.0/json": json.dumps({"info": {"project_urls": {"Homepage": "https://github.com/g/old"}}}),
            "https://api.github.com/repos/g/old": json.dumps(meta),
            "https://api.github.com/repos/g/mono": json.dumps({"full_name": "g/mono", "default_branch": "main"}),
            "https://api.github.com/repos/g/mono/commits/main": SHA,
        }  # fmt: skip

        def opener(request, timeout):
            if request.full_url not in answers:
                raise urllib.error.HTTPError(request.full_url, 404, "not found", {}, None)
            return FakeResponse(answers[request.full_url].encode())

        with tempfile.TemporaryDirectory() as temp:
            bundle = fixes.fetch_one(fixes.Fetcher(Path(temp), None, opener=opener),
                                     {"name": "pkg", "rank": 1, "version": "1.0"}, search=False, pytorch=set())  # fmt: skip
        self.assertEqual(bundle["repo"]["full_name"], "g/mono")
        self.assertEqual(bundle["repo"]["subdir"], "packages/pkg")
        self.assertEqual(bundle["moved"]["from"], "g/old")
        self.assertIn("packages/pkg/pyproject.toml", bundle["absent"])

    def test_download_label_counts(self):
        info = {
            "project_urls": {"Download": "https://github.com/tensorflow/tensorflow/tags", "Homepage": "https://x.org"}
        }
        self.assertEqual(fixes.pick_repo(info)[0], "tensorflow/tensorflow")


class CheckTests(unittest.TestCase):
    def test_a_good_file_passes(self):
        self.assertEqual(fixes.check(data(record(), record("other", change="manual"))), [])

    def test_bad_files_fail(self):
        cases = {
            "a diff without change diff": record(change="manual", diff=DIFF),
            "a link off GitHub": record(repo_url="javascript:alert(1)"),
            "an evidence link off GitHub": record(evidence=[{"url": "https://evil.example/x", "text": "x"}]),
            "a bad name": record(name="../x"),
            "a bad sha": record(sha="HEAD"),
            "a related title that isn't text": record(related=[{"url": "https://github.com/o/r/issues/1", "title": 5}]),
            "evidence text that isn't text": record(evidence=[{"url": "https://github.com/o/r", "text": ["x"]}]),
            "a summary over lines": record(summary="a\nb"),
        }
        for why, bad in cases.items():
            with self.subTest(why):
                self.assertNotEqual(fixes.check(data(bad)), [])
        self.assertNotEqual(fixes.check({"schema": 2}), [])
        unknown = data(record())
        unknown["packages"][0]["status"] = "great"
        self.assertNotEqual(fixes.check(unknown), [])

    def test_against_refuses_many_unchecked_or_a_big_drop(self):
        good = data(*[record(f"p{i}") for i in range(10)])
        self.assertEqual(fixes.check_against(good, good), [])
        self.assertEqual(fixes.check_against(good, None), [])  # the first commit
        unchecked = data(*[record(f"p{i}", change="not-checked") for i in range(10)])
        self.assertTrue(fixes.check_against(unchecked, good))
        shrunk = data(*[record(f"p{i}") for i in range(5)])
        self.assertTrue(fixes.check_against(shrunk, good))
        norepo = data(*[record(f"p{i}", change="not-linked", repo=None, repo_url=None) for i in range(10)])
        self.assertTrue(fixes.check_against(norepo, good))


class PageTests(unittest.TestCase):
    def site(self, temp):
        site = Path(temp)
        (site / "sitemap.xml").write_text(
            '<?xml version="1.0"?><urlset><url><loc>https://wheelgap.github.io/tracker/</loc></url></urlset>',
            encoding="utf-8",
        )
        return site

    def build(self, payload, builds=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        site = self.site(temp.name)
        fixes_path = site / "fixes.json"
        fixes_path.write_text(json.dumps(payload), encoding="utf-8")
        builds_path = site / "builds.json"
        builds_path.write_text(json.dumps(builds or {"results": []}), encoding="utf-8")
        coverage = site / "coverage.json"
        coverage.write_text(json.dumps({"packages": [{"name": "pkg"}]}), encoding="utf-8")
        path = build_windows_arm.build(fixes_path, builds_path, coverage, site)
        return site, path.read_text(encoding="utf-8")

    def test_page_shell_and_no_external_resources(self):
        site, page = self.build(data(record(), record("other", rank=9, change="manual")))
        self.assertIn("<title>Windows on ARM: where the top Python packages stand</title>", page)
        self.assertIn(f'http-equiv="Content-Security-Policy" content="{html.escape(build_campaigns.CSP)}"', page)
        self.assertIn('<link rel="canonical" href="https://wheelgap.github.io/tracker/platforms/windows-arm/">', page)
        self.assertIn('<a href="/tracker/platforms/" aria-current="true">Platforms</a>', page)
        self.assertNotIn("<script", page)
        for tag in re.findall(r"<(?:link|script|img|source|use|image)\b[^>]*>", page):
            if 'rel="canonical"' not in tag:
                self.assertNotRegex(tag, r'(?:href|src)="(?:https?:)?//', tag)
        check_tables(page)
        self.assertEqual((site / "sitemap.xml").read_text(encoding="utf-8").count("platforms/windows-arm/<"), 1)
        self.assertIn('<a href="../../p/pkg/">pkg</a>', page)  # in the scan: linked
        self.assertNotIn('href="../../p/other/"', page)
        self.assertIn('<details><summary>The diff (1 line added)</summary><pre class="diff"><code>', page)
        self.assertIn('<span class="d-add">+          - windows-11-arm</span>', page)
        self.assertIn("For maintainers", page)
        self.assertIn("sdist", page)  # the method names the lab's limits
        self.assertIn(fixes.SOURCES["cibuildwheel_archs"], page)

    def test_lab_results_are_read_at_build_time(self):
        _, page = self.build(data(record()))
        self.assertIn('<span class="status s-bundled">ready, untested</span>', page)
        _, page = self.build(data(record()), {"results": [lab_result("pkg")]})
        self.assertIn('<span class="status s-wheel">ready</span>', page)
        self.assertIn("builds from source in 40 s and imports", page)
        _, page = self.build(
            data(record()),
            {"results": [lab_result("pkg", outcome="failed", imported=None, reason="needs OpenSSL", version="0.9")]},
        )
        self.assertIn("lab build failed", page)
        self.assertIn("3.14 (0.9): fails to build: needs OpenSSL", page)
        self.assertIn('href="https://github.com/wheelgap/tracker/actions/runs/1"', page)

    def test_hostile_values_are_escaped(self):
        evil = "</pre></code></details><script>alert(1)</script><img src=x onerror=alert(2)>"
        bad = record(
            summary=evil, notes=[evil],
            diff=DIFF.replace("- macos-14", "- " + evil),
            evidence=[{"url": f"https://github.com/owner/repo/blob/{SHA}/x#L1", "text": evil, "path": evil, "line": 1}],
            related=[{"url": "https://github.com/owner/repo/issues/1", "title": evil, "state": "open", "kind": "issue"}],
        )  # fmt: skip
        self.assertEqual(fixes.check(data(bad)), [])
        _, page = self.build(data(bad))
        self.assertNotIn("<script", page)
        self.assertNotIn("<img", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        check_tables(page)
        self.assertEqual(build_windows_arm.prose("add `x` to `<b>`"), "add <code>x</code> to <code>&lt;b&gt;</code>")

    def test_a_bad_file_stops_the_page(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        site = self.site(temp.name)
        bad = site / "fixes.json"
        bad.write_text(json.dumps({"schema": 1}), encoding="utf-8")
        with self.assertRaises(SystemExit):
            build_windows_arm.build(bad, site / "none.json", site / "none.json", site)
        self.assertFalse((site / "platforms" / "windows-arm").exists())

    def test_linked_from_the_platforms_index_and_history_once_it_exists(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            self.assertNotIn("windows-arm/", build_platform_pages._history_link(out))
            (out / "windows-arm").mkdir()
            (out / "windows-arm" / "index.html").write_text("", encoding="utf-8")
            self.assertIn('<a href="windows-arm/">', build_platform_pages._history_link(out))
        timeline = json.loads((ROOT / "data" / "timeline.json").read_text(encoding="utf-8"))
        self.assertIn(
            'href="../../platforms/windows-arm/"', build_platform_history.page(timeline, set(), 5000, fixes=True)
        )
        self.assertNotIn("platforms/windows-arm/", build_platform_history.page(timeline, set(), 5000))


class TimelineTests(unittest.TestCase):
    def test_one_config_away_lists_win_amd64_without_win_arm64(self):
        import datetime as dt

        from scripts import build_timeline

        def files(*names):
            return [{"filename": n, "upload_time": "2026-10-01T12:00:00.000000Z", "yanked": False,
                     "packagetype": "bdist_wheel"} for n in names]  # fmt: skip

        projects = {
            "away": {"releases": {"1.0": files("away-1.0-cp313-cp313-win_amd64.whl")}},
            "both": {"releases": {"2.0": files("both-2.0-cp313-cp313-win_amd64.whl", "both-2.0-cp313-cp313-win_arm64.whl")}},
            "linux": {"releases": {"3.0": files("linux-3.0-cp313-cp313-manylinux_2_17_x86_64.whl")}},
        }  # fmt: skip
        packages = [{"rank": 3, "name": "away"}, {"rank": 1, "name": "both"}, {"rank": 2, "name": "linux"}]
        out = build_timeline.compute(packages, projects, dt.datetime(2026, 11, 28, tzinfo=dt.timezone.utc))
        self.assertEqual(out["one_config_away"]["win_arm64"], [{"name": "away", "rank": 3, "latest_version": "1.0"}])
        self.assertEqual(out["one_config_away"]["freethreaded"], [])  # none of them has a cp314 wheel
        timeline = json.loads((ROOT / "data" / "timeline.json").read_text(encoding="utf-8"))
        del timeline["one_config_away"]  # an older timeline still passes the check
        self.assertEqual(build_timeline.check(timeline), [])
        timeline["one_config_away"] = {"win_arm64": [{"name": "x"}]}
        self.assertEqual(build_timeline.check(timeline), ["one_config_away.win_arm64 has another shape"])


class CommittedTests(unittest.TestCase):
    def test_committed_file_passes_and_renders(self):
        payload = json.loads((ROOT / "data" / "upstream-fixes.json").read_text(encoding="utf-8"))
        self.assertEqual(fixes.check(payload), [])
        self.assertEqual(len(payload["packages"]), payload["top"])
        with tempfile.TemporaryDirectory() as temp:
            path = build_windows_arm.build(ROOT / "data" / "upstream-fixes.json", ROOT / "data" / "builds.json",
                                           ROOT / "data" / "coverage.json", Path(temp))  # fmt: skip
            page = path.read_text(encoding="utf-8")
        check_tables(page)
        self.assertNotIn("<script", page)

    def test_committed_timeline_has_the_candidates(self):
        timeline = json.loads((ROOT / "data" / "timeline.json").read_text(encoding="utf-8"))
        rows = timeline["one_config_away"]["win_arm64"]
        self.assertEqual([r["rank"] for r in rows], sorted(r["rank"] for r in rows))
        self.assertTrue(all(r["name"] for r in rows))

    def test_publish_builds_the_page_before_the_history_and_platform_pages(self):
        for name in (".github/workflows/scan.yml", "README.md"):
            with self.subTest(name):
                text = (ROOT / name).read_text(encoding="utf-8")
                made = text.index("python3 scripts/build_windows_arm.py data/upstream-fixes.json data/builds.json")
                self.assertLess(made, text.index("python3 scripts/build_platform_history.py "))
                self.assertLess(made, text.index("python3 scripts/build_platform_pages.py "))
        scan = (ROOT / ".github/workflows/scan.yml").read_text(encoding="utf-8")
        self.assertNotIn("build_upstream_fixes.py", scan)  # the nightly build never fetches
        self.assertIn("::warning::build_windows_arm failed", scan)

    def test_weekly_workflow_is_pinned_and_minimal(self):
        workflow = (ROOT / ".github/workflows/upstream-fixes.yml").read_text(encoding="utf-8")
        self.assertIn("permissions:\n  contents: read\n", workflow)
        for uses in re.findall(r"uses: (\S+)", workflow):
            self.assertRegex(uses, r"@[0-9a-f]{40}$")
        build_job = workflow.split("\n  build:\n", 1)[1].split("\n  commit:\n", 1)[0]
        self.assertNotIn("contents: write", build_job)
        self.assertIn("persist-credentials: false", build_job)
        # ${{ }} only outside run: blocks, and the token only on the standard-library fetch step.
        for block in re.findall(r"run: \|?\n?((?:.*\n)+?)(?=\s+- |\n  \w|\Z)", workflow):
            self.assertNotIn("${{", block)
        for line in workflow.splitlines():
            if line.strip().startswith("run:"):
                self.assertNotIn("${{", line)
        self.assertEqual(workflow.count("github.token"), 1)
        fetch_step = workflow.split("- name: Fetch the repos' workflows", 1)[1].split("- uses:", 1)[0]
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", fetch_step)
        self.assertIn("python3 scripts/build_upstream_fixes.py check fixes/upstream-fixes.json --against "
                      "data/upstream-fixes.json", workflow)  # fmt: skip
        self.assertIn("git add data/upstream-fixes.json\n", workflow)

    def test_check_workflow_runs_the_analysis_tests_with_pyyaml(self):
        check = (ROOT / ".github/workflows/check.yml").read_text(encoding="utf-8")
        self.assertIn("uvx --python 3.14 --with pyyaml==6.0.3 pytest@8.4.2 tests/test_upstream_fixes.py", check)
        self.assertIn(
            'PYYAML: "pyyaml==6.0.3"', (ROOT / ".github/workflows/upstream-fixes.yml").read_text(encoding="utf-8")
        )


if __name__ == "__main__":
    unittest.main()
