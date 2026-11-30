"""Offline tests for build_upstream_fixes.py's free-threaded target: cibuildwheel's 3.14t default by version, enable
groups, skip and build selectors that leave cp314t out (and the literal edits that put it back), PyO3's version and
abi3, maturin-action's interpreters, the free-threading pull request filter, and that the Windows on ARM records are
unchanged. No network.

Needs PyYAML, like test_upstream_fixes.py: the Check workflow runs it in that file's step."""

import json
import re
import tomllib
import unittest
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

from scripts import build_upstream_fixes as fixes  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "upstream_fixtures"
SHA = "0123456789abcdef0123456789abcdef01234567"


def bundle(files, name="pkg", related=None, readme=""):
    return {
        "name": name, "rank": 7, "version": "1.0", "fetched": "2026-11-28T00:00:00+00:00", "readme": readme,
        "repo": {"full_name": "owner/repo", "default_branch": "main", "sha": SHA, "archived": False,
                 "pushed_at": "2026-11-01T00:00:00Z"},
        "files": files, "related": related or [], "error": None,
    }  # fmt: skip


def cibw_workflow(uses="pypa/cibuildwheel@v3.2.1", env="", runs_on="${{ matrix.os }}", install=None):
    step = (f"      - run: pip install {install}\n      - run: python -m cibuildwheel --output-dir wheelhouse\n"
            if install else f"      - uses: {uses}\n")  # fmt: skip
    return (
        "name: Wheels\non: [push]\njobs:\n  build_wheels:\n"
        f"    runs-on: {runs_on}\n"
        "    strategy:\n      matrix:\n        os: [ubuntu-latest, windows-latest, macos-14]\n"
        + (f"    env:\n{env}" if env else "")
        + "    steps:\n      - uses: actions/checkout@v4\n" + step
        + "  upload:\n    needs: build_wheels\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - uses: pypa/gh-action-pypi-publish@release/v1\n"
    )


def analyze(files, related=None):
    record = fixes.analyze_bundle(bundle(files, related=related), target="freethreaded")
    return fixes.add_lab(record, {}, "freethreaded")


def apply(diff, old):
    lines = old.split("\n")
    hunk = re.search(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@$", diff, re.M)
    start = int(hunk.group(1)) - 1
    body = diff[hunk.end() + 1 :].rstrip("\n").split("\n")
    before = [line[1:] for line in body if line[:1] in (" ", "-")]
    after = [line[1:] for line in body if line[:1] in (" ", "+")]
    assert lines[start : start + len(before)] == before
    return "\n".join(lines[:start] + after + lines[start + len(before) :])


PYPROJECT = """[project]
name = "pkg"

[tool.cibuildwheel]
build-verbosity = 1
# Free-threading: blocked on our global cache
skip = "pp* *t-*"
test-command = "pytest {project}/tests"
"""


class CibuildwheelTests(unittest.TestCase):
    def test_a_skip_in_pyproject_is_removed_with_its_comment_noted(self):
        record = analyze({".github/workflows/wheels.yml": cibw_workflow(), "pyproject.toml": PYPROJECT})
        self.assertEqual((record["change"], record["status"]), ("diff", "ready-untested"))
        self.assertEqual(record["workflow"], "pyproject.toml")
        self.assertEqual(record["builder_version"], "v3.2.1")
        new = apply(record["diff"], PYPROJECT)
        self.assertEqual(tomllib.loads(new)["tool"]["cibuildwheel"]["skip"], "pp*")
        self.assertEqual([line for line in record["diff"].split("\n") if line.startswith(("+", "-"))
                          and not line.startswith(("+++", "---"))], ['-skip = "pp* *t-*"', '+skip = "pp*"'])  # fmt: skip
        self.assertTrue(any("blocked on our global cache" in n for n in record["notes"]))
        self.assertIn("remove `*t-*`", record["summary"])

    def test_a_skip_list_and_a_lone_skip(self):
        lone = PYPROJECT.replace('skip = "pp* *t-*"', 'skip = "cp3??t-*"')
        record = analyze({".github/workflows/wheels.yml": cibw_workflow(), "pyproject.toml": lone})
        self.assertNotIn("skip", tomllib.loads(apply(record["diff"], lone))["tool"]["cibuildwheel"])
        multi = PYPROJECT.replace('skip = "pp* *t-*"', 'skip = [\n  "pp*",\n  "*t-*",\n  "*-musllinux_i686",\n]')
        record = analyze({".github/workflows/wheels.yml": cibw_workflow(), "pyproject.toml": multi})
        self.assertEqual(tomllib.loads(apply(record["diff"], multi))["tool"]["cibuildwheel"]["skip"],
                         ["pp*", "*-musllinux_i686"])  # fmt: skip

    def test_a_skip_in_the_workflow_env_is_edited_there(self):
        text = cibw_workflow(env='      CIBW_SKIP: "cp3??t-* *-musllinux_i686"\n')
        record = analyze({".github/workflows/wheels.yml": text})
        self.assertEqual(record["change"], "diff")
        self.assertEqual(record["workflow"], ".github/workflows/wheels.yml")
        data = yaml.safe_load(apply(record["diff"], text))
        self.assertEqual(data["jobs"]["build_wheels"]["env"]["CIBW_SKIP"], "*-musllinux_i686")

    def test_a_build_list_gets_cp314t(self):
        text = cibw_workflow(env='      CIBW_BUILD: "cp312-* cp313-* cp314-*"\n')
        record = analyze({".github/workflows/wheels.yml": text})
        data = yaml.safe_load(apply(record["diff"], text))
        self.assertEqual(data["jobs"]["build_wheels"]["env"]["CIBW_BUILD"], "cp312-* cp313-* cp314-* cp314t-*")
        braces = cibw_workflow(env='      CIBW_BUILD: "cp3{12,13,14}-*"\n')
        self.assertEqual(analyze({".github/workflows/wheels.yml": braces})["change"], "manual")

    def test_3_14t_is_built_by_default_from_3_1_0(self):
        for uses in ("pypa/cibuildwheel@v3.1.0", "pypa/cibuildwheel@v3", "pypa/cibuildwheel@v4.3.5"):
            record = analyze({".github/workflows/wheels.yml": cibw_workflow(uses=uses)})
            self.assertEqual(record["change"], "done-upstream", uses)
            self.assertIn("builds 3.14t by default", record["summary"])
            self.assertTrue(record["evidence"][0]["text"].startswith("- uses: pypa/cibuildwheel@"))
        for install in ("cibuildwheel", "cibuildwheel>=2.16"):  # the newest release
            record = analyze({".github/workflows/wheels.yml": cibw_workflow(install=install)})
            self.assertEqual(record["change"], "done-upstream", install)

    def test_older_cibuildwheel_needs_an_update_or_its_enable_groups(self):
        old = analyze({".github/workflows/wheels.yml": cibw_workflow(install="cibuildwheel==2.21.3")})
        self.assertEqual(old["change"], "manual")
        self.assertIn("older than 3.0.0", old["summary"])
        three = analyze({".github/workflows/wheels.yml": cibw_workflow(uses="pypa/cibuildwheel@v3.0.1")})
        self.assertEqual(three["change"], "manual")
        self.assertIn("update it to 3.1.0 or later", three["summary"])
        enabled = cibw_workflow(uses="pypa/cibuildwheel@v3.0.1",
                                env='      CIBW_ENABLE: "cpython-prerelease cpython-freethreading"\n')  # fmt: skip
        self.assertEqual(analyze({".github/workflows/wheels.yml": enabled})["change"], "done-upstream")
        removed = cibw_workflow(uses="pypa/cibuildwheel@v4.0.0", env="      CIBW_ENABLE: cpython-freethreading\n")
        record = analyze({".github/workflows/wheels.yml": removed})
        self.assertEqual(record["change"], "manual")
        self.assertIn("4.0.0 removed", record["summary"])
        skipped_old = analyze({".github/workflows/wheels.yml": cibw_workflow(uses="pypa/cibuildwheel@v2.23.3"),
                               "pyproject.toml": PYPROJECT})  # fmt: skip
        self.assertEqual(skipped_old["change"], "manual")
        self.assertIn("and update cibuildwheel from v2.23.3 to 3.1.0", skipped_old["summary"])

    def test_an_unreadable_version_or_an_expression_gives_words(self):
        sha = cibw_workflow(uses="pypa/cibuildwheel@" + "a" * 40)
        self.assertIn("version couldn't be read", analyze({".github/workflows/wheels.yml": sha})["summary"])
        expr = cibw_workflow(env="      CIBW_SKIP: ${{ matrix.skip }}\n")
        record = analyze({".github/workflows/wheels.yml": expr})
        self.assertEqual(record["change"], "manual")
        self.assertIn("workflow expression", record["summary"])

    def test_a_job_that_doesnt_build_3_14(self):
        text = cibw_workflow(env='      CIBW_BUILD: "cp312-*"\n')
        self.assertIn("doesn't build CPython 3.14", analyze({".github/workflows/wheels.yml": text})["summary"])


def maturin_workflow(args, runner="ubuntu-latest"):
    return (
        "name: CI\non: [push]\njobs:\n  linux:\n"
        f"    runs-on: {runner}\n    steps:\n      - uses: actions/checkout@v4\n"
        "      - uses: PyO3/maturin-action@v1\n        with:\n"
        f"          args: {args}\n"
        "  release:\n    runs-on: ubuntu-latest\n    steps:\n      - run: maturin upload dist/*\n"
    )


def cargo(dep):
    return f'[package]\nname = "pkg"\n\n[dependencies]\npyo3 = {dep}\n'


class MaturinTests(unittest.TestCase):
    def files(self, args, dep, runner="ubuntu-latest"):
        return {".github/workflows/ci.yml": maturin_workflow(args, runner), "Cargo.toml": cargo(dep)}

    def test_pyo3_versions(self):
        old = analyze(self.files("--release -i python3.14", '"0.22.6"'))
        self.assertEqual(old["change"], "manual")
        self.assertIn("need PyO3 0.23 or later", old["summary"])
        abi3 = analyze(self.files("--release", '{ version = "0.25", features = ["abi3-py39"] }'))
        self.assertIn("`abi3-py39` feature", abi3["summary"])
        self.assertIn("PyO3 ignores the abi3 setting", abi3["summary"])

    def test_an_interpreter_list_gets_3_14t_on_linux(self):
        files = self.files("--release --out dist -i python3.13 python3.14", '"0.25.1"')
        record = analyze(files)
        self.assertEqual(record["change"], "diff")
        data = yaml.safe_load(apply(record["diff"], files[".github/workflows/ci.yml"]))
        self.assertEqual(data["jobs"]["linux"]["steps"][1]["with"]["args"],
                         "--release --out dist -i python3.13 python3.14 python3.14t")  # fmt: skip
        self.assertTrue(any("gil_used = false" in n for n in record["notes"]))  # PyO3 before 0.28
        windows = analyze(self.files("--release -i python3.14", '"0.25.1"', runner="windows-latest"))
        self.assertEqual(windows["change"], "manual")
        self.assertIn("setup-python", windows["summary"])

    def test_find_interpreter_on_linux_or_3_14t_named_is_done(self):
        done = analyze(self.files("--release --find-interpreter", '"0.28.0"'))
        self.assertEqual(done["change"], "done-upstream")
        self.assertFalse(any("gil_used" in n for n in done["notes"]))  # 0.28 declares it by default
        named = analyze(self.files("--release -i python3.14t", '{ workspace = true }'))
        self.assertEqual(named["change"], "manual")  # workspace = true, and no root workspace table: no version
        workspace = {**self.files("--release -i python3.14t", "{ workspace = true }"),
                     "Cargo.toml": '[workspace.dependencies]\npyo3 = "0.27"\n\n[dependencies]\npyo3 = { workspace = true }\n'}  # fmt: skip
        self.assertEqual(analyze(workspace)["change"], "done-upstream")

    def test_no_pyo3_is_words(self):
        files = {".github/workflows/ci.yml": maturin_workflow("--release"), "Cargo.toml": '[package]\nname = "x"\n'}
        self.assertIn("no pyo3 dependency", analyze(files)["summary"])


class RelatedTests(unittest.TestCase):
    class Fetcher:
        def __init__(self, items, files):
            self.items, self.files, self.urls = items, files, []

        def get(self, url, accept="application/json"):
            self.urls.append(url)
            if "/search/issues" in url:
                return 200, json.dumps({"items": self.items if "nogil" in url else []})
            number = int(re.search(r"/pulls/(\d+)/files", url).group(1))
            return 200, json.dumps([{"filename": f} for f in self.files.get(number, [])])

    def item(self, number, title, body="", state="open", bot=False):
        return {"title": title, "body": body, "state": state, "number": number, "pull_request": {"url": "x"},
                "html_url": f"https://github.com/owner/repo/pull/{number}",
                "user": {"login": "dependabot[bot]" if bot else "someone", "type": "Bot" if bot else "User"}}  # fmt: skip

    def test_keywords_bots_and_build_files(self):
        items = [
            self.item(10, "Build cp314t wheels", body=""),
            self.item(11, "Bump cibuildwheel", body="Release notes: free-threaded builds", bot=True),
            self.item(12, "Fix a race", body="Seen with Py_GIL_DISABLED builds"),
            self.item(13, "Refactor the parser", body="unrelated"),
            self.item(15, "Bump the matrix", body="also builds cp314t"),
            self.item(14, "Add 3.14t to CI", state="closed"),
        ]
        fetcher = self.Fetcher(items, {10: [".github/workflows/wheels.yml"], 12: ["src/module.c"],
                                       15: [".github/workflows/wheels.yml"]})  # fmt: skip
        found = fixes.related(fetcher, "owner/repo", "freethreaded")
        self.assertEqual([r["number"] for r in found], [15, 12, 11, 10, 14])  # 13 doesn't mention free-threading
        self.assertEqual(sum("/search/issues" in u for u in fetcher.urls), 2)  # five OR operators a query at most
        record = analyze({".github/workflows/wheels.yml": cibw_workflow(), "pyproject.toml": PYPROJECT}, found)
        relevant = {r["number"]: r.get("relevant") for r in record["related"]}
        self.assertEqual(relevant, {15: False, 12: False, 11: False, 10: True, 14: None})
        self.assertTrue(any("#15 isn't counted: only its description mentions" in n for n in record["notes"]))
        self.assertEqual(record["status"], "proposed")
        self.assertTrue(any("#11 isn't counted: a bot's sync" in n for n in record["notes"]))
        self.assertTrue(any("about free-threading was closed without merging (#14)" in n for n in record["notes"]))

    def test_windows_on_arm_titles_take_the_singular(self):
        items = [
            self.item(20, "Add CI support for building and releasing Window ARM64 wheels"),  # dbt-extractor#142
            self.item(21, "Faster windowing on arm"),
            self.item(22, "Windows ARM64 wheels"),
        ]
        fetcher = self.Fetcher(items, {})
        fetcher.get = lambda url, accept="application/json": (  # the one ARM query, then each PR's files (none)
            200, json.dumps({"items": items} if "/search/issues" in url else [])
        )
        found = fixes.related(fetcher, "owner/repo")
        self.assertEqual(sorted(r["number"] for r in found), [20, 22])

    def test_a_failed_search_fails_the_package(self):
        class Down:
            def get(self, url, accept="application/json"):
                return 403, ""

        with self.assertRaises(OSError):
            fixes.related(Down(), "owner/repo", "freethreaded")
        self.assertEqual(fixes.related(Down(), "owner/repo"), [])  # Windows on ARM, as before

    def test_an_unmaintained_repo_with_an_open_pr_isnt_called_unmaintained(self):
        b = bundle({".github/workflows/wheels.yml": cibw_workflow(), "pyproject.toml": PYPROJECT},
                   related=[{**self.item(3, "nogil support"), "kind": "pull request", "bot": False,
                             "files": ["setup.py"]}])  # fmt: skip
        b["repo"]["pushed_at"] = "2023-01-01T00:00:00Z"
        record = fixes.add_lab(fixes.analyze_bundle(b, target="freethreaded"), {}, "freethreaded")
        self.assertEqual(record["status"], "proposed")


class StatusTests(unittest.TestCase):
    def lab(self, gil, extensions=2):
        return fixes.lab_results({"results": [{
            "name": "pkg", "version": "1.0", "target": "3.14t linux-x86_64", "outcome": "built", "seconds": 30,
            "wheel": "cp314-cp314t-linux_x86_64", "extensions": extensions, "import": "ok", "gil": gil,
            "gil_module": "pkg._speedups" if gil == "re-enabled" else None, "reason": None, "date": "2026-11-20",
        }]}, fixes.FT_LAB_TARGETS)  # fmt: skip

    def test_the_gil_decides_ready(self):
        record = fixes.analyze_bundle(bundle({".github/workflows/wheels.yml": cibw_workflow(),
                                              "pyproject.toml": PYPROJECT}), target="freethreaded")  # fmt: skip
        self.assertEqual(fixes.add_lab(dict(record), self.lab("kept-off"), "freethreaded")["status"], "ready")
        self.assertEqual(fixes.add_lab(dict(record), self.lab("re-enabled"), "freethreaded")["status"], "gil-on")
        self.assertEqual(fixes.add_lab(dict(record), {}, "freethreaded")["status"], "ready-untested")

    def test_the_file_check_knows_the_target(self):
        record = fixes.add_lab(analyze({".github/workflows/wheels.yml": cibw_workflow()}), {}, "freethreaded")
        data = {"schema": 1, "target": "freethreaded", "generated": "x", "method": "m", "top": 1, "candidates": 1,
                "packages": [{**record, "status": "gil-on", "change": "diff", "diff": "--- a/x\n"}]}  # fmt: skip
        self.assertEqual(fixes.check(data), [])
        self.assertTrue(fixes.check({**data, "target": "riscv"}))
        windows = {**data}
        del windows["target"]
        self.assertIn("packages[0] has an unknown change or status", fixes.check(windows))  # gil-on isn't Windows'


class ReviewFixTests(unittest.TestCase):
    """The second review of #281: the limited API, PRs that don't change the wheel build, matrix build lists, a
    repo that isn't public, reusable workflows, comments on a deleted line, and PyO3 0.25."""

    SKIP = '      CIBW_SKIP: "cp3??t-*"\n      CIBW_TEST_COMMAND: pytest\n'

    def test_an_ungated_limited_api_gets_words_and_a_gated_one_a_diff(self):
        ungated = ('from setuptools import Extension, setup\nsetup(ext_modules=[Extension("m", ["m.c"], '
                   'define_macros=[("Py_LIMITED_API", "0x030A0000")], py_limited_api=True)],\n'
                   '      options={"bdist_wheel": {"py_limited_api": "cp310"}})\n')  # fmt: skip
        gated = ('import sysconfig\nlimited = not sysconfig.get_config_var("Py_GIL_DISABLED")\n'
                 'setup(ext_modules=[Extension("m", ["m.c"], py_limited_api=limited)],\n'
                 '      options={"bdist_wheel": {"py_limited_api": "cp310"}} if limited else {})\n')  # fmt: skip
        wf = cibw_workflow(env=self.SKIP)
        record = analyze({".github/workflows/wheels.yml": wf, "setup.py": ungated})
        self.assertEqual(record["change"], "manual")
        self.assertIn("setup.py line 2 declares the limited API", record["summary"])
        self.assertIn("turn it off for free-threaded builds", record["summary"])
        self.assertEqual(analyze({".github/workflows/wheels.yml": wf, "setup.py": gated})["change"], "diff")
        cfg = analyze({".github/workflows/wheels.yml": wf, "setup.cfg": "[bdist_wheel]\npy_limited_api = cp39\n"})
        self.assertEqual(cfg["change"], "manual")
        for pyproject in ('[tool.meson-python]\nlimited-api = true\n', '[tool.scikit-build]\nwheel.py-api = "cp312"\n'):
            self.assertEqual(analyze({".github/workflows/wheels.yml": wf, "pyproject.toml": pyproject})["change"],
                             "manual", pyproject)  # fmt: skip
        off = '[tool.cibuildwheel]\nenvironment = { USE_PY_LIMITED_API = "0" }\n'  # turns it off: not a declaration
        self.assertEqual(analyze({".github/workflows/wheels.yml": wf, "pyproject.toml": off})["change"], "diff")
        done = analyze({".github/workflows/wheels.yml": cibw_workflow(), "setup.py": ungated})
        self.assertEqual(done["change"], "manual")  # cibuildwheel would build 3.14t, but the build can't
        self.assertIn("builds 3.14t by default, but setup.py line 2", done["summary"])

    def pr(self, number, title, files, draft=False):
        return {"title": title, "url": f"https://github.com/owner/repo/pull/{number}", "state": "open",
                "kind": "pull request", "number": number, "bot": False, "draft": draft, "files": files}  # fmt: skip

    def test_only_non_draft_prs_that_change_the_wheel_build_for_3_14_count(self):
        test_yml = "name: Tests\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: pytest\n"
        files = {".github/workflows/wheels.yml": cibw_workflow(env=self.SKIP), ".github/workflows/test.yml": test_yml}
        cases = {
            "it's a draft": self.pr(1, "Build free-threaded wheels", [".github/workflows/wheels.yml"], draft=True),
            "only tests": self.pr(2, "Test on 3.14t", [".github/workflows/test.yml"]),
            "another Python version": self.pr(3, "Add 3.15t wheels", [".github/workflows/wheels.yml"]),
        }
        for why, pr in cases.items():
            with self.subTest(why):
                record = analyze(files, [dict(pr)])
                self.assertEqual(record["status"], "ready-untested")  # the diff, not "open PR upstream"
                self.assertFalse(record["related"][0]["relevant"])
        counted = analyze(files, [self.pr(4, "Free-threaded 3.14t wheels", ["setup.py"])])
        self.assertEqual(counted["status"], "proposed")
        # The path rule: a new workflow or build script whose path names wheels or free-threading.
        for path, counts in ((".github/workflows/build_ft.yml", True), (".github/workflows/free-threading.yml", True),
                             ("scripts/build_314t.sh", True), (".github/workflows/nogil.yml", True),
                             (".github/workflows/after.yml", False), ("src/ft_module.c", False),
                             ("bazel/BUILD.bazel", False)):  # fmt: skip
            with self.subTest(path):
                record = analyze(files, [self.pr(5, "Free-threaded 3.14t wheels", [path])])
                self.assertEqual(record["status"] == "proposed", counts)

    def test_a_build_list_from_a_literal_matrix(self):
        text = cibw_workflow(env="      CIBW_BUILD: ${{ matrix.cibw_build }}\n").replace(
            "        os: [ubuntu-latest, windows-latest, macos-14]\n",
            "        os: [ubuntu-latest, windows-latest, macos-14]\n        cibw_build: [cp313-*, cp314-*, cp314t-*]\n")
        self.assertEqual(analyze({".github/workflows/wheels.yml": text})["change"], "done-upstream")
        without = text.replace(", cp314t-*]", "]")
        record = analyze({".github/workflows/wheels.yml": without})
        self.assertEqual(record["change"], "manual")  # no diff into a matrix list
        self.assertIn("leaves out every cp314t build", record["summary"])

    def test_a_linked_repo_that_isnt_public(self):
        for target in ("freethreaded", "win_arm64"):
            b = {**bundle({}), "repo": None, "repos_seen": ["Org/private"], "repo_404": "Org/private"}
            record = fixes.analyze_bundle(b, target=target)
            self.assertEqual(record["change"], "not-checked")
            self.assertEqual(record["summary"], "PyPI's project URLs link the GitHub repo Org/private, which isn't "
                             "public (GitHub answers 404), so none was read")  # fmt: skip

    def test_a_reusable_workflow_is_named_only_when_its_caller_publishes(self):
        caller = ("name: Release\non: [push]\njobs:\n  wheels:\n    uses: org/actions/.github/workflows/wheels.yml@v1\n"
                  "    with:\n      targets: all\n")  # fmt: skip
        record = analyze({".github/workflows/release.yml": caller})
        self.assertNotIn("org/actions", record["summary"])
        publishing = caller + "  upload:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: pypa/gh-action-pypi-publish@v1\n"
        self.assertIn("calls the reusable workflow `org/actions/.github/workflows/wheels.yml@v1`",
                      analyze({".github/workflows/release.yml": publishing})["summary"])  # fmt: skip

    def test_a_deleted_setting_takes_its_free_threading_comment_with_it(self):
        text = cibw_workflow(env="      # Skip free-threaded builds until the cache is thread-safe\n" + self.SKIP)
        record = analyze({".github/workflows/wheels.yml": text})
        removed = [line for line in record["diff"].split("\n") if line.startswith("-") and not line.startswith("---")]
        self.assertEqual(len(removed), 2)
        self.assertIn("thread-safe", removed[0])
        other = cibw_workflow(env="      # Build settings\n" + self.SKIP)  # not about free-threading: kept
        removed = [line for line in analyze({".github/workflows/wheels.yml": other})["diff"].split("\n")
                   if line.startswith("-") and not line.startswith("---")]  # fmt: skip
        self.assertEqual(removed, ['-      CIBW_SKIP: "cp3??t-*"'])

    def test_pyo3_needs_0_25_for_3_14(self):
        files = {".github/workflows/ci.yml": maturin_workflow("--release --find-interpreter"), "Cargo.toml": cargo('"0.24.2"')}
        record = analyze(files)
        self.assertEqual(record["change"], "manual")
        self.assertIn("Python 3.14 needs 0.25 or later", record["summary"])


class WindowsUnchangedTests(unittest.TestCase):
    def test_windows_records_match_the_ones_before_targets(self):
        # windows_records.json was written by build_upstream_fixes.py as it was before the free-threaded target, from
        # every fixture workflow; the full 120-package output was also compared byte for byte (see the PR).
        golden = json.loads((FIXTURES / "windows_records.json").read_text(encoding="utf-8"))
        for path in sorted(FIXTURES.glob("*.yml")):
            b = bundle({f".github/workflows/{path.name}": path.read_text(encoding="utf-8")})
            del b["fetched"], b["readme"], b["repo"]["pushed_at"]
            record = fixes.add_lab(fixes.analyze_bundle(b), {})
            self.assertEqual(json.loads(json.dumps(record)), golden[path.name], path.name)


if __name__ == "__main__":
    unittest.main()
