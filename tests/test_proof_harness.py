"""Offline tests for the proof harness that upstream-proof.yml writes and runs in its prove job: finding the project's
cibuildwheel job, collecting its workflow-level CIBW_ settings, and the outcome. The harness is taken from the
workflow file itself (between <<'PYEOF' and PYEOF), so these test the code the workflow runs. It parses YAML with
PyYAML, so this file runs in the Check workflow's PyYAML step (and is skipped by the plain pytest run)."""

import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = Path(__file__).resolve().parent / "proof_fixtures" / "workflows"


def harness_code():
    workflow = yaml.safe_load((ROOT / ".github/workflows/upstream-proof.yml").read_text(encoding="utf-8"))
    step = next(s for s in workflow["jobs"]["prove"]["steps"] if str(s.get("name", "")).startswith("Build"))
    return step["run"].split("<<'PYEOF'\n", 1)[1].split("\nPYEOF", 1)[0]


def load_harness():
    code = harness_code()
    temp = tempfile.mkdtemp()
    path = Path(temp) / "proof_harness.py"
    path.write_text(code, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("proof_harness", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    shutil.rmtree(temp)
    return module


harness = load_harness()


class EnvTests(unittest.TestCase):
    def project(self, case):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        target = Path(temp.name) / ".github" / "workflows"
        shutil.copytree(WORKFLOWS / case, target)
        return Path(temp.name)

    def test_action_step_with_workflow_job_and_step_env(self):
        match, note = harness.find_job(self.project("action"))
        self.assertIsNone(note)
        self.assertEqual(match[:2], ("wheels.yml", "build_wheels"))
        env, applied, skipped, inputs = harness.collect(*match[2:])
        # Workflow, then job, then step: the job's CIBW_SKIP wins over the workflow's.
        self.assertEqual(env["CIBW_SKIP"], "pp* *-win32")
        self.assertEqual(env["CIBW_TEST_REQUIRES"], "pytest")
        self.assertEqual(env["CIBW_TEST_COMMAND"], "pytest {project}/tests")
        self.assertEqual(env["CIBW_BUILD_VERBOSITY"], "1")
        self.assertEqual(env["CIBW_TEST_SKIP"], "true")
        # Ours stay ours; other names aren't applied; an expression is skipped and named.
        for name in ("CIBW_BUILD", "CIBW_ARCHS_WINDOWS", "NOT_OURS", "CIBW_ENVIRONMENT"):
            self.assertNotIn(name, env)
        self.assertEqual(skipped, ["CIBW_ENVIRONMENT"])
        self.assertEqual(applied, sorted(env))
        self.assertEqual(inputs, {"package-dir": "python", "config-file": "{package}/cibuildwheel.toml"})

    def test_run_step_and_an_install_only_job(self):
        match, note = harness.find_job(self.project("run"))
        self.assertEqual(match[:2], ("release.yml", "builds"))  # the lint job only installs cibuildwheel
        env, applied, skipped, inputs = harness.collect(*match[2:])
        self.assertEqual(env, {"CIBW_BEFORE_BUILD": "pip install cython"})
        self.assertEqual((skipped, inputs), ([], {}))

    def test_two_windows_jobs_are_ambiguous(self):
        match, note = harness.find_job(self.project("ambiguous"))
        self.assertIsNone(match)
        self.assertIn("several jobs run cibuildwheel (a.yml:wheels, b.yml:nightly)", note)

    def test_the_windows_job_wins_over_a_linux_one(self):
        match, note = harness.find_job(self.project("one_windows"))
        self.assertEqual(match[:2], ("a.yml", "wheels"))
        self.assertEqual(harness.collect(*match[2:])[0], {"CIBW_TEST_COMMAND": "pytest"})

    def test_a_single_job_that_isnt_windows_applies_nothing(self):
        project = self.project("one_windows")
        (project / ".github" / "workflows" / "a.yml").unlink()
        match, note = harness.find_job(project)
        self.assertIsNone(match)
        self.assertIn("the only cibuildwheel job isn't a Windows job", note)

    def test_no_workflows(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.assertEqual(harness.find_job(Path(temp.name)), (None, "no workflow job runs cibuildwheel"))

    def test_a_later_expression_removes_an_earlier_value(self):
        workflow = {"env": {"CIBW_TEST_COMMAND": "pytest"}}
        env, applied, skipped, _ = harness.collect(workflow, {}, {"env": {"CIBW_TEST_COMMAND": "${{ matrix.cmd }}"}})
        self.assertEqual((env, skipped), ({}, ["CIBW_TEST_COMMAND"]))

    def test_the_workflow_file_has_no_expression_in_run(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/upstream-proof.yml").read_text(encoding="utf-8"))
        for job in workflow["jobs"].values():
            for step in job.get("steps", []):
                self.assertNotIn("${{", step.get("run", ""), step.get("name"))
        text = (ROOT / ".github/workflows/upstream-proof.yml").read_text(encoding="utf-8")
        self.assertNotIn("GITHUB_ENV", text)
        self.assertIn('PYYAML: "pyyaml==6.0.3"', text)


class OutcomeTests(unittest.TestCase):
    def test_outcomes(self):
        built = ["p-1-cp313-cp313-win_arm64.whl"]
        self.assertEqual(harness.outcome(0, "Testing wheel...", built), "built")
        tests = "Building cp313-win_arm64 wheel\nTesting wheel...\nE assert 1 == 2\ncibuildwheel: Command pytest failed with code 1"
        self.assertEqual(harness.outcome(1, tests, []), "tests failed")
        # The cp313 tests passed, then the cp314 build failed: a build failure, not a test one.
        later = "Testing wheel...\n1 passed\nBuilding cp314-win_arm64 wheel\nerror: link failed"
        self.assertEqual(harness.outcome(1, later, []), "failed")
        self.assertEqual(harness.outcome(1, "error: no build identifiers selected", []), "nothing selected")
        self.assertEqual(harness.outcome(1, "error: link failed", []), "failed")


class FreeThreadedTests(unittest.TestCase):
    def test_the_lab_code_is_copied_unchanged(self):
        import inspect

        from scripts import build_lab

        code = harness_code()
        for function in (build_lab.wheel_modules, build_lab.wheel_names):
            self.assertIn(inspect.getsource(function), code)
        self.assertEqual(harness.IMPORT_CHECK, build_lab.IMPORT_CHECK)
        self.assertEqual(harness.GIL_MODULE.pattern, build_lab.GIL_MODULE.pattern)
        self.assertEqual(harness.MAX_EXTENSIONS, build_lab.MAX_EXTENSIONS)

    def test_the_linux_job_is_picked_for_free_threaded(self):
        project = EnvTests.project(self, "one_windows")
        match, note = harness.find_job(project, "linux")
        self.assertEqual(match[:2], ("linux.yml", "linux"))  # a.yml is the Windows one
        self.assertEqual(harness.collect(*match[2:], "freethreaded")[0], {"CIBW_TEST_COMMAND": "linux-only"})
        (project / ".github" / "workflows" / "linux.yml").unlink()
        self.assertIn("the only cibuildwheel job isn't a Linux job", harness.find_job(project, "linux")[1])

    def test_enable_keeps_theirs_but_cpython_freethreading(self):
        step = {"env": {"CIBW_ENABLE": "pypy cpython-freethreading cpython-prerelease"}}
        env, applied, _, _ = harness.collect({}, {}, step, "freethreaded")
        self.assertEqual(env["CIBW_ENABLE"], "pypy cpython-prerelease")
        env, _, _, _ = harness.collect({}, {}, {"env": {"CIBW_ENABLE": "cpython-freethreading"}}, "freethreaded")
        self.assertNotIn("CIBW_ENABLE", env)
        env, _, _, _ = harness.collect({}, {}, step)  # win_arm64: as before
        self.assertEqual(env["CIBW_ENABLE"], "pypy cpython-freethreading cpython-prerelease")

    def test_free_threaded_outcome_needs_a_cp314t_linux_wheel(self):
        ft = ["p-1-cp314-cp314t-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl"]
        self.assertEqual(harness.outcome(0, "", ft, "freethreaded"), "built")
        self.assertEqual(harness.outcome(0, "", ["p-1-cp314-cp314-manylinux_2_28_x86_64.whl"], "freethreaded"), "failed")
        self.assertEqual(harness.outcome(0, "", ft), "failed")  # not a win_arm64 wheel

    def test_the_workflow_wiring(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/upstream-proof.yml").read_text(encoding="utf-8"))
        target = workflow[True]["workflow_dispatch"]["inputs"]["target"]
        self.assertEqual((target["options"], target["default"]), (["win_arm64", "freethreaded"], "win_arm64"))
        prove = workflow["jobs"]["prove"]
        self.assertEqual(prove["runs-on"], "${{ matrix.runner }}")
        plan = workflow["jobs"]["plan"]["steps"][0]["run"]
        self.assertIn('runners = {"win_arm64": "windows-11-arm", "freethreaded": "ubuntu-24.04"}', plan)
        ft = [s for s in prove["steps"] if s.get("id") == "ft"]
        self.assertEqual(ft[0]["with"], {"python-version": "3.14t"})
        for step in prove["steps"]:
            if "uses" in step:
                self.assertRegex(step["uses"], r"@[0-9a-f]{40}$")
        build = next(s for s in prove["steps"] if str(s.get("name", "")).startswith("Build"))
        self.assertNotIn("CIBW_BUILD", build["env"])  # the harness sets it from the target
        self.assertEqual(harness.TARGETS["freethreaded"]["build"], "cp314t-*")
        self.assertEqual(harness.TARGETS["win_arm64"]["build"], "cp313-* cp314-*")


if __name__ == "__main__":
    unittest.main()
