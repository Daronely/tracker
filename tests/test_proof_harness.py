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


def load_harness():
    workflow = yaml.safe_load((ROOT / ".github/workflows/upstream-proof.yml").read_text(encoding="utf-8"))
    step = next(s for s in workflow["jobs"]["prove"]["steps"] if str(s.get("name", "")).startswith("Build"))
    code = step["run"].split("<<'PYEOF'\n", 1)[1].split("\nPYEOF", 1)[0]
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


if __name__ == "__main__":
    unittest.main()
