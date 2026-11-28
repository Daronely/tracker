"""Offline tests for record_proofs.py and the proofs on the Windows on ARM fixes page. The fixtures in
tests/proof_fixtures/ are run 46168885121's metadata, jobs, the plan and prove jobs' log lines that matter, and its
result.json (soxr at ec8649f). No network: a fake stands in for `gh`."""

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

    def test_bad_run_ids_are_usage_errors(self):
        self.assertEqual(record_proofs.main(["--data", str(self.data), "12; rm"], gh=FakeGh()), 2)


def proof(**changes):
    base = {
        "key": "", "repo": "owner/repo", "pr": 36, "sha": OTHER, "dir": ".", "run_id": 7,
        "run_url": "https://github.com/wheelgap/tracker/actions/runs/7", "date": "2026-11-28T17:00:00Z",
        "outcome": "built", "arm64_wheels": 1, "tests_ran": True, "tests_passed": True, "seconds": 100,
        "cibuildwheel": "4.3.5",
    }  # fmt: skip
    base.update(changes)
    base["key"] = record_proofs.key(base["repo"], base["pr"], base["sha"])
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
        self.assertIn("PR #36: built, own tests passed (", page)
        self.assertIn("PR #40: build failed (", page)
        self.assertIn(f"default branch at {OTHER[:7]}: built, no tests configured", page)
        self.assertIn('href="https://github.com/wheelgap/tracker/actions/runs/8"', page)
        self.assertIn("<strong>1 of the 2 open Windows on ARM pull requests</strong>", page)
        self.assertIn('<h2 id="proofs">How a proof is run</h2>', page)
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
        with tempfile.TemporaryDirectory() as temp:
            path = build_windows_arm.build(ROOT / "data" / "upstream-fixes.json", ROOT / "data" / "builds.json",
                                           ROOT / "data" / "coverage.json", Path(temp),
                                           ROOT / "data" / "upstream-proofs.json")  # fmt: skip
            page = path.read_text(encoding="utf-8")
        self.assertIn("default branch at ec8649f: built, own tests passed", page)
        check_tables(page)


if __name__ == "__main__":
    unittest.main()
