"""Offline tests for the automated proofs: plan_proofs.py (what upstream-proof-weekly.yml dispatches), the recorder's
additions to record_proofs.py (--recent, --keep-going, --pr-states, --check) used by upstream-proof-record.yml, the
pages' "PR merged" / "PR closed" lines, and the two workflows' hardening. No network: fakes stand in for `gh`."""

import copy
import datetime as dt
import json
import re
import tempfile
import unittest
from pathlib import Path

from scripts import build_free_threaded, build_windows_arm, plan_proofs, record_proofs
from test_record_proofs import RUN, FakeGh, data, proof, row

ROOT = Path(__file__).resolve().parent.parent
OLD = "1" * 40
NEW = "2" * 40
TODAY = dt.date(2026, 11, 30)


def pr(number, sha, state="open", relevant=True):
    return {"title": "t", "url": f"https://github.com/owner/repo/pull/{number}", "state": state,
            "kind": "pull request", "number": number, "draft": False, "relevant": relevant}  # fmt: skip


def package(name="pkg", repo="owner/repo", status="proposed", builder="cibuildwheel", related=None, rank=1):
    return {"name": name, "repo": repo, "subdir": ".", "status": status, "builder": builder, "rank": rank,
            "related": related if related is not None else [pr(36, NEW)]}  # fmt: skip


def board(*packages):
    return {"packages": list(packages)}


class PlanGh:
    """GitHub's answers: each PR's state and head, and the proof workflow's recent runs."""

    def __init__(self, pulls=None, runs=None):
        self.pulls = pulls or {}
        self.runs = runs or []
        self.asked = []

    def pull(self, repo, number):
        self.asked.append((repo, number))
        state, head, merged = self.pulls.get((repo.lower(), number), ("open", NEW, False))
        return {"state": state, "merged": merged, "head": {"sha": head}, "base": {"repo": {"full_name": repo}}}

    def dispatched(self, since):
        return copy.deepcopy(self.runs)


def plan(boards, proofs, gh):
    return plan_proofs.plan(boards, proofs, gh, TODAY)


class PlanTests(unittest.TestCase):
    def test_a_new_head_is_queued_and_the_same_head_is_not(self):
        moved = plan({"win_arm64": board(package())}, [proof(sha=OLD)], PlanGh())
        self.assertEqual(moved["queue"], [{"projects": f"owner/repo@{NEW}#36", "target": "win_arm64",
                                           "builder": "cibuildwheel"}])  # fmt: skip
        self.assertEqual(moved["queue_detail"][0]["why"], "the head moved")
        same = plan({"win_arm64": board(package())}, [proof(sha=NEW)], PlanGh())
        self.assertEqual(same["queue"], [])
        self.assertEqual(same["current"], ["owner/repo#36 (win_arm64)"])
        never = plan({"win_arm64": board(package())}, [], PlanGh())
        self.assertEqual(never["queue_detail"][0]["why"], "never proven")

    def test_each_target_has_its_own_proofs(self):
        boards = {"win_arm64": board(package()), "freethreaded": board(package())}
        result = plan(boards, [proof(sha=NEW)], PlanGh())  # proven on Windows only
        self.assertEqual(result["queue"], [{"projects": f"owner/repo@{NEW}#36", "target": "freethreaded",
                                            "builder": "cibuildwheel"}])  # fmt: skip

    def test_only_counted_open_prs_on_proposed_cibuildwheel_and_maturin_rows(self):
        boards = {"win_arm64": board(
            package(related=[pr(1, NEW), pr(2, NEW, relevant=False), pr(3, NEW, state="closed"),
                             {"kind": "issue", "state": "open", "number": 4}]),
            package("maturin-pkg", repo="a/maturin", builder="maturin"),
            package("custom-pkg", repo="a/custom", builder="custom"),
            package("ready-pkg", repo="a/ready", status="ready"),
            package("pkg-binary", related=[pr(1, NEW)]),  # the same repo#PR from a second package
        )}  # fmt: skip
        result = plan(boards, [], PlanGh())
        self.assertEqual([(q["projects"], q["builder"]) for q in result["queue"]],
                         [(f"a/maturin@{NEW}#36", "maturin"), (f"owner/repo@{NEW}#1", "cibuildwheel")])  # fmt: skip
        self.assertIn(f"win_arm64    maturin      a/maturin@{NEW}#36", plan_proofs.words(result))

    def test_a_maturin_run_counts_only_as_a_maturin_run(self):
        maturin = {"win_arm64": board(package(builder="maturin"))}
        title = f"Upstream proof: win_arm64 maturin owner/repo@{NEW}#36"
        runs = [{"display_title": title, "status": "completed", "conclusion": "success"}]
        result = plan(maturin, [], PlanGh(runs=runs))
        self.assertEqual(result["queue"], [])
        self.assertEqual(result["already_dispatched"], [f"owner/repo@{NEW}#36 (win_arm64, maturin)"])
        # A cibuildwheel run of the same input doesn't count for maturin, nor the other way round.
        runs = [{"display_title": title.replace(" maturin", ""), "status": "completed", "conclusion": "success"}]
        self.assertEqual(plan(maturin, [], PlanGh(runs=runs))["queue"],
                         [{"projects": f"owner/repo@{NEW}#36", "target": "win_arm64", "builder": "maturin"}])  # fmt: skip
        runs = [{"display_title": title, "status": "completed", "conclusion": "success"}]
        self.assertEqual(len(plan({"win_arm64": board(package())}, [], PlanGh(runs=runs))["queue"]), 1)
        self.assertEqual(plan_proofs.tried_inputs(runs), {("win_arm64", "maturin", f"owner/repo@{NEW}#36")})

    def test_a_subfolder_goes_into_the_input(self):
        record = package() | {"subdir": "python"}
        result = plan({"win_arm64": board(record)}, [], PlanGh())
        self.assertEqual(result["queue"][0]["projects"], f"owner/repo@{NEW}:python#36")
        evil = package() | {"subdir": "../x"}
        self.assertEqual(plan({"win_arm64": board(evil)}, [], PlanGh())["queue"], [])

    def test_the_skip_list(self):
        self.assertEqual(set(plan_proofs.SKIP), {"psycopg/psycopg", "kuelumbus/rdkit-pypi", "google/tensorstore",
                                                 "opennmt/ctranslate2"})  # fmt: skip
        self.assertTrue(all(why for why in plan_proofs.SKIP.values()))
        gh = PlanGh()
        result = plan({"win_arm64": board(package(repo="OpenNMT/CTranslate2"))}, [], gh)
        self.assertEqual(result["queue"], [])
        self.assertEqual(result["skipped"], [{"what": "OpenNMT/CTranslate2#36 (win_arm64)",
                                              "why": plan_proofs.SKIP["opennmt/ctranslate2"]}])  # fmt: skip
        self.assertEqual(gh.asked, [])  # not even asked about

    def test_the_cap_holds_the_rest_for_next_week(self):
        packages = [package(f"p{i}", repo=f"o/r{i}", rank=i) for i in range(30)]
        proofs = [proof(repo="o/r0", sha=OLD)]  # its head moved: after the never-proven ones
        result = plan({"win_arm64": board(*packages)}, proofs, PlanGh())
        self.assertEqual(len(result["queue"]), plan_proofs.CAP)
        self.assertEqual(len(result["held"]), 30 - plan_proofs.CAP)
        self.assertEqual(result["queue"][0]["projects"], f"o/r1@{NEW}#36")
        self.assertIn(f"o/r0@{NEW}#36", [h["projects"] for h in result["held"]])
        both = plan({"win_arm64": board(*packages), "freethreaded": board(*packages)}, [], PlanGh())
        self.assertEqual(len(both["queue"]), 2 * plan_proofs.CAP)  # the cap is per target

    def test_a_pr_no_longer_open_isnt_queued(self):
        gh = PlanGh({("owner/repo", 36): ("closed", NEW, True)})
        result = plan({"win_arm64": board(package())}, [], gh)
        self.assertEqual(result["queue"], [])
        self.assertIn("GitHub says merged", result["board_stale"][0]["why"])

    def test_closed_and_merged_prs_of_proofs_are_listed(self):
        proofs = [proof(pr=36), proof(pr=37), proof(pr=38), proof(pr=None)]
        gh = PlanGh({("owner/repo", 36): ("closed", NEW, True), ("owner/repo", 37): ("closed", NEW, False)})
        result = plan({"win_arm64": board()}, proofs, gh)
        self.assertEqual({s["pr"]: s["state"] for s in result["pr_states"]}, {36: "merged", 37: "closed", 38: "open"})
        text = plan_proofs.words(result)
        self.assertIn("owner/repo#36: merged", text)
        self.assertIn("owner/repo#37: closed", text)
        self.assertNotIn("owner/repo#38:", text)

    def test_inputs_already_dispatched_arent_dispatched_again(self):
        title = f"Upstream proof: win_arm64 owner/repo@{NEW}#36"
        for status, conclusion, again in [("completed", "failure", False), ("in_progress", None, False),
                                          ("queued", None, False), ("completed", "cancelled", True)]:  # fmt: skip
            with self.subTest(status=status, conclusion=conclusion):
                runs = [{"display_title": title, "status": status, "conclusion": conclusion}]
                result = plan({"win_arm64": board(package())}, [], PlanGh(runs=runs))
                self.assertEqual(bool(result["queue"]), again)
        # Another target, or a run named before run-name, doesn't count.
        runs = [{"display_title": title.replace("win_arm64", "freethreaded"), "status": "completed",
                 "conclusion": "success"}, {"display_title": "Upstream proof", "status": "completed",
                                            "conclusion": "success"}]  # fmt: skip
        self.assertEqual(len(plan({"win_arm64": board(package())}, [], PlanGh(runs=runs))["queue"]), 1)

    def test_a_pr_that_cant_be_read_is_skipped_not_fatal(self):
        class Broken(PlanGh):
            def pull(self, repo, number):
                raise RuntimeError("gh api repos/x/pulls/1 failed: Not Found")

        result = plan({"win_arm64": board(package())}, [proof()], Broken())
        self.assertEqual(result["queue"], [])
        self.assertIn("couldn't read the PR", result["skipped"][0]["why"])
        self.assertEqual(result["pr_states"], [])

    def test_the_queue_matches_the_proof_workflows_input(self):
        item = re.compile(r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)@([0-9a-f]{40})(?::([A-Za-z0-9_][A-Za-z0-9_./-]*))?"
                          r"(?:#([0-9]{1,7}))?$")  # fmt: skip
        workflow = (ROOT / ".github/workflows/upstream-proof.yml").read_text(encoding="utf-8")
        self.assertIn(item.pattern, workflow)
        result = plan({"win_arm64": board(package()), "freethreaded": board(package())}, [], PlanGh())
        for q in result["queue"]:
            self.assertRegex(q["projects"], item)
            self.assertEqual(record_proofs.plan_row(q["projects"])["pr"], 36)

    def test_main_reads_the_files_and_prints(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "plan.json"
            code = plan_proofs.main(["--out", str(out)], gh=PlanGh())
            self.assertEqual(code, 0)
            self.assertIn("queue", json.loads(out.read_text(encoding="utf-8")))
        self.assertEqual(plan_proofs.main(["--bogus"], gh=PlanGh()), 2)


class RecorderGh(FakeGh):
    """FakeGh plus the run listing --recent uses."""

    def __init__(self, last=None, listed=None):
        super().__init__()
        self.last = last
        self.listed = listed or []
        self.since = None

    def last_record(self):
        return self.last

    def proof_runs(self, since):
        self.since = since
        return copy.deepcopy(self.listed)


class RecorderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.data = self.dir / "upstream-proofs.json"

    def write(self, *proofs):
        self.data.write_text(json.dumps({"schema": 1, "proofs": list(proofs)}), encoding="utf-8")

    def proofs(self):
        return {p["key"]: p for p in json.loads(self.data.read_text(encoding="utf-8"))["proofs"]}

    def states(self, *entries):
        path = self.dir / "plan.json"
        path.write_text(json.dumps({"pr_states": [{"key": "k", "repo": r, "pr": n, "state": s}
                                                  for r, n, s in entries]}), encoding="utf-8")  # fmt: skip
        return str(path)

    def test_closed_and_merged_prs_are_marked_and_a_reopened_one_unmarked(self):
        self.write(proof(pr=36), proof(pr=37), proof(pr=38, pr_state="merged"), proof(pr=None))
        plan_json = self.states(("Owner/Repo", 36, "merged"), ("owner/repo", 37, "closed"),
                                ("owner/repo", 38, "open"))  # fmt: skip
        self.assertEqual(record_proofs.main(["--data", str(self.data), "--pr-states", plan_json], gh=FakeGh()), 0)
        proofs = self.proofs()
        self.assertEqual(proofs["owner/repo#36"]["pr_state"], "merged")
        self.assertEqual(proofs["owner/repo#37"]["pr_state"], "closed")
        self.assertNotIn("pr_state", proofs["owner/repo#38"])
        self.assertNotIn("pr_state", proofs[f"owner/repo@{proof()['sha']}"])
        self.assertEqual(record_proofs.check(json.loads(self.data.read_text(encoding="utf-8"))), [])

    def test_a_bad_plan_or_pr_state_is_refused(self):
        self.write(proof(pr=36))
        bad = self.states(("owner/repo", 36, "deleted"))
        self.assertEqual(record_proofs.main(["--data", str(self.data), "--pr-states", bad], gh=FakeGh()), 1)
        self.assertNotIn("pr_state", self.proofs()["owner/repo#36"])
        self.assertTrue(record_proofs.check({"schema": 1, "proofs": [proof(pr_state="gone")]}))
        self.assertTrue(record_proofs.check({"schema": 1, "proofs": [proof(pr=None, pr_state="merged")]}))
        self.assertEqual(record_proofs.check({"schema": 1, "proofs": [proof(pr_state="closed")]}), [])

    def test_recent_runs_since_the_last_record_less_the_overlap(self):
        now = dt.datetime(2026, 11, 30, 2, 29, tzinfo=dt.timezone.utc)
        gh = RecorderGh(last="2026-11-29T02:29:00Z", listed=[
            {"id": 5, "conclusion": "success"}, {"id": 6, "conclusion": "failure"},
            {"id": 7, "conclusion": "cancelled"}, {"id": 8, "conclusion": "success"}])  # fmt: skip
        self.assertEqual(record_proofs.recent_runs(gh, {8}, now), [5, 6])
        self.assertEqual(gh.since, "2026-11-27")
        first = RecorderGh()
        record_proofs.recent_runs(first, set(), now)
        self.assertEqual(first.since, "2026-11-22")  # FIRST_DAYS
        stale = RecorderGh(last="2026-01-01T00:00:00Z")
        record_proofs.recent_runs(stale, set(), now)
        self.assertEqual(stale.since, "2026-10-31")  # never more than MAX_DAYS

    def test_keep_going_leaves_out_a_refused_run_and_records_the_rest(self):
        gh = RecorderGh(listed=[{"id": RUN, "conclusion": "success"}, {"id": 2, "conclusion": "failure"}])
        gh.add(2, run={"head_branch": "evil"})
        self.assertEqual(record_proofs.main(["--data", str(self.data), "--recent"], gh=gh), 1)  # fail closed
        self.assertFalse(self.data.exists())
        self.assertEqual(record_proofs.main(["--data", str(self.data), "--recent", "--keep-going"], gh=gh), 0)
        self.assertEqual([p["run_id"] for p in self.proofs().values()], [RUN])

    def test_check_against_the_committed_file(self):
        old, new = self.dir / "old.json", self.dir / "new.json"
        old.write_text(json.dumps({"schema": 1, "proofs": [proof(pr=36), proof(pr=37)]}), encoding="utf-8")
        new.write_text(json.dumps({"schema": 1, "proofs": [proof(pr=36, pr_state="merged"), proof(pr=37)]}),
                       encoding="utf-8")  # fmt: skip
        self.assertEqual(record_proofs.main(["--check", str(new), "--against", str(old)]), 0)
        new.write_text(json.dumps({"schema": 1, "proofs": [proof(pr=36)]}), encoding="utf-8")
        self.assertEqual(record_proofs.main(["--check", str(new), "--against", str(old)]), 1)  # drops one
        new.write_text(json.dumps({"schema": 1, "proofs": [{"key": 1}]}), encoding="utf-8")
        self.assertEqual(record_proofs.main(["--check", str(new), "--against", str(old)]), 1)
        self.assertEqual(record_proofs.main(["--check", str(new)]), 2)

    def test_the_committed_file_still_passes(self):
        committed = json.loads((ROOT / "data/upstream-proofs.json").read_text(encoding="utf-8"))
        self.assertEqual(record_proofs.check(committed), [])


class PageTests(unittest.TestCase):
    def test_a_merged_or_closed_pr_isnt_shown_as_live(self):
        proofs = [proof(pr_state="merged"),
                  proof(pr=40, run_id=8, run_url="https://github.com/wheelgap/tracker/actions/runs/8",
                        pr_state="closed")]  # fmt: skip
        page = build_windows_arm.page(data(row()), {}, set(), proofs)
        self.assertIn("PR #36: merged since its proof (", page)
        self.assertIn("PR #40: closed since its proof (", page)
        self.assertNotIn("its own tests passed", page)
        self.assertIn("<strong>0 of the 2 open Windows on ARM pull requests</strong>", page)  # nothing verified
        self.assertEqual(build_windows_arm.proofs_for(row(), proofs), [])
        self.assertEqual(build_windows_arm.verified_prs([row()], proofs), (0, 2))
        self.assertEqual(build_windows_arm.built_prs([row()], proofs)[1:], (0, 0))
        # Once the board has caught up (the PR listed as merged), the line stays.
        merged = row(related=[pr(36, NEW, state="merged")])
        self.assertIn("PR #36: merged since its proof",
                      build_windows_arm.page(data(merged), {}, set(), proofs))  # fmt: skip
        # A PR the row doesn't link isn't shown.
        self.assertNotIn("PR #99", build_windows_arm.page(data(row()), {}, set(), [proof(pr=99, pr_state="merged")]))

    def test_the_free_threaded_page_too(self):
        from test_free_threaded_page import data as ft_data
        from test_free_threaded_page import record as ft_record

        ft = {"key": "", "target": "freethreaded", "repo": "owner/repo", "pr": 36, "sha": NEW, "dir": ".",
              "run_id": 9, "run_url": "https://github.com/wheelgap/tracker/actions/runs/9",
              "date": "2026-11-29T10:00:00Z", "outcome": "built", "cp314t_wheels": 1, "tests_ran": True,
              "tests_passed": True, "seconds": 60, "cibuildwheel": "4.3.5", "tests_summary": None, "note": None,
              "harness": 2, "workflow_job": "w.yml:b", "workflow_env_applied": [], "skipped_env": [],
              "workflow_note": None, "import_check": "ok", "gil_enabled_after_import": False, "gil_module": None,
              "extensions_total": 1, "extensions_checked": 1, "pr_state": "merged"}  # fmt: skip
        ft["key"] = record_proofs.key("owner/repo", 36, NEW, "freethreaded")
        self.assertEqual(record_proofs.check({"schema": 1, "proofs": [ft]}), [])
        record = ft_record(related=[pr(36, NEW)])
        text = build_free_threaded.page(ft_data(record), {}, set(), [ft])
        self.assertIn("PR #36: merged since its proof (", text)
        self.assertNotIn("PR #36: builds", text)
        live = build_free_threaded.page(ft_data(record), {}, set(), [{k: v for k, v in ft.items() if k != "pr_state"}])
        self.assertIn("PR #36: builds for 3.14t", live)


def workflow(name):
    return (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")


def run_blocks(text):
    """The text of every run: block (its indented lines)."""
    blocks, lines = [], text.splitlines()
    for i, line in enumerate(lines):
        match = re.match(r"^(\s*)(- )?run: ?(.*)$", line)
        if not match:
            continue
        indent = len(match.group(1)) + (2 if match.group(2) else 0)
        block = [match.group(3)]
        for later in lines[i + 1:]:
            if later.strip() and len(later) - len(later.lstrip()) <= indent:
                break
            block.append(later)
        blocks.append("\n".join(block))
    return blocks


class WorkflowTests(unittest.TestCase):
    NAMES = ("upstream-proof-weekly.yml", "upstream-proof-record.yml", "upstream-proof.yml")

    def test_no_expressions_in_run_and_pinned_actions(self):
        for name in self.NAMES:
            with self.subTest(name):
                text = workflow(name)
                blocks = run_blocks(text)
                self.assertTrue(blocks)
                for block in blocks:
                    self.assertNotIn("${{", block)
                for uses in re.findall(r"uses: (\S+)", text):
                    self.assertRegex(uses, r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")

    def test_permissions_per_job(self):
        weekly = workflow("upstream-proof-weekly.yml")
        self.assertIn("\npermissions: {}\n", weekly)
        self.assertIn("    permissions:\n      contents: read\n      actions: read", weekly)
        self.assertIn("    permissions:\n      actions: write # to dispatch upstream-proof.yml, and nothing else\n",
                      weekly)  # fmt: skip
        self.assertNotIn("contents: write", weekly)
        self.assertNotIn("checkout@", weekly.split("  dispatch:")[1])  # the dispatch job runs no code of ours
        self.assertIn("-f ref=main", weekly)
        record = workflow("upstream-proof-record.yml")
        self.assertIn("\npermissions: {}\n", record)
        self.assertNotIn("actions: write", record)
        recorder, commit = record.split("  commit:")
        self.assertIn("contents: read\n      actions: read", recorder)
        self.assertIn("persist-credentials: false", recorder)
        self.assertIn("contents: write", commit)
        self.assertNotIn("actions:", commit)
        self.assertIn("git add data/upstream-proofs.json\n", commit)
        self.assertEqual(commit.count("git add"), 1)
        self.assertIn("--check new/upstream-proofs.json --against data/upstream-proofs.json", commit)
        # Nothing but upstream-proof.yml's prove job checks out another repository.
        for name in ("upstream-proof-weekly.yml", "upstream-proof-record.yml"):
            self.assertNotIn("repository:", workflow(name))

    def test_the_schedules(self):
        weekly = re.search(r'cron: "([^"]+)"', workflow("upstream-proof-weekly.yml")).group(1).split()
        fixes = re.search(r'cron: "([^"]+)"', workflow("upstream-fixes.yml")).group(1).split()
        record = re.search(r'cron: "([^"]+)"', workflow("upstream-proof-record.yml")).group(1).split()
        scan = re.search(r'cron: "([^"]+)"', workflow("scan.yml")).group(1).split()
        self.assertEqual(weekly[4], fixes[4])  # the same weekday, after the boards are refreshed
        self.assertGreater(int(weekly[1]) * 60 + int(weekly[0]), int(fixes[1]) * 60 + int(fixes[0]) + 120)
        self.assertLess(int(record[1]) * 60 + int(record[0]), int(scan[1]) * 60 + int(scan[0]))  # before publish

    def test_the_proof_workflow_groups_by_input_and_names_its_runs(self):
        text = workflow("upstream-proof.yml")
        self.assertIn("group: upstream-proof-${{ inputs.target || 'win_arm64' }}-${{ inputs.projects }}\n", text)
        self.assertIn('run-name: "Upstream proof: ${{ inputs.target || \'win_arm64\' }}'
                      "${{ inputs.builder == 'maturin' && ' maturin' || '' }}"
                      ' ${{ inputs.projects }}"', text)  # fmt: skip
        title = "Upstream proof: win_arm64 owner/repo@" + NEW + "#36"
        self.assertEqual(plan_proofs.tried_inputs([{"display_title": title, "status": "queued"}]),
                         {("win_arm64", "cibuildwheel", f"owner/repo@{NEW}#36")})  # fmt: skip

    def test_the_builder_is_checked_again_before_dispatch(self):
        weekly = workflow("upstream-proof-weekly.yml")
        dispatch = weekly.split("  dispatch:")[1]
        self.assertIn('[[ "$builder" != cibuildwheel && "$builder" != maturin ]]', dispatch)
        self.assertIn('-f "inputs[builder]=$builder"', dispatch)
        self.assertIn("[.target, (.builder // \"cibuildwheel\"), .projects] | @tsv", dispatch)
        proof_workflow = workflow("upstream-proof.yml")
        self.assertIn("options: [cibuildwheel, maturin]\n        default: cibuildwheel", proof_workflow)
        self.assertIn('if builder not in ("cibuildwheel", "maturin"):', proof_workflow)


if __name__ == "__main__":
    unittest.main()
