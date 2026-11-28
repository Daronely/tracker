"""Offline tests for build_upstream_fixes.py's analysis: the fixture workflows in tests/upstream_fixtures/ cover the
cibuildwheel matrix insertion (block and flow lists), the maturin-action entry, Windows on ARM already on the
branch, a restricted CIBW_ARCHS_WINDOWS, an ambiguous matrix, and hostile text. No network.

The analysis parses YAML with PyYAML, which the Check workflow's plain pytest run doesn't have: this file is skipped
there and run by its own step, `uvx --python 3.14 --with pyyaml==6.0.3 pytest@8.4.2 tests/test_upstream_fixes.py`.
The fetch and check tests in test_windows_arm_page.py need only the standard library."""

import json
import re
import unittest
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

from scripts import build_upstream_fixes as fixes  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "upstream_fixtures"
SHA = "0123456789abcdef0123456789abcdef01234567"


def bundle(files: dict[str, str], name: str = "pkg", related=None) -> dict:
    return {
        "name": name,
        "rank": 7,
        "version": "1.0",
        "repo": {"full_name": "owner/repo", "default_branch": "main", "sha": SHA, "archived": False},
        "files": files,
        "related": related or [],
        "error": None,
    }


def fixture(name: str, **extra: str) -> dict:
    return bundle({f".github/workflows/{name}": (FIXTURES / name).read_text(encoding="utf-8"), **extra})


def apply(diff: str, old: str) -> str:
    """Apply a one-hunk unified diff made by build_upstream_fixes.unified() to `old`."""
    lines = old.split("\n")
    hunk = re.search(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@$", diff, re.M)
    start = int(hunk.group(1)) - 1
    body = diff[hunk.end() + 1 :].rstrip("\n").split("\n")
    before = [line[1:] for line in body if line[:1] in (" ", "-")]
    after = [line[1:] for line in body if line[:1] in (" ", "+")]
    assert lines[start : start + len(before)] == before
    return "\n".join(lines[:start] + after + lines[start + len(before) :])


class InsertionTests(unittest.TestCase):
    def assert_only_change(self, name, record, change):
        old = (FIXTURES / name).read_text(encoding="utf-8")
        new = apply(record["diff"], old)
        expected = yaml.safe_load(old)
        change(expected)
        self.assertEqual(yaml.safe_load(new), expected)
        # Exactly one line changed or added, nothing removed but the line it replaces.
        added = [line for line in record["diff"].split("\n") if line.startswith("+") and not line.startswith("+++")]
        removed = [line for line in record["diff"].split("\n") if line.startswith("-") and not line.startswith("---")]
        return added, removed

    def test_cibuildwheel_block_list_gets_the_runner_after_windows_latest(self):
        record = fixes.analyze_bundle(fixture("cibw_matrix.yml"))
        self.assertEqual(record["change"], "diff")
        self.assertEqual(record["builder"], "cibuildwheel")
        self.assertEqual(record["builder_version"], "v3.2.1")  # from the comment after the pinned commit
        self.assertIsNone(record["needs_builder"])
        self.assertEqual(record["workflow"], ".github/workflows/cibw_matrix.yml")
        self.assertEqual(
            record["workflow_url"], f"https://github.com/owner/repo/blob/{SHA}/.github/workflows/cibw_matrix.yml"
        )
        self.assertEqual(record["job"], "build_wheels")
        added, removed = self.assert_only_change(
            "cibw_matrix.yml", record,
            lambda d: d["jobs"]["build_wheels"]["strategy"]["matrix"]["os"].insert(3, "windows-11-arm"),
        )  # fmt: skip
        self.assertEqual(added, ["+          - windows-11-arm"])
        self.assertEqual(removed, [])
        self.assertTrue(record["diff"].startswith("--- a/.github/workflows/cibw_matrix.yml\n+++ b/"))

    def test_an_old_cibuildwheel_pin_gives_words_not_a_diff(self):
        record = fixes.analyze_bundle(fixture("cibw_flow.yml"))  # pip install cibuildwheel==2.21.3
        self.assertEqual(record["change"], "manual")
        self.assertIsNone(record["diff"])
        self.assertIn("update cibuildwheel from 2.21.3 to 3.0.1 or later", record["summary"])

    def test_cibuildwheel_flow_list_keeps_its_quotes(self):
        text = (
            (FIXTURES / "cibw_flow.yml")
            .read_text(encoding="utf-8")
            .replace("cibuildwheel==2.21.3", "cibuildwheel==3.2.1")
        )
        record = fixes.analyze_bundle(bundle({".github/workflows/cibw_flow.yml": text}))
        self.assertEqual(record["change"], "diff")
        added = [line for line in record["diff"].split("\n") if line.startswith("+") and not line.startswith("+++")]
        self.assertEqual(added, ['+        os: ["ubuntu-latest", "windows-2022", "windows-11-arm", "macos-13"]'])
        self.assertEqual(record["builder_version"], "3.2.1")  # pip install cibuildwheel==3.2.1 in another step

    def test_maturin_gets_an_aarch64_entry_next_to_x64(self):
        record = fixes.analyze_bundle(fixture("maturin.yml"))
        self.assertEqual(record["change"], "diff", record["summary"])
        self.assertEqual(record["builder"], "maturin")
        self.assertEqual(record["job"], "windows")
        new = {"runner": "windows-11-arm", "target": "aarch64", "python_arch": "arm64"}
        added, removed = self.assert_only_change(
            "maturin.yml", record, lambda d: d["jobs"]["windows"]["strategy"]["matrix"]["platform"].insert(1, new)
        )
        self.assertEqual(added, ["+          - runner: windows-11-arm", "+            target: aarch64",
                                 "+            python_arch: arm64"])  # fmt: skip
        self.assertEqual(removed, [])

    def test_maturin_without_python_arch_but_target_as_architecture_is_manual(self):
        text = (FIXTURES / "maturin.yml").read_text(encoding="utf-8")
        text = text.replace("            python_arch: x64\n", "").replace("            python_arch: x86\n", "")
        text = text.replace("${{ matrix.platform.python_arch }}", "${{ matrix.platform.target }}")
        record = fixes.analyze_bundle(bundle({".github/workflows/ci.yml": text}))
        self.assertEqual(record["change"], "manual")
        self.assertIsNone(record["diff"])
        self.assertIn("python_arch", record["summary"])


class DetectionTests(unittest.TestCase):
    def test_runner_already_in_the_matrix_is_done_upstream_with_evidence(self):
        record = fixes.analyze_bundle(fixture("has_arm.yml"))
        self.assertEqual(record["change"], "done-upstream")
        self.assertIsNone(record["diff"])
        self.assertEqual(record["evidence"][0]["line"], 8)
        self.assertEqual(record["evidence"][0]["url"],
                         f"https://github.com/owner/repo/blob/{SHA}/.github/workflows/has_arm.yml#L8")  # fmt: skip
        self.assertIn("windows-11-arm", record["evidence"][0]["text"])
        self.assertIn("the latest PyPI release doesn't have a win_arm64 wheel", record["summary"])

    def test_arm64_in_the_cibuildwheel_config_is_done_upstream(self):
        pyproject = '[tool.cibuildwheel.windows]\narchs = ["AMD64", "ARM64"]\n'
        record = fixes.analyze_bundle(fixture("cibw_matrix.yml", **{"pyproject.toml": pyproject}))
        self.assertEqual(record["change"], "done-upstream")
        self.assertEqual(record["evidence"][0]["path"], "pyproject.toml")

    def test_test_skip_of_win_arm64_is_not_evidence(self):
        record = fixes.analyze_bundle(
            fixture("cibw_matrix.yml", **{"pyproject.toml": '[tool.cibuildwheel]\ntest-skip = "*-win_arm64"\n'})
        )
        self.assertEqual(record["change"], "diff")

    def test_a_commented_out_runner_is_not_evidence_but_stops_the_diff(self):
        record = fixes.analyze_bundle(fixture("commented_arm.yml"))
        self.assertEqual(record["change"], "manual")
        self.assertIn("commented out", record["summary"])
        self.assertIn("needs numpy wheels", record["summary"])

    def test_restricted_cibw_archs_windows_is_described_not_diffed(self):
        record = fixes.analyze_bundle(fixture("cibw_archs_amd64.yml"))
        self.assertEqual(record["change"], "manual")
        self.assertIsNone(record["diff"])
        self.assertIn("CIBW_ARCHS_WINDOWS is `AMD64`: change it to `auto64`", record["summary"])

    def test_archs_in_pyproject(self):
        for archs, expected in (('"auto64"', "diff"), ('["AMD64", "x86"]', "manual"), ('"native"', "diff")):
            with self.subTest(archs):
                record = fixes.analyze_bundle(
                    fixture("cibw_matrix.yml", **{"pyproject.toml": f"[tool.cibuildwheel.windows]\narchs = {archs}\n"})
                )
                self.assertEqual(record["change"], expected, record["summary"])
        record = fixes.analyze_bundle(
            fixture("cibw_matrix.yml", **{"pyproject.toml": '[tool.cibuildwheel.windows]\narchs = ["AMD64", "x86"]\n'})
        )
        self.assertIn("change it to `auto`", record["summary"])

    def test_build_selection_that_leaves_out_win_arm64(self):
        pyproject = '[tool.cibuildwheel]\nbuild = "cp3{11,12,13}-win_amd64 cp3*-manylinux_x86_64"\n'
        record = fixes.analyze_bundle(fixture("cibw_matrix.yml", **{"pyproject.toml": pyproject}))
        self.assertEqual(record["change"], "manual")
        self.assertIn("leaves out every win_arm64 build", record["summary"])
        # The workflow's CIBW_SKIP wins over pyproject.toml's skip, as in cibuildwheel; without it, pyproject's counts.
        pyproject = '[tool.cibuildwheel]\nskip = "*-win32 *-win_arm64"\n'
        self.assertEqual(
            fixes.analyze_bundle(fixture("cibw_matrix.yml", **{"pyproject.toml": pyproject}))["change"], "diff"
        )
        text = (
            (FIXTURES / "cibw_matrix.yml")
            .read_text(encoding="utf-8")
            .replace('          CIBW_SKIP: "*-win32 *_i686"\n', "")
        )
        record = fixes.analyze_bundle(bundle({".github/workflows/w.yml": text, "pyproject.toml": pyproject}))
        self.assertEqual(record["change"], "manual")

    def test_x64_windows_settings_stop_the_diff(self):
        pyproject = '[tool.cibuildwheel.windows]\nbefore-all = "vcpkg install openssl:x64-windows"\n'
        record = fixes.analyze_bundle(fixture("cibw_matrix.yml", **{"pyproject.toml": pyproject}))
        self.assertEqual(record["change"], "manual")
        self.assertIn("before-all", record["summary"])
        # The same on Linux only doesn't matter.
        pyproject = '[tool.cibuildwheel.linux]\nbefore-all = "yum install -y openssl-devel.x86_64"\n'
        self.assertEqual(
            fixes.analyze_bundle(fixture("cibw_matrix.yml", **{"pyproject.toml": pyproject}))["change"], "diff"
        )

    def test_ambiguous_include_matrix_gives_no_diff(self):
        record = fixes.analyze_bundle(fixture("ambiguous.yml"))
        self.assertEqual(record["change"], "manual")
        self.assertIsNone(record["diff"])
        self.assertIn("include", record["summary"])

    def test_steps_that_only_run_on_the_x64_runner_or_name_x64(self):
        text = (FIXTURES / "cibw_matrix.yml").read_text(encoding="utf-8")
        only = text.replace("      - name: Build wheels\n", "      - name: Get OpenSSL\n        if: matrix.os == 'windows-latest'\n"
                            "        run: choco install openssl\n      - name: Build wheels\n")  # fmt: skip
        record = fixes.analyze_bundle(bundle({".github/workflows/w.yml": only}))
        self.assertEqual(record["change"], "manual")
        self.assertIn("runs only when matrix.os is windows-latest", record["summary"])
        x64 = text.replace("      - name: Build wheels\n", "      - uses: ilammy/msvc-dev-cmd@v1\n        with:\n          arch: x64\n"
                           "      - name: Build wheels\n")  # fmt: skip
        self.assertEqual(fixes.analyze_bundle(bundle({".github/workflows/w.yml": x64}))["change"], "manual")
        linux = text.replace("      - name: Build wheels\n", "      - if: runner.os == 'Linux'\n        run: echo x86_64\n"
                             "      - name: Build wheels\n")  # fmt: skip
        self.assertEqual(fixes.analyze_bundle(bundle({".github/workflows/w.yml": linux}))["change"], "diff")

    def test_an_artifact_name_both_windows_jobs_would_share(self):
        text = (FIXTURES / "cibw_matrix.yml").read_text(encoding="utf-8")
        text = text.replace("cibw-wheels-${{ matrix.os }}-${{ strategy.job-index }}", "cibw-wheels-${{ runner.os }}")
        record = fixes.analyze_bundle(bundle({".github/workflows/w.yml": text}))
        self.assertEqual(record["change"], "manual")
        self.assertIn("artifact name", record["summary"])

    def test_a_separate_windows_job_is_manual(self):
        text = (FIXTURES / "cibw_matrix.yml").read_text(encoding="utf-8")
        text = text.replace("runs-on: ${{ matrix.os }}", "runs-on: windows-latest")
        record = fixes.analyze_bundle(bundle({".github/workflows/w.yml": text}))
        self.assertEqual(record["change"], "manual")
        self.assertIn("its own job", record["summary"])

    def test_no_builder_is_custom_and_no_workflows_too(self):
        text = "on: [push]\njobs:\n  win:\n    runs-on: windows-latest\n    steps:\n      - run: python -m build\n"
        record = fixes.analyze_bundle(bundle({".github/workflows/release.yml": text}))
        self.assertEqual((record["change"], record["builder"]), ("custom", "custom"))
        self.assertIn("job `win`", record["summary"])
        self.assertEqual(fixes.analyze_bundle(bundle({}))["change"], "custom")

    def test_blocked_reasons_come_from_pypi_data(self):
        cuda12 = {"name": "nvidia-cudnn-cu12", "rank": 1, "version": "9", "repo": None,
                  "pypi": {"cuda13": {"name": "nvidia-cudnn-cu13", "version": "9.28", "win_arm64": True}}}  # fmt: skip
        record = fixes.analyze_bundle(cuda12)
        self.assertEqual(record["change"], "blocked")
        self.assertIn("CUDA 12 has no Windows on ARM build; the CUDA 13 packages do", record["summary"])
        vendor = {
            **cuda12,
            "name": "nvidia-x-cu13",
            "pypi": {"license": "NVIDIA Proprietary Software", "author": "NVIDIA"},
        }
        self.assertIn("closed-source vendor build", fixes.analyze_bundle(vendor)["summary"])
        self.assertNotIn("CUDA", fixes.analyze_bundle(vendor)["summary"])
        # Without either, no claim: the repo just isn't linked.
        plain = {**cuda12, "name": "nvidia-y", "pypi": {"license": "MIT"}}
        self.assertEqual(fixes.analyze_bundle(plain)["change"], "not-linked")

    def test_released_elsewhere_on_the_pytorch_index(self):
        index = {"url": "https://download.pytorch.org/whl/cpu/torchvision/",
                 "files": ["torchvision-0.29.1a0+cpu-cp313-cp313-win_arm64.whl",
                           "torchvision-0.28.0+cpu-cp313-cp313-win_arm64.whl"]}  # fmt: skip
        record = fixes.analyze_bundle({**bundle({}, name="torchvision"), "version": "0.29.2", "pytorch": index})
        self.assertEqual(record["change"], "released-elsewhere")
        self.assertIn("0.29.1a0+cpu are on download.pytorch.org", record["summary"])
        self.assertIn("PyPI's latest is 0.29.2", record["summary"])
        # Only the same series: 0.28 wheels don't count for 0.30.
        later = {**bundle({}, name="torchvision"), "version": "0.30.0", "pytorch": index}
        self.assertNotEqual(fixes.analyze_bundle(later)["change"], "released-elsewhere")

    def test_unmaintained_readme_or_no_pushes_and_not_an_alternative(self):
        text = (FIXTURES / "cibw_matrix.yml").read_text(encoding="utf-8")
        dormant = {
            **bundle({".github/workflows/w.yml": text}),
            "readme": "# pkg\n\nThis library is unmaintained, use x.\n",
        }
        record = fixes.analyze_bundle(dormant)
        self.assertEqual(record["change"], "unmaintained")
        self.assertIsNone(record["diff"])
        self.assertIn("This library is unmaintained", record["summary"])
        old = bundle({".github/workflows/w.yml": text})
        old["repo"] = {**old["repo"], "pushed_at": "2024-01-01T00:00:00Z"}
        old["fetched"] = "2026-11-28T00:00:00+00:00"
        self.assertEqual(fixes.analyze_bundle(old)["change"], "unmaintained")
        # python-crfsuite's README lists an alternative that "is unmaintained": that isn't about the project.
        alternative = (
            "# pkg\n\nAlternatives\n* https://github.com/x/y - C API. At the time of writing\n  it is unmaintained.\n"
        )
        self.assertEqual(
            fixes.analyze_bundle({**bundle({".github/workflows/w.yml": text}), "readme": alternative})["change"], "diff"
        )

    def test_evidence_must_be_build_configuration(self):
        text = (FIXTURES / "cibw_matrix.yml").read_text(encoding="utf-8").replace(
            "      - uses: actions/checkout@v4\n", "      - uses: actions/checkout@v4\n      - name: Build Windows ARM64 Wheels\n"
            "        run: echo windows-11-arm\n")  # fmt: skip
        # A step name and a script line aren't a build targeting Windows on ARM: the diff still stands.
        self.assertEqual(fixes.analyze_bundle(bundle({".github/workflows/w.yml": text}))["change"], "diff")

    def test_only_open_prs_that_change_the_wheel_build_count(self):
        text = (FIXTURES / "cibw_matrix.yml").read_text(encoding="utf-8")
        pr = {"title": "Windows ARM64", "url": "https://github.com/owner/repo/pull/9", "state": "open",
              "kind": "pull request", "number": 9}  # fmt: skip
        tests = "name: Tests\non: [push]\njobs:\n  test:\n    runs-on: windows-11-arm\n    steps:\n      - run: pytest\n"
        script = text.replace("    steps:\n", "    steps:\n      - run: python build/build.py --arch arm64\n", 1)
        cases = [
            ({**pr, "bot": True, "files": [".github/workflows/w.yml"]}, False, text),  # a bot's sync
            ({**pr, "files": ["tensorflow/lite/CMakeLists.txt"]}, False, text),  # not the wheel build
            ({**pr, "files": [".github/workflows/w.yml"]}, True, text),  # the builder job's workflow
            ({**pr, "files": [".github/workflows/w.yml"], "draft": True}, False, text),  # a draft
            ({**pr, "files": [".github/workflows/tests.yml"]}, False, text),  # a test-only workflow
            ({**pr, "files": ["build/build.py"]}, False, text),  # a script no wheel job runs
            ({**pr, "files": ["build/build.py"]}, True, script),  # a script the wheel job runs
            ({**pr, "files": ["CMakeLists.txt"]}, True, text),
            ({**pr, "files": ["pyproject.toml"]}, True, text),
            # The path rule: a new workflow or build script that names wheels or Windows ARM64.
            ({**pr, "files": [".github/workflows/build_wheel_windows_arm64.yml"]}, True, text),
            ({**pr, "files": [".github/workflows/windows-arm64.yml"]}, True, text),
            ({**pr, "files": ["ci/scripts/python_wheel_windows_build.bat"]}, True, text),
            ({**pr, "files": ["bazel/BUILD.bazel", ".bazelrc"]}, False, text),  # Bazel only
            ({**pr, "files": [".github/workflows/test.yml"]}, False, text),  # a generic test workflow
            ({**pr, "files": ["packaging/pre_build_script_arm64.sh"]}, False, text),  # ARM64 without Windows
            ({**pr, "files": [".github/workflows/darwin-arm64.yml"]}, False, text),  # "win" inside darwin
            ({**pr, "files": ["dev/tasks/python-wheels/windows.arm64.yml"]}, False, text),  # not one of the folders
        ]
        for item, counted, workflow in cases:
            with self.subTest(item["files"], draft=item.get("draft")):
                files = {".github/workflows/w.yml": workflow, ".github/workflows/tests.yml": tests}
                record = fixes.add_lab(fixes.analyze_bundle({**bundle(files), "related": [dict(item)]}), {})
                self.assertEqual(record["status"] == "proposed", counted)
                if not counted and not item.get("bot") and not item.get("draft"):
                    self.assertTrue(any("changes none of the files this check found" in n for n in record["notes"]))

    def test_no_pushes_alone_isnt_unmaintained_with_an_open_pr_or_a_maintainer_comment(self):
        text = (FIXTURES / "cibw_matrix.yml").read_text(encoding="utf-8")
        old = bundle({".github/workflows/w.yml": text})
        old["repo"] = {**old["repo"], "pushed_at": "2024-01-01T00:00:00Z"}
        old["fetched"] = "2026-11-28T00:00:00+00:00"
        self.assertEqual(fixes.analyze_bundle({**old, "maintainer_activity": "2026-05-01"})["change"], "diff")
        pr = {"title": "Windows ARM64", "url": "https://github.com/owner/repo/pull/9", "state": "open",
              "kind": "pull request", "number": 9, "files": [".github/workflows/w.yml"]}  # fmt: skip
        self.assertEqual(fixes.analyze_bundle({**old, "related": [pr]})["change"], "diff")

    def test_no_instruction_without_grounds(self):
        hosted = (
            (FIXTURES / "cibw_matrix.yml")
            .read_text(encoding="utf-8")
            .replace("- windows-latest", "- blacksmith-8vcpu-windows-2025")
        )
        record = fixes.analyze_bundle(bundle({".github/workflows/w.yml": hosted}))
        self.assertIn("not one of GitHub's hosted Windows runners", record["summary"])
        computed = (
            (FIXTURES / "cibw_matrix.yml")
            .read_text(encoding="utf-8")
            .replace(
                "    strategy:\n      matrix:\n        # One job per runner\n        os:\n          - ubuntu-latest\n"
                "          - ubuntu-24.04-arm\n          - windows-latest\n          - macos-14\n",
                "    needs: plan\n    strategy:\n      matrix: ${{ fromJson(needs.plan.outputs.matrix) }}\n",
            )
            .replace(
                "jobs:\n",
                "jobs:\n  plan:\n    runs-on: ubuntu-latest\n    steps:\n      - run: python3 .github/plan.py\n",
            )
        )
        record = fixes.analyze_bundle(bundle({".github/workflows/w.yml": computed}))
        self.assertEqual(record["change"], "manual")
        self.assertIn("come from `.github/plan.py`", record["summary"])
        self.assertNotIn("add windows-11-arm", record["summary"])

    def test_licence_words_follow_the_metadata(self):
        mixed = {"license": "Apache-2.0 AND LicenseRef-LiveKit-Model",
                 "classifiers": "License :: OSI Approved :: Apache Software License License :: Other/Proprietary License",
                 "has_sdist": False, "repo_linked": False}  # fmt: skip
        self.assertIn("binaries only", fixes.vendor_block(mixed))
        self.assertNotIn("proprietary", fixes.vendor_block(mixed))
        self.assertIsNone(fixes.vendor_block({**mixed, "has_sdist": True}))
        self.assertIn(
            "proprietary licence", fixes.vendor_block({"classifiers": "License :: Other/Proprietary License"})
        )

    def test_one_line_summaries(self):
        self.assertEqual(fixes.one_line("a\n  b\tc"), "a b c")
        self.assertEqual(fixes.snippet("X=1\ncase x86_64-*)\nY=2"), "case x86_64-*)")

    def test_broken_or_bomb_yaml_is_skipped_with_a_note(self):
        bomb = "a: &a [x, x, x, x, x, x, x, x, x]\n" + "".join(
            f"b{i}: &b{i} [*a, *a, *a, *a, *a, *a, *a, *a]\n" for i in range(10)
        )
        record = fixes.analyze_bundle(
            bundle({".github/workflows/bomb.yml": bomb, ".github/workflows/bad.yml": "jobs: [\n"})
        )
        self.assertEqual(record["change"], "custom")
        self.assertEqual(len(record["notes"]), 2)
        self.assertTrue(any("aliases" in n for n in record["notes"]))

    def test_unusual_line_breaks_give_no_diff(self):
        text = (FIXTURES / "cibw_matrix.yml").read_text(encoding="utf-8").replace("# One job per runner", "# a\rb")
        record = fixes.analyze_bundle(bundle({".github/workflows/w.yml": text}))
        self.assertIsNone(record["diff"])
        self.assertNotEqual(record["change"], "diff")
        crlf = (FIXTURES / "cibw_matrix.yml").read_text(encoding="utf-8").replace("\n", "\r\n")
        record = fixes.analyze_bundle(bundle({".github/workflows/w.yml": crlf}))
        self.assertEqual(record["change"], "diff")  # Windows line endings are fine
        self.assertIn("+          - windows-11-arm\r\n", record["diff"])


class HostileTests(unittest.TestCase):
    def test_hostile_text_stays_text(self):
        related = [{"title": "<script>alert(3)</script> Windows ARM64", "url": "https://github.com/owner/repo/issues/1",
                    "state": "open", "kind": "issue", "number": 1}]  # fmt: skip
        record = fixes.analyze_bundle({**fixture("hostile.yml"), "related": related})
        self.assertEqual(record["change"], "diff")
        self.assertIn("<script>alert(2)</script>", record["diff"])  # raw in the data; the page escapes it
        # The page escapes all of it (test_windows_arm_page.py checks the page with this record too).
        from scripts import build_windows_arm

        data = {"schema": 1, "generated": "2026-11-28T00:00:00+00:00", "fetched": None, "top": 1, "candidates": 1,
                "method": "m", "packages": [{**fixes.add_lab(record, {}), "name": "pkg"}]}  # fmt: skip
        self.assertEqual(fixes.check(data), [])
        page = build_windows_arm.page(data, {}, set())
        self.assertNotIn("<script", page)
        self.assertNotIn("<img", page)
        self.assertIn("&lt;/code&gt;&lt;/pre&gt;&lt;/details&gt;&lt;script&gt;", page)


class CommittedDataTests(unittest.TestCase):
    def test_every_committed_diff_adds_only_the_arm_runner_or_target(self):
        root = Path(__file__).resolve().parent.parent
        data = json.loads((root / "data" / "upstream-fixes.json").read_text(encoding="utf-8"))
        self.assertEqual(fixes.check(data), [])
        for record in data["packages"]:
            if record["diff"]:
                added = [
                    line[1:]
                    for line in record["diff"].split("\n")
                    if line.startswith("+") and not line.startswith("+++")
                ]
                removed = [
                    line[1:]
                    for line in record["diff"].split("\n")
                    if line.startswith("-") and not line.startswith("---")
                ]
                self.assertTrue(added, record["name"])
                self.assertTrue(all(re.search(r"windows-11-arm|aarch64|arm64", line) for line in added), record["name"])
                self.assertLessEqual(len(removed), 1, record["name"])


if __name__ == "__main__":
    unittest.main()
