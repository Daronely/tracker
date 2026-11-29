"""Offline tests for record_proofs.py and the proofs on the Windows on ARM fixes page. The fixtures in
tests/proof_fixtures/ are run 46168885121's metadata, jobs, the plan and prove jobs' log lines that matter, and its
result.json (soxr at ec8649f), with the workflow-settings fields the harness now writes added to that result.json. No network: a fake stands in for `gh`."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

from scripts import build_upstream_fixes, build_windows_arm, record_proofs
from table_checks import check_tables

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "proof_fixtures"
RUN = 46168885121
SHA = "ec8649ffc8960cfac8e817da1a6d23bca9290b4c"
OTHER = "0123456789abcdef0123456789abcdef01234567"


class FakeGh:
    """gh answered from the fixtures, with changes a test makes."""

    def __init__(self):
        self.runs = {}
        self.add(RUN)

    def add(self, run_id, **changes):
        run = json.loads((FIXTURES / "run.json").read_text(encoding="utf-8"))
        run.update({"id": run_id, "html_url": f"https://github.com/wheelgap/tracker/actions/runs/{run_id}"})
        entry = {
            "run": run,
            "jobs": json.loads((FIXTURES / "jobs.json").read_text(encoding="utf-8")),
            "plan": (FIXTURES / "plan.log").read_text(encoding="utf-8"),
            "prove": (FIXTURES / "prove.log").read_text(encoding="utf-8"),
            "result": (FIXTURES / "result.json").read_text(encoding="utf-8"),
        }
        for key, value in changes.items():
            if key in ("run",):
                entry["run"].update(value)
            else:
                entry[key] = value
        self.runs[run_id] = entry
        return entry

    def run(self, run_id):
        return copy.deepcopy(self.runs[run_id]["run"])

    def jobs(self, run_id):
        return copy.deepcopy(self.runs[run_id]["jobs"])

    def log(self, run_id, job_id):
        entry = self.runs[run_id]
        plan = next(j["id"] for j in entry["jobs"] if j["name"] == "plan")
        return entry["plan"] if job_id == plan else entry["prove"]

    def download(self, run_id, name, into):
        assert name == "proof-0"
        (into / "result.json").write_text(self.runs[run_id]["result"], encoding="utf-8")


def projects(value):
    """The fixture plan log with another PROJECTS input."""
    log = (FIXTURES / "plan.log").read_text(encoding="utf-8")
    return log.replace(f"PROJECTS: dofuuz/python-soxr@{SHA}", f"PROJECTS: {value}")


class RecordTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name) / "upstream-proofs.json"

    def record(self, gh, *ids):
        return record_proofs.main(["--data", str(self.data), *map(str, ids)], gh=gh)

    def proofs(self):
        return json.loads(self.data.read_text(encoding="utf-8"))["proofs"]

    def test_a_single_project_run_is_recorded(self):
        self.assertEqual(self.record(FakeGh(), RUN), 0)
        (proof,) = self.proofs()
        self.assertEqual(proof["key"], f"dofuuz/python-soxr@{SHA}")
        self.assertEqual((proof["outcome"], proof["tests_ran"], proof["tests_passed"]), ("built", True, True))
        self.assertEqual(proof["run_url"], f"https://github.com/wheelgap/tracker/actions/runs/{RUN}")
        self.assertIsNone(proof["pr"])
        self.assertEqual(record_proofs.check(json.loads(self.data.read_text(encoding="utf-8"))), [])

    def test_a_multi_project_run_is_refused(self):
        gh = FakeGh()
        gh.add(2, plan=projects(f"dofuuz/python-soxr@{SHA},a/b@{OTHER}"))
        self.assertEqual(self.record(gh, 2), 1)
        self.assertFalse(self.data.exists())  # nothing written

    def test_a_sha_mismatch_is_refused(self):
        gh = FakeGh()
        result = json.loads((FIXTURES / "result.json").read_text(encoding="utf-8"))
        gh.add(3, result=json.dumps({**result, "sha": OTHER}))
        self.assertEqual(self.record(gh, 3), 1)
        # The prove job's own log must show the checkout of the planned commit too.
        gh.add(4, prove=(FIXTURES / "prove.log").read_text(encoding="utf-8").replace(SHA, OTHER))
        self.assertEqual(self.record(gh, 4), 1)
        self.assertFalse(self.data.exists())

    def test_other_runs_are_refused(self):
        cases = {
            "another workflow": {"run": {"path": ".github/workflows/scan.yml"}},
            "another branch": {"run": {"head_branch": "evil"}},
            "cancelled": {"run": {"conclusion": "cancelled"}},
            "forged result fields": {"result": json.dumps({"outcome": "built"})},
            "built without wheels": {
                "result": json.dumps(
                    {**json.loads((FIXTURES / "result.json").read_text()), "wheels": [], "arm64_wheels": 0}
                )
            },
            "two PROJECTS lines": {"plan": projects(f"dofuuz/python-soxr@{SHA}") * 2},
        }
        for i, (why, changes) in enumerate(cases.items(), start=10):
            with self.subTest(why):
                gh = FakeGh()
                gh.add(i, **changes)
                self.assertEqual(self.record(gh, i), 1)
        self.assertFalse(self.data.exists())

    def test_a_newer_run_replaces_an_older_one(self):
        gh = FakeGh()
        result = json.loads((FIXTURES / "result.json").read_text(encoding="utf-8"))
        gh.add(5, plan=projects(f"dofuuz/python-soxr@{SHA}#36"), run={"run_started_at": "2026-11-28T18:00:00Z"},
               result=json.dumps({**result, "exit_code": 1, "wheels": [], "arm64_wheels": 0, "tests_passed": False,
                                  "outcome": "failed"}))  # fmt: skip
        gh.add(6, plan=projects(f"dofuuz/python-soxr@{SHA}#36"), run={"run_started_at": "2026-11-29T09:00:00Z"})
        self.assertEqual(self.record(gh, 5), 0)
        self.assertEqual(self.record(gh, 6), 0)
        self.assertEqual(self.record(gh, 5), 0)  # recording the older one again doesn't bring it back
        proofs = {p["key"]: p for p in self.proofs()}
        self.assertEqual(list(proofs), ["dofuuz/python-soxr#36"])
        self.assertEqual((proofs["dofuuz/python-soxr#36"]["run_id"], proofs["dofuuz/python-soxr#36"]["outcome"]),
                         (6, "built"))  # fmt: skip

    def test_the_pytest_summary_comes_from_the_result_or_the_log(self):
        gh = FakeGh()
        prove = (FIXTURES / "prove.log").read_text(encoding="utf-8") + (
            "dofuuz/python-soxr\tUNKNOWN STEP\t2026-11-28T17:12:00.0000000Z ===== 390 passed in 5.24s =====\n"
        )
        gh.add(20, prove=prove)
        self.assertEqual(self.record(gh, 20), 0)
        self.assertEqual(self.proofs()[0]["tests_summary"], "===== 390 passed in 5.24s =====")
        result = json.loads((FIXTURES / "result.json").read_text(encoding="utf-8"))
        gh.add(21, result=json.dumps({**result, "tests_summary": "== 7 passed in 1.00s =="}),
               run={"run_started_at": "2026-11-29T00:00:00Z"})  # fmt: skip
        self.assertEqual(self.record(gh, 21), 0)
        self.assertEqual(self.proofs()[0]["tests_summary"], "== 7 passed in 1.00s ==")
        gh.add(22, result=json.dumps({**result, "tests_summary": "<script>"}))
        self.assertEqual(self.record(gh, 22), 1)

    def test_rejected_or_empty_runs_are_skipped_not_recorded(self):
        gh = FakeGh()
        jobs = json.loads((FIXTURES / "jobs.json").read_text(encoding="utf-8"))
        gh.add(30, jobs=[{**j, "conclusion": "failure"} if j["name"] == "plan" else j for j in jobs])
        result = json.loads((FIXTURES / "result.json").read_text(encoding="utf-8"))
        gh.add(31, result=json.dumps({**result, "exit_code": 1, "wheels": [], "arm64_wheels": 0, "tests_ran": False,
                                      "tests_passed": False, "outcome": "nothing selected"}))  # fmt: skip
        self.assertEqual(self.record(gh, 30, 31, RUN), 0)
        self.assertEqual([p["run_id"] for p in self.proofs()], [RUN])

    def test_a_harness_limit_is_noted(self):
        gh = FakeGh()
        result = json.loads((FIXTURES / "result.json").read_text(encoding="utf-8"))
        prove = (FIXTURES / "prove.log").read_text(encoding="utf-8") + (
            "x\ty\t2026-11-28T17:12:00.0000000Z error: Multiple top-level packages discovered in a flat-layout: "
            "['a', 'b'].\n"
        )
        gh.add(40, prove=prove, result=json.dumps({**result, "exit_code": 1, "wheels": [], "arm64_wheels": 0,
                                                   "tests_ran": False, "tests_passed": False, "outcome": "failed"}))  # fmt: skip
        self.assertEqual(self.record(gh, 40), 0)
        self.assertEqual(self.proofs()[0]["note"], "subfolder")
        page = build_windows_arm.page(data(row(related=[])), {}, set(), [])
        self.assertNotIn("subfolder", page)
        self.assertEqual(build_windows_arm.proof_words(self.proofs()[0]), "not tested: the package is in a subfolder")

    def test_the_new_harness_fields_and_tests_failed(self):
        gh = FakeGh()
        result = json.loads((FIXTURES / "result.json").read_text(encoding="utf-8"))
        fields = {"workflow_job": "wheels.yml:build_wheels", "workflow_env_applied": ["CIBW_TEST_COMMAND"],
                  "skipped_env": ["CIBW_ENVIRONMENT"], "workflow_inputs": ["package-dir"], "workflow_note": None}  # fmt: skip
        failed = {**result, **fields, "exit_code": 1, "wheels": [], "arm64_wheels": 0, "tests_passed": False,
                  "outcome": "tests failed"}  # fmt: skip
        gh.add(50, result=json.dumps(failed))
        self.assertEqual(self.record(gh, 50), 0)
        (proof,) = self.proofs()
        self.assertEqual(
            (proof["harness"], proof["outcome"], proof["workflow_job"]), (2, "tests failed", "wheels.yml:build_wheels")
        )
        self.assertEqual(proof["skipped_env"], ["CIBW_ENVIRONMENT"])
        self.assertEqual(build_windows_arm.proof_words(proof), "built, but its test step failed on ARM64")
        bad = {
            "a name that isn't CIBW_": {**failed, "workflow_env_applied": ["PATH"]},
            "only some new fields": {k: v for k, v in failed.items() if k != "skipped_env"},
            "a job ref that isn't file:job": {**failed, "workflow_job": "<b>"},
            "tests failed without tests": {**failed, "tests_ran": False},
            "no job and no note": {**failed, "workflow_job": None},
        }
        for i, (why, value) in enumerate(bad.items(), start=51):
            with self.subTest(why):
                gh.add(i, result=json.dumps(value))
                self.assertEqual(self.record(gh, i), 1)
        skipped_test = proof | {"outcome": "built", "tests_ran": False, "tests_passed": False,
                                "skipped_env": ["CIBW_TEST_COMMAND"]}  # fmt: skip
        self.assertIn("uses a workflow expression", build_windows_arm.proof_words(skipped_test))

    def test_old_harness_runs_are_refused(self):
        gh = FakeGh()
        result = json.loads((FIXTURES / "result.json").read_text(encoding="utf-8"))
        old = {k: v for k, v in result.items() if k not in record_proofs.WORKFLOW_KEYS}
        gh.add(60, result=json.dumps(old))
        self.assertEqual(self.record(gh, 60), 1)
        self.assertFalse(self.data.exists())
        self.assertTrue(record_proofs.check({"schema": 1, "proofs": [proof(harness=1)]}))

    def test_a_deeply_nested_result_is_refused_and_keep_going_records_the_rest(self):
        # One upstream's result.json nested deep enough to overflow the parser must not stop the night's record.
        gh = FakeGh()
        gh.add(7, result="[" * 100000 + "]" * 100000)
        self.assertEqual(self.record(gh, 7), 1)
        self.assertFalse(self.data.exists())
        code = record_proofs.main(["--data", str(self.data), "--keep-going", str(RUN), "7"], gh=gh)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.proofs()), 1)

    def test_bad_run_ids_are_usage_errors(self):
        self.assertEqual(record_proofs.main(["--data", str(self.data), "12; rm"], gh=FakeGh()), 2)


FT_WHEEL = "pkg-1.0-cp314-cp314t-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl"


def ft_run(gh, run_id, **result_changes):
    """A free-threaded run: the plan's TARGET line, a prove job on ubuntu-24.04, and a result with the GIL fields."""
    result = json.loads((FIXTURES / "result.json").read_text(encoding="utf-8"))
    del result["arm64_wheels"]
    result.update({"target": "freethreaded", "runner": "ubuntu-24.04", "wheels": [FT_WHEEL], "cp314t_wheels": 1,
                   "import_check": "ok", "gil_enabled_after_import": False, "gil_module": None,
                   "extensions_total": 2, "extensions_checked": 2, **result_changes})  # fmt: skip
    plan = (FIXTURES / "plan.log").read_text(encoding="utf-8")
    line = next(x for x in plan.splitlines() if "  PROJECTS: " in x)
    plan = plan.replace(line, line + "\n" + line.split("  PROJECTS: ")[0] + "  TARGET: freethreaded")
    jobs = json.loads((FIXTURES / "jobs.json").read_text(encoding="utf-8"))
    for job in jobs:
        if job["name"] not in ("plan", "summary"):
            job["labels"] = ["ubuntu-24.04"]
    return gh.add(run_id, plan=plan, jobs=jobs, result=json.dumps(result))


class FreeThreadedRecordTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name) / "upstream-proofs.json"

    def record(self, gh, *ids):
        return record_proofs.main(["--data", str(self.data), *map(str, ids)], gh=gh)

    def test_a_free_threaded_run_is_recorded_apart_from_windows(self):
        gh = FakeGh()
        ft_run(gh, 70)
        self.assertEqual(self.record(gh, RUN, 70), 0)
        proofs = {p["key"]: p for p in json.loads(self.data.read_text(encoding="utf-8"))["proofs"]}
        self.assertEqual(set(proofs), {f"dofuuz/python-soxr@{SHA}", f"freethreaded:dofuuz/python-soxr@{SHA}"})
        ft = proofs[f"freethreaded:dofuuz/python-soxr@{SHA}"]
        self.assertEqual((ft["target"], ft["cp314t_wheels"], ft["gil_enabled_after_import"]), ("freethreaded", 1, False))
        self.assertNotIn("arm64_wheels", ft)
        self.assertEqual(proofs[f"dofuuz/python-soxr@{SHA}"]["target"], "win_arm64")
        from scripts import build_free_threaded

        self.assertEqual(build_free_threaded.proof_words(ft),
                         "builds for 3.14t, its own tests pass, and importing it keeps the GIL off")  # fmt: skip
        on = ft | {"gil_enabled_after_import": True, "gil_module": "soxr.cysoxr"}
        self.assertEqual(build_free_threaded.proof_words(on), "builds for 3.14t, its own tests pass, but importing it "
                         "turns the GIL back on (module soxr.cysoxr)")  # fmt: skip
        # Some extension modules couldn't be imported: no claim about the ones that weren't measured.
        part = ft | {"extensions_total": 5, "extensions_checked": 3}
        self.assertEqual(build_free_threaded.proof_words(part), "builds for 3.14t, its own tests pass, and importing "
                         "it keeps the GIL off for 3 of 5 extension modules (the rest couldn't be imported)")  # fmt: skip
        none = ft | {"extensions_checked": 0, "gil_enabled_after_import": None}
        self.assertIn("none of its extension modules could be imported, so the GIL wasn't measured",
                      build_free_threaded.proof_words(none))  # fmt: skip
        # Each page shows only its own target's proofs.
        record = row(related=[])
        self.assertEqual([p["target"] for p in build_windows_arm.proofs_for(record | {"repo": "dofuuz/python-soxr"},
                                                                          list(proofs.values()))], ["win_arm64"])  # fmt: skip

    def test_the_gil_fields_are_validated(self):
        bad = {
            "a module while the GIL stayed off": {"gil_module": "pkg.mod"},
            "a GIL answer without a good import": {"import_check": "install failed"},
            "no import check after a build": {"import_check": None, "gil_enabled_after_import": None},
            "a module name with markup": {"gil_enabled_after_import": True, "gil_module": "<b>"},
            "an unknown import check": {"import_check": "maybe", "gil_enabled_after_import": None},
            "more checked than shipped": {"extensions_checked": 3},
            "a GIL answer with nothing measured": {"extensions_checked": 0},
            "no GIL answer after a measured import": {"gil_enabled_after_import": None},
            "counts without an import": {"import_check": "install failed", "gil_enabled_after_import": None},
            "the wrong runner": {"runner": "windows-11-arm"},
            "a Windows count": {"arm64_wheels": 0},
            "a count that doesn't match": {"cp314t_wheels": 2},
            "the wrong target": {"target": "win_arm64"},
        }
        for i, (why, changes) in enumerate(bad.items(), start=80):
            with self.subTest(why):
                gh = FakeGh()
                ft_run(gh, i, **changes)
                self.assertEqual(self.record(gh, i), 1)
        self.assertFalse(self.data.exists())

    def test_the_prove_job_must_run_on_ubuntu(self):
        gh = FakeGh()
        entry = ft_run(gh, 90)
        for job in entry["jobs"]:
            if job["name"] not in ("plan", "summary"):
                job["labels"] = ["windows-11-arm"]
        self.assertEqual(self.record(gh, 90), 1)
        del next(j for j in entry["jobs"] if j["name"] not in ("plan", "summary"))["labels"]
        self.assertEqual(self.record(gh, 90), 1)  # a free-threaded run needs the labels

    def test_a_windows_result_with_the_new_fields(self):
        gh = FakeGh()
        result = json.loads((FIXTURES / "result.json").read_text(encoding="utf-8"))
        new = {**result, "target": "win_arm64", "import_check": None, "gil_enabled_after_import": None, "gil_module": None,
               "extensions_total": None, "extensions_checked": None}
        gh.add(91, result=json.dumps(new))
        self.assertEqual(self.record(gh, 91), 0)
        gh.add(92, result=json.dumps({**new, "gil_enabled_after_import": False}))
        self.assertEqual(self.record(gh, 92), 1)
        entry = ft_run(gh, 93)
        gh.add(94, plan=entry["plan"].replace("TARGET: freethreaded", "TARGET: riscv"))
        self.assertEqual(self.record(gh, 94), 1)  # an unknown target
        gh.add(95, plan=entry["plan"].replace("TARGET: freethreaded", "TARGET: win_arm64"))
        self.assertEqual(self.record(gh, 95), 0)  # the Windows result, with its target named
        self.assertEqual(json.loads(self.data.read_text(encoding="utf-8"))["proofs"][0]["target"], "win_arm64")

    def test_a_failed_ft_build_has_no_import_check(self):
        gh = FakeGh()
        ft_run(gh, 96, exit_code=1, wheels=[], cp314t_wheels=0, tests_passed=False, outcome="failed",
               import_check=None, gil_enabled_after_import=None, extensions_total=None,
               extensions_checked=None)  # fmt: skip
        self.assertEqual(self.record(gh, 96), 0)
        (proof,) = json.loads(self.data.read_text(encoding="utf-8"))["proofs"]
        from scripts import build_free_threaded

        self.assertEqual(build_free_threaded.proof_words(proof),
                         "didn't build for 3.14t with its cibuildwheel settings alone")  # fmt: skip


def proof(**changes):
    base = {
        "key": "", "target": "win_arm64", "repo": "owner/repo", "pr": 36, "sha": OTHER, "dir": ".", "run_id": 7,
        "run_url": "https://github.com/wheelgap/tracker/actions/runs/7", "date": "2026-11-28T17:00:00Z",
        "outcome": "built", "arm64_wheels": 1, "tests_ran": True, "tests_passed": True, "seconds": 100,
        "cibuildwheel": "4.3.5", "tests_summary": "=== 352 passed in 4.03s ===", "note": None, "harness": 2,
        "workflow_job": "wheels.yml:build", "workflow_env_applied": ["CIBW_TEST_COMMAND"], "skipped_env": [],
        "workflow_note": None,
    }  # fmt: skip
    base.update(changes)
    base["key"] = record_proofs.key(base["repo"], base["pr"], base["sha"], base["target"])
    return base


def row(name="pkg", related=None):
    record = {
        "rank": 1, "name": name, "version": "1.0", "repo": "owner/repo", "repo_url": "https://github.com/owner/repo",
        "sha": OTHER, "default_branch": "main", "archived": False, "builder": "cibuildwheel", "builder_version": None,
        "needs_builder": None, "workflow": None, "workflow_url": None, "job": None, "change": "manual",
        "summary": "s", "notes": [], "diff": None, "evidence": [],
        "related": related if related is not None else [
            {"title": "Add Windows ARM64 build", "url": "https://github.com/owner/repo/pull/36", "state": "open",
             "kind": "pull request", "number": 36},
            {"title": "Add Windows ARM64 build again", "url": "https://github.com/owner/repo/pull/40", "state": "open",
             "kind": "pull request", "number": 40},
        ],
    }  # fmt: skip
    return build_upstream_fixes.add_lab(record, {})


def data(*records):
    return {"schema": 1, "generated": "2026-11-28T18:00:00+00:00", "fetched": None, "top": len(records),
            "candidates": 310, "method": "m", "packages": list(records)}  # fmt: skip


class PageTests(unittest.TestCase):
    def test_proof_cells_and_the_verified_count(self):
        proofs = [
            proof(),
            proof(pr=40, run_id=8, run_url="https://github.com/wheelgap/tracker/actions/runs/8", outcome="failed",
                  arm64_wheels=0, tests_ran=False, tests_passed=False),
            proof(pr=None, run_id=9, run_url="https://github.com/wheelgap/tracker/actions/runs/9", tests_ran=False,
                  tests_passed=False),
            proof(repo="someone/else", pr=1),  # not linked from the page
        ]  # fmt: skip
        page = build_windows_arm.page(data(row()), {}, set(), proofs)
        self.assertIn("PR #36: built, and its own tests passed (352 passed) (", page)
        self.assertIn("PR #40: didn&#x27;t build with its cibuildwheel settings alone (", page)
        self.assertNotIn("PR #40: build failed", page)
        self.assertIn(
            f"default branch at {OTHER[:7]}: built; tests not run (no test-command found in its pyproject, "
            "cibuildwheel.toml or workflow)",
            page,
        )
        self.assertIn('href="https://github.com/wheelgap/tracker/actions/runs/8"', page)
        self.assertIn("<strong>1 of the 2 open Windows on ARM pull requests</strong>", page)
        self.assertIn("<title>Windows on ARM: where the top Python packages stand</title>", page)
        self.assertIn(
            "Of the top 1, 1 has an open pull request that adds it; 1 of those builds on a real windows-11-arm runner "
            "with the project&#x27;s own build settings (its cibuildwheel or maturin configuration; other workflow "
            "steps aren&#x27;t run), and 1 of those passes its own tests there, as "
            "the run reported.",
            page,
        )
        # Without proofs: the lede says nothing about building, and there's no proof column or count.
        empty = build_windows_arm.page(data(row()), {}, set(), [])
        self.assertIn("Of the top 1, 1 has an open pull request that adds it. For each", empty)
        self.assertNotIn("of those build", empty)
        self.assertNotIn("Proof on windows-11-arm", empty)
        self.assertNotIn("open Windows on ARM pull requests</strong>", empty)
        check_tables(empty)
        # Not folded: the "(how)" link lands on it open, with no script.
        self.assertIn('<section aria-labelledby="proofs"><h2 id="proofs">How a proof is run</h2>', page)
        self.assertIn('(<a href="#proofs">how</a>)', page)
        self.assertNotIn('<details class="fold" id="proofs">', page)
        self.assertEqual(page.count('id="proofs"'), 1)
        self.assertIn("CPython 3.13 and 3.14 only", page)
        check_tables(page)
        # No open PRs linked: no headline line.
        self.assertNotIn(
            "open Windows on ARM pull requests</strong>",
            build_windows_arm.page(data(row(related=[])), {}, set(), proofs),
        )

    def test_proof_values_are_escaped(self):
        evil = proof(repo="owner/repo", sha=OTHER, cibuildwheel="<script>", date="<b>x</b>")
        page = build_windows_arm.page(data(row()), {}, set(), [evil])
        self.assertNotIn("<b>x</b>", page)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", page)
        # A run URL that isn't ours isn't linked.
        bad = proof(run_url="javascript:alert(1)")
        self.assertNotIn("javascript:", build_windows_arm.page(data(row()), {}, set(), [bad]))
        self.assertTrue(record_proofs.check({"schema": 1, "proofs": [bad]}))

    def test_a_bad_proofs_file_is_left_out(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "p.json"
            path.write_text(json.dumps({"schema": 1, "proofs": [{"key": 1}]}), encoding="utf-8")
            self.assertEqual(build_windows_arm.read_proofs(path), [])
            self.assertEqual(build_windows_arm.read_proofs(Path(temp) / "missing.json"), [])

    def test_committed_proofs_pass_and_render(self):
        committed = json.loads((ROOT / "data" / "upstream-proofs.json").read_text(encoding="utf-8"))
        self.assertEqual(record_proofs.check(committed), [])
        self.assertTrue(all(p["harness"] == 2 for p in committed["proofs"]))
        with tempfile.TemporaryDirectory() as temp:
            path = build_windows_arm.build(ROOT / "data" / "upstream-fixes.json", ROOT / "data" / "builds.json",
                                           ROOT / "data" / "coverage.json", Path(temp),
                                           ROOT / "data" / "upstream-proofs.json")  # fmt: skip
            page = path.read_text(encoding="utf-8")
        self.assertIn("open pull request that adds it", page)
        check_tables(page)


def maturin_run(gh, run_id, target="win_arm64", builder_line="maturin", **result_changes):
    """A maturin run: the plan's BUILDER line (and TARGET for freethreaded), and a result in the harness's maturin
    shape (tests never run)."""
    result = json.loads((FIXTURES / "result.json").read_text(encoding="utf-8"))
    del result["cibuildwheel"]
    result.update({"target": target, "builder": "maturin", "maturin": "1.16.0", "rustc": "1.99.0",
                   "tests_ran": False, "tests_passed": False, "tests_summary": None,
                   "tests_note": "maturin projects' tests aren't run", "workflow_job": "release.yml:windows",
                   "workflow_env_applied": ["RUSTFLAGS"], "skipped_env": ["PYO3_X"], "workflow_inputs": ["args"],
                   "workflow_args_applied": ["--release"], "skipped_args": ["--features"],
                   "workflow_inputs_unused": ["sccache", "target"], "import_check": None,
                   "gil_enabled_after_import": None, "gil_module": None, "extensions_total": None,
                   "extensions_checked": None})  # fmt: skip
    if target == "freethreaded":
        del result["arm64_wheels"]
        result.update({"runner": "ubuntu-24.04", "wheels": [FT_WHEEL], "cp314t_wheels": 1, "import_check": "ok",
                       "gil_enabled_after_import": False, "extensions_total": 1, "extensions_checked": 1})  # fmt: skip
    result.update(result_changes)
    plan = (FIXTURES / "plan.log").read_text(encoding="utf-8")
    line = next(x for x in plan.splitlines() if "  PROJECTS: " in x)
    prefix = line.split("  PROJECTS: ")[0]
    extra = ([f"{prefix}  TARGET: {target}"] if target != "win_arm64" else []) + (
        [f"{prefix}  BUILDER: {builder_line}"] if builder_line is not None else [])
    plan = plan.replace(line, "\n".join([line, *extra]))
    jobs = json.loads((FIXTURES / "jobs.json").read_text(encoding="utf-8"))
    if target == "freethreaded":
        for job in jobs:
            if job["name"] not in ("plan", "summary"):
                job["labels"] = ["ubuntu-24.04"]
    return gh.add(run_id, plan=plan, jobs=jobs, result=json.dumps(result))


class MaturinRecordTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name) / "upstream-proofs.json"

    def record(self, gh, *ids):
        return record_proofs.main(["--data", str(self.data), *map(str, ids)], gh=gh)

    def proofs(self):
        return {p["key"]: p for p in json.loads(self.data.read_text(encoding="utf-8"))["proofs"]}

    def test_maturin_runs_are_recorded_with_their_own_fields(self):
        gh = FakeGh()
        maturin_run(gh, 200)
        maturin_run(gh, 201, "freethreaded")
        self.assertEqual(self.record(gh, 200, 201), 0)
        proofs = self.proofs()
        windows, ft = proofs[f"dofuuz/python-soxr@{SHA}"], proofs[f"freethreaded:dofuuz/python-soxr@{SHA}"]
        self.assertEqual((windows["builder"], windows["maturin"], windows["rustc"]), ("maturin", "1.16.0", "1.99.0"))
        self.assertEqual((windows["tests_ran"], windows["tests_passed"]), (False, False))
        self.assertEqual(windows["skipped_args"], ["--features"])
        self.assertNotIn("cibuildwheel", windows)
        self.assertEqual((ft["builder"], ft["gil_enabled_after_import"]), ("maturin", False))
        self.assertEqual(record_proofs.check(json.loads(self.data.read_text(encoding="utf-8"))), [])
        # A cibuildwheel result that names its builder is recorded as before.
        gh = FakeGh()
        result = json.loads((FIXTURES / "result.json").read_text(encoding="utf-8"))
        gh.add(202, result=json.dumps({**result, "builder": "cibuildwheel"}))
        self.assertEqual(self.record(gh, 202), 0)
        self.assertEqual(self.proofs()[f"dofuuz/python-soxr@{SHA}"]["run_id"], 202)

    def test_bad_maturin_runs_are_refused(self):
        cases = {
            "the plan says cibuildwheel": {"builder_line": None},
            "an unknown builder": {"builder_line": "custom"},
            "tests said to have run": {"tests_ran": True},
            "tests said to have passed": {"tests_passed": True},
            "a pytest summary": {"tests_summary": "=== 3 passed in 1.0s ==="},
            "another note": {"tests_note": "<b>passed</b>"},
            "a bad flag": {"skipped_args": ["--features; rm"]},
            "an unknown input": {"workflow_inputs_unused": ["run"]},
            "an input it can't use": {"workflow_inputs": ["manylinux"]},
            "tests failed": {"outcome": "tests failed", "exit_code": 1},
            "a bad maturin version": {"maturin": "<script>"},
            "a bad env name": {"workflow_env_applied": ["lower case"]},
            "the cibuildwheel field": {"cibuildwheel": "4.3.5"},
        }
        for i, (why, changes) in enumerate(cases.items(), start=210):
            with self.subTest(why):
                gh = FakeGh()
                line = changes.pop("builder_line", "maturin")
                maturin_run(gh, i, builder_line=line, **changes)
                self.assertEqual(self.record(gh, i), 1)
        self.assertFalse(self.data.exists())
        # A cibuildwheel run whose result claims maturin, and two BUILDER lines.
        gh = FakeGh()
        result = json.loads((FIXTURES / "result.json").read_text(encoding="utf-8"))
        gh.add(230, result=json.dumps({**result, "builder": "maturin"}))
        self.assertEqual(self.record(gh, 230), 1)
        log = maturin_run(gh, 231)["plan"]
        self.assertEqual(record_proofs.builder_from_log(log), "maturin")
        self.assertEqual(record_proofs.builder_from_log(log.replace("BUILDER: maturin", "BUILDER: ")), "cibuildwheel")
        line = next(x for x in log.splitlines() if "  BUILDER: " in x)
        with self.assertRaises(record_proofs.Refused):
            record_proofs.builder_from_log(log + "\n" + line)

    def test_page_words_for_maturin(self):
        built = proof(builder="maturin", maturin="1.16.0", rustc="1.99.0", tests_ran=False, tests_passed=False,
                      tests_summary=None, tests_note=None, workflow_args_applied=["--release"], skipped_args=[],
                      workflow_inputs_unused=["before-script-linux"])  # fmt: skip
        del built["cibuildwheel"]
        self.assertEqual(record_proofs.check({"schema": 1, "proofs": [built]}), [])
        self.assertEqual(build_windows_arm.proof_words(built),
                         "built with maturin (tests not run for maturin projects)")  # fmt: skip
        failed = {**built, "outcome": "failed", "arm64_wheels": 0}
        self.assertEqual(build_windows_arm.proof_words(failed), "didn't build with its maturin settings alone")
        page = build_windows_arm.page(data(row()), {}, set(), [built])
        self.assertIn("PR #36: built with maturin (tests not run for maturin projects)", page)
        self.assertIn("natively for aarch64-pc-windows-msvc on windows-11-arm", page)
        check_tables(page)
        # A maturin record that says tests ran, or keeps the cibuildwheel field, doesn't pass.
        self.assertTrue(record_proofs.check({"schema": 1, "proofs": [{**built, "tests_ran": True}]}))
        self.assertTrue(record_proofs.check({"schema": 1, "proofs": [{**built, "cibuildwheel": "4.3.5"}]}))
        self.assertTrue(record_proofs.check({"schema": 1, "proofs": [{**built, "builder": "custom"}]}))


if __name__ == "__main__":
    unittest.main()
