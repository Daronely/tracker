"""Record the results of Upstream proof runs (.github/workflows/upstream-proof.yml) in data/upstream-proofs.json, for
the Windows on ARM page (build_windows_arm.py) and the free-threaded page (build_free_threaded.py).

    python3 scripts/record_proofs.py RUN_ID [RUN_ID ...]
    python3 scripts/record_proofs.py --data data/upstream-proofs.json RUN_ID ...
    python3 scripts/record_proofs.py --recent --keep-going        # what upstream-proof-record.yml runs
    python3 scripts/record_proofs.py --pr-states plan.json        # mark proofs of closed and merged PRs
    python3 scripts/record_proofs.py --check NEW.json --against data/upstream-proofs.json

Uses the `gh` CLI (signed in, read access to wheelgap/tracker is enough). For each run it:

1. reads the run's metadata (`gh api repos/wheelgap/tracker/actions/runs/ID`) and accepts it only if it is a
   workflow_dispatch run of .github/workflows/upstream-proof.yml on main in wheelgap/tracker, completed with
   conclusion success or failure;
2. reads the dispatch input from the plan job's log, where the runner echoes the step's env (`PROJECTS: ...`) before
   any code runs. The plan job runs only our code, and must have succeeded, which means it checked the input: that
   the commit is on the project's default branch, or is the head of the open pull request given with #N;
   The runner echoes the target the same way (`TARGET: ...`): win_arm64 or freethreaded, and win_arm64 for runs from
   before the workflow had targets. Each record keeps its target, so the two pages keep separate proofs. And the
   builder (`BUILDER: ...`): cibuildwheel or maturin, and cibuildwheel for runs from before the workflow had builders;
3. accepts only runs given exactly ONE project. Upstream code shares its job with the upload of its result, so in a
   run with several projects one could forge another's result; with one, a project can only speak for itself;
4. checks that the one prove job succeeded, ran on the target's runner (its labels, from GitHub), and that its log (written by the runner, before the project's code
   ran) shows the checkout of that repository at that commit;
5. downloads the artifact proof-0 and validates result.json strictly against the plan (repo, sha, dir, target) and the
   schema the workflow writes; for freethreaded, that includes the import check's fields (import_check,
   gil_enabled_after_import, gil_module). A maturin result has its own fields (the maturin and rustc versions, the
   args flags it applied and left out, the maturin-action inputs it didn't use) and never says tests ran.

Then it merges the records into the data file, keyed by repo and PR number (or repo and commit, for a default-branch
commit), and for freethreaded prefixed `freethreaded:`, keeping only the newest run for each key. Anything unexpected stops the whole run with an error before the
file is written (fail closed).

For the scheduled recorder (.github/workflows/upstream-proof-record.yml):

- `--recent` adds the completed workflow_dispatch runs of upstream-proof.yml on main created since the last
  successful run of upstream-proof-record.yml, less RECENT_OVERLAP_DAYS for runs that were still queued or running
  then (FIRST_DAYS when there's none, never more than MAX_DAYS: the proof artifacts are kept 30 days), leaving out
  the run ids already recorded and runs that concluded otherwise than success or failure.
- `--keep-going`: a run that is refused is named in a warning and left out, and the rest are recorded. Each run is
  still checked in full, and the file is still checked before it's written.
- `--pr-states FILE` reads plan_proofs.py --json's `pr_states` and sets `pr_state` ("closed" or "merged") on the
  proofs of pull requests that are no longer open, or removes it from those of a reopened one. The pages then say
  the PR was closed or merged instead of showing the proof as live.
- `--check NEW --against OLD` checks a file's shape, and that it keeps every key of the committed one, for the
  recorder's commit job.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = "wheelgap/tracker"
WORKFLOW = ".github/workflows/upstream-proof.yml"
SCHEMA = 1
DEFAULT_DATA = Path("data/upstream-proofs.json")
PROJECT = re.compile(
    r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)@([0-9a-f]{40})(?::([A-Za-z0-9_][A-Za-z0-9_./-]*))?(?:#([0-9]{1,7}))?$"
)
PROJECTS_LINE = re.compile(r"\d{4}-\d\d-\d\dT[\d:.]+Z\s+PROJECTS: (.*)$")
TARGET_LINE = re.compile(r"\d{4}-\d\d-\d\dT[\d:.]+Z\s+TARGET: ?(.*)$")
BUILDER_LINE = re.compile(r"\d{4}-\d\d-\d\dT[\d:.]+Z\s+BUILDER: ?(.*)$")
BUILDERS = ("cibuildwheel", "maturin")
RUNNERS = {"win_arm64": "windows-11-arm", "freethreaded": "ubuntu-24.04"}
# Per target: the result's count of wheels for it, and which wheel names count.
COUNT_KEY = {"win_arm64": "arm64_wheels", "freethreaded": "cp314t_wheels"}
TARGET_WHEEL = {
    "win_arm64": re.compile(r"win_arm64\.whl$"),
    "freethreaded": re.compile(r"-cp314t-[A-Za-z0-9_.]*linux[A-Za-z0-9_.]*_x86_64\.whl$"),
}
IMPORT_CHECKS = ("ok", "failed", "install failed", "nothing to import")
GIL_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){0,9}", re.ASCII)
ANSI = re.compile(r"\x1b\[[0-9;]*m|\^\[\[[0-9;]*m")
CORE_KEYS = {
    "schema", "repo", "sha", "dir", "runner", "exit_code", "seconds", "wheels", "tests_ran", "tests_passed", "outcome",
}  # fmt: skip
BASE_KEYS = CORE_KEYS | {"cibuildwheel"}  # a cibuildwheel result; "builder" is optional ("cibuildwheel")
RESULT_KEYS = BASE_KEYS | {"arm64_wheels"}  # win_arm64; freethreaded has cp314t_wheels instead
# A maturin result, from the harness's maturin build, has these in place of "cibuildwheel".
MATURIN_KEYS = {"builder", "maturin", "rustc", "tests_note", "workflow_args_applied", "skipped_args",
                "workflow_inputs_unused"}  # fmt: skip
MATURIN_TESTS_NOTE = "maturin projects' tests aren't run"
MATURIN_INPUTS = ("args", "working-directory", "rust-toolchain")
MATURIN_UNUSED = ("args", "working-directory", "rust-toolchain", "before-script-linux", "container", "docker-options",
                  "manylinux", "maturin-version", "rustup-components", "sccache", "target")  # fmt: skip
FLAG = re.compile(r"-{1,2}[A-Za-z][A-Za-z0-9-]{0,40}|args")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,99}$")
# Added with targets: optional for win_arm64 results from before (all four or none), required for freethreaded.
TARGET_KEYS = {"target", "import_check", "gil_enabled_after_import", "gil_module", "extensions_total",
               "extensions_checked"}  # fmt: skip
OUTCOMES = ("built", "tests failed", "failed")  # "nothing selected" runs aren't recorded
# Added to upstream-proof.yml after its first runs: the pytest summary, and (harness 2) the project's workflow-level
# cibuildwheel settings the run applied.
WORKFLOW_KEYS = {"workflow_job", "workflow_env_applied", "skipped_env", "workflow_inputs", "workflow_note"}
OPTIONAL_KEYS = {"tests_summary"} | WORKFLOW_KEYS
CIBW_NAME = re.compile(r"^CIBW_[A-Z0-9_]+$")
JOB_REF = re.compile(r"[A-Za-z0-9_.-]{1,100}\.ya?ml:[A-Za-z0-9_.-]{1,100}")
INPUTS = ("package-dir", "config-file")
NOTE = re.compile(r"[A-Za-z0-9 ,.:()_/-]{1,300}")
SUMMARY_LINE = re.compile(r"=+ .*(passed|failed).* in [0-9.]+s( \([0-9:]+\))? =+")
PLAIN = re.compile(r"[A-Za-z0-9 ,.:()=_-]{1,120}")
# Why a failed run says nothing about the project: our harness couldn't build it as the project does.
HARNESS_LIMITS = {
    "subfolder": re.compile(r"Multiple top-level packages discovered in a flat-layout"),
    # The project's TOML enables cpython-freethreading, which the proof's cibuildwheel (4.x) no longer accepts.
    "enable": re.compile(r"Unknown enable group: cpython-freethreading"),
}
WHEEL = re.compile(r"[A-Za-z0-9_.+-]{1,200}\.whl")
VERSION = re.compile(r"[0-9][0-9A-Za-z.+-]{0,40}")
RUN_URL = "https://github.com/wheelgap/tracker/actions/runs/{id}"
MAX_BYTES = 1_000_000
RECORDER = "upstream-proof-record.yml"
RECENT_OVERLAP_DAYS = 2
FIRST_DAYS = 8
MAX_DAYS = 30
PR_STATES = ("closed", "merged")  # pr_state, on a proof of a PR that is no longer open; absent while it's open


class Refused(Exception):
    """A run that can't be recorded: stops the whole command (fail closed)."""


class Skipped(Exception):
    """A run that is fine but has nothing to record: its plan rejected the input, or nothing was selected."""


class Gh:
    """The few `gh` calls this needs. Tests replace it with a fake."""

    def _run(self, *args: str) -> str:
        done = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=300)
        if done.returncode != 0:
            raise Refused(f"gh {' '.join(args[:3])} failed: {done.stderr.strip()[:200]}")
        return done.stdout

    def run(self, run_id: int) -> dict:
        return json.loads(self._run("api", f"repos/{REPO}/actions/runs/{run_id}"))

    def jobs(self, run_id: int) -> list[dict]:
        return json.loads(self._run("api", f"repos/{REPO}/actions/runs/{run_id}/jobs?per_page=100"))["jobs"]

    def log(self, run_id: int, job_id: int) -> str:
        return self._run("run", "view", str(run_id), "--repo", REPO, "--log", "--job", str(job_id))

    def download(self, run_id: int, name: str, into: Path) -> None:
        self._run("run", "download", str(run_id), "--repo", REPO, "-n", name, "-D", str(into))

    def last_record(self) -> str | None:
        """When the newest successful run of the recorder on main was created, or None (also before the workflow
        exists, when GitHub answers 404: the window is then FIRST_DAYS, and recorded runs are left out anyway)."""
        try:
            answer = self._run(
                "api", f"repos/{REPO}/actions/workflows/{RECORDER}/runs?status=success&branch=main&per_page=1"
            )
        except Refused:
            return None
        runs = json.loads(answer).get("workflow_runs") or []
        return runs[0].get("created_at") if runs else None

    def proof_runs(self, since: str) -> list[dict]:
        """The completed workflow_dispatch runs of upstream-proof.yml on main created since `since` (YYYY-MM-DD)."""
        runs: list[dict] = []
        for page in range(1, 11):
            batch = json.loads(self._run(
                "api", f"repos/{REPO}/actions/workflows/upstream-proof.yml/runs?event=workflow_dispatch&branch=main"
                f"&status=completed&created=%3E%3D{since}&per_page=100&page={page}"
            )).get("workflow_runs") or []  # fmt: skip
            runs += batch
            if len(batch) < 100:
                break
        return runs


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def projects_from_log(log: str) -> str:
    """The dispatch input, from the one `PROJECTS: ...` env line the runner echoes in the plan job's log."""
    found = []
    for line in log.splitlines():
        match = PROJECTS_LINE.search(ANSI.sub("", line))
        if match:
            found.append(match.group(1).strip())
    if len(found) != 1:
        raise Refused(f"the plan job's log has {len(found)} PROJECTS lines, expected 1")
    return found[0]


def target_from_log(log: str) -> str:
    """The target the runner echoed in the plan job's log (`TARGET: ...`), or win_arm64 for a run from before targets
    (no such line). An empty value is the workflow's default."""
    found = []
    for line in log.splitlines():
        match = TARGET_LINE.search(ANSI.sub("", line))
        if match:
            found.append(match.group(1).strip())
    if len(found) > 1:
        raise Refused(f"the plan job's log has {len(found)} TARGET lines, expected at most 1")
    target = (found[0] if found else "") or "win_arm64"
    if target not in RUNNERS:
        raise Refused(f"the run's target {target[:40]!r} isn't win_arm64 or freethreaded")
    return target


def builder_from_log(log: str) -> str:
    """The builder the runner echoed in the plan job's log (`BUILDER: ...`), or cibuildwheel for a run from before
    builders (no such line). An empty value is the workflow's default."""
    found = [m.group(1).strip() for line in log.splitlines() if (m := BUILDER_LINE.search(ANSI.sub("", line)))]
    if len(found) > 1:
        raise Refused(f"the plan job's log has {len(found)} BUILDER lines, expected at most 1")
    builder = (found[0] if found else "") or "cibuildwheel"
    if builder not in BUILDERS:
        raise Refused(f"the run's builder {builder[:40]!r} isn't cibuildwheel or maturin")
    return builder


def plan_row(projects: str) -> dict:
    """The one project of the input as {repo, sha, dir, pr}; refuses inputs with more than one project."""
    items = [item.strip() for item in projects.split(",") if item.strip()]
    if len(items) != 1:
        raise Refused(f"the run was given {len(items)} projects; only single-project runs are recorded")
    match = PROJECT.match(items[0])
    if not match or (match.group(3) and ".." in match.group(3).split("/")):
        raise Refused(f"the run's input isn't owner/repo@sha[:subdir][#PR]: {items[0][:120]!r}")
    return {
        "repo": match.group(1),
        "sha": match.group(2),
        "dir": match.group(3) or ".",
        "pr": int(match.group(4)) if match.group(4) else None,
    }


def validate_result(result: object, row: dict) -> dict:
    """result.json, checked against the schema upstream-proof.yml writes and against the plan's row (with its
    `target`, win_arm64 when it has none)."""
    target, builder = row.get("target", "win_arm64"), row.get("builder", "cibuildwheel")
    if builder == "maturin":  # newer than targets and the workflow fields: all required
        required = CORE_KEYS | {COUNT_KEY[target]} | MATURIN_KEYS | TARGET_KEYS | WORKFLOW_KEYS | {"tests_summary"}
        allowed = required
    else:
        newer = TARGET_KEYS | WORKFLOW_KEYS if target == "freethreaded" else set()
        required = BASE_KEYS | {COUNT_KEY[target]} | newer
        allowed = required | OPTIONAL_KEYS | TARGET_KEYS | {"builder"}
    if not isinstance(result, dict) or not required <= set(result) <= allowed:
        raise Refused("result.json doesn't have exactly the expected fields")
    if result.get("builder", "cibuildwheel") != builder:
        raise Refused(f"result.json is for builder {str(result.get('builder'))[:40]!r}, the run was for {builder!r}")
    if TARGET_KEYS & set(result) and not TARGET_KEYS <= set(result):
        raise Refused("result.json has some of the target fields but not all")
    if result.get("target", "win_arm64") != target:
        raise Refused(f"result.json is for target {str(result.get('target'))[:40]!r}, the run was for {target!r}")
    if result["schema"] != SCHEMA:
        raise Refused(f"result.json schema {result['schema']!r}")
    for field in ("repo", "sha", "dir"):
        if result[field] != row[field]:
            raise Refused(f"result.json is for {field} {str(result[field])[:80]!r}, the run was for {row[field]!r}")
    if result["runner"] != RUNNERS[target]:
        raise Refused(f"result.json isn't from {RUNNERS[target]}")
    if builder == "maturin":
        problem = maturin_problem(result)
        if problem:
            raise Refused(f"result.json's {problem}")
    elif not isinstance(result["cibuildwheel"], str) or not VERSION.fullmatch(result["cibuildwheel"]):
        raise Refused("result.json has a bad cibuildwheel version")
    if not _is_int(result["exit_code"]) or not _is_int(result["seconds"]) or not 0 <= result["seconds"] <= 86_400:
        raise Refused("result.json has a bad exit_code or seconds")
    wheels = result["wheels"]
    if (
        not isinstance(wheels, list)
        or len(wheels) > 20
        or not all(isinstance(w, str) and WHEEL.fullmatch(w) for w in wheels)
    ):
        raise Refused("result.json has a bad wheels list")
    arm64 = sum(1 for w in wheels if TARGET_WHEEL[target].search(w))
    if not _is_int(result[COUNT_KEY[target]]) or result[COUNT_KEY[target]] != arm64:
        raise Refused(f"result.json's {COUNT_KEY[target]} doesn't match its wheels")
    if not isinstance(result["tests_ran"], bool) or not isinstance(result["tests_passed"], bool):
        raise Refused("result.json's tests_ran or tests_passed isn't true or false")
    if result["tests_passed"] and not (result["tests_ran"] and result["exit_code"] == 0):
        raise Refused("result.json says the tests passed but they didn't run, or the build failed")
    summary = result.get("tests_summary")
    if summary is not None and not (
        isinstance(summary, str) and PLAIN.fullmatch(summary) and SUMMARY_LINE.fullmatch(summary)
    ):
        raise Refused("result.json's tests_summary isn't a plain pytest summary line")
    present = WORKFLOW_KEYS & set(result)
    if present != WORKFLOW_KEYS:
        # A run from before the harness applied the workflow's CIBW_ settings (harness 1): the page's wording
        # describes harness 2, so it's never recorded.
        raise Refused("result.json is from the old harness (no workflow settings fields); re-run the project")
    if present:
        job, note = result["workflow_job"], result["workflow_note"]
        if job is not None and not (isinstance(job, str) and JOB_REF.fullmatch(job)):
            raise Refused("result.json's workflow_job isn't file:job")
        name = ENV_NAME if builder == "maturin" else CIBW_NAME
        for field in ("workflow_env_applied", "skipped_env"):
            names = result[field]
            if (
                not isinstance(names, list)
                or len(names) > 100
                or not all(isinstance(n, str) and name.fullmatch(n) for n in names)
            ):
                kind = "env" if builder == "maturin" else "CIBW_"
                raise Refused(f"result.json's {field} isn't a list of {kind} names")
        inputs = result["workflow_inputs"]
        known = MATURIN_INPUTS if builder == "maturin" else INPUTS
        if not isinstance(inputs, list) or not all(i in known for i in inputs):
            raise Refused(f"result.json's workflow_inputs isn't a list of {' or '.join(known)}")
        if note is not None and not (isinstance(note, str) and NOTE.fullmatch(note)):
            raise Refused("result.json's workflow_note isn't plain text")
        if job is None and note is None:
            raise Refused("result.json has neither a workflow job nor a note saying why")
    if result["outcome"] == "nothing selected":
        raise Skipped("nothing was selected to build for ARM64")
    if result["outcome"] not in OUTCOMES:
        raise Refused(f"result.json has outcome {str(result['outcome'])[:40]!r}")
    if (result["outcome"] == "built") != (result["exit_code"] == 0 and arm64 > 0):
        raise Refused("result.json's outcome doesn't match its exit code and wheels")
    if result["outcome"] == "tests failed" and not (result["tests_ran"] and result["exit_code"] != 0):
        raise Refused("result.json says the tests failed, but they didn't run or the run succeeded")
    fields = {k: result.get(k) for k in TARGET_KEYS - {"target"}}
    if target == "win_arm64" and any(v is not None for v in fields.values()):
        raise Refused("result.json has import check fields for win_arm64")
    if target == "freethreaded":
        problem = import_problem(result["outcome"], fields)
        if problem:
            raise Refused(f"result.json's {problem}")
    return result


def maturin_problem(r: dict) -> str | None:
    """What's wrong with a maturin result's own fields, or None. maturin has no test-command, and the proof runs none
    of the project's test steps, so its tests never ran; a build either built or failed."""
    if not isinstance(r["maturin"], str) or not VERSION.fullmatch(r["maturin"]):
        return "maturin version is bad"
    if r["rustc"] is not None and not (isinstance(r["rustc"], str) and VERSION.fullmatch(r["rustc"])):
        return "rustc version is bad"
    if (r["tests_ran"], r["tests_passed"], r["tests_summary"]) != (False, False, None):
        return "tests fields say tests ran, which a maturin proof never does"
    if r["tests_note"] not in (None, MATURIN_TESTS_NOTE):
        return "tests_note isn't the known note"
    for field in ("workflow_args_applied", "skipped_args"):
        flags = r[field]
        good = isinstance(flags, list) and len(flags) <= 50
        if not good or not all(isinstance(f, str) and FLAG.fullmatch(f) for f in flags):
            return f"{field} isn't a list of flags"
    unused = r["workflow_inputs_unused"]
    if not isinstance(unused, list) or not all(isinstance(u, str) and u in MATURIN_UNUSED for u in unused):
        return "workflow_inputs_unused isn't a list of maturin-action inputs"
    if r["outcome"] not in ("built", "failed"):
        return "outcome isn't built or failed"
    return None


def import_problem(outcome: str, f: dict) -> str | None:
    """What's inconsistent in a free-threaded result's import check fields, or None. The check runs exactly when the
    cp314t wheel built; the GIL is reported only after a good import of at least one extension module."""
    checked, gil, module = f["import_check"], f["gil_enabled_after_import"], f["gil_module"]
    total, imported = f["extensions_total"], f["extensions_checked"]
    if (checked is not None) != (outcome == "built") or checked not in (None, *IMPORT_CHECKS):
        return "import_check doesn't match its outcome"
    counted = checked in ("ok", "failed")
    if counted != (_is_int(total) and _is_int(imported)) or (not counted and (total, imported) != (None, None)):
        return "extension counts don't match its import check"
    if counted and not 0 <= imported <= total <= 10_000:
        return "extension counts are out of range"
    if (gil is not None) != (checked == "ok" and imported > 0) or (gil is not None and not isinstance(gil, bool)):
        return "gil_enabled_after_import isn't true or false exactly after a good import of an extension module"
    if module is not None and not (gil is True and isinstance(module, str) and GIL_MODULE.fullmatch(module)):
        return "gil_module isn't a module name, or the GIL stayed off"
    return None


def prove_run(gh: Gh, run_id: int) -> dict:
    """The record for one run, or Refused."""
    run = gh.run(run_id)
    checks = {
        "a run of the Upstream proof workflow": run.get("path") == WORKFLOW,
        "started by workflow_dispatch": run.get("event") == "workflow_dispatch",
        "on main": run.get("head_branch") == "main",
        "in wheelgap/tracker": (
            (run.get("repository") or {}).get("full_name") == REPO
            and (run.get("head_repository") or {}).get("full_name") == REPO
        ),  # fmt: skip
        "completed": run.get("status") == "completed",
        "concluded success or failure": run.get("conclusion") in ("success", "failure"),
        "the run asked for": run.get("id") == run_id,
    }
    failed = [what for what, ok in checks.items() if not ok]
    if failed:
        raise Refused(f"run {run_id} isn't " + ", ".join(failed))
    jobs = gh.jobs(run_id)
    plan = [j for j in jobs if j.get("name") == "plan"]
    if len(plan) != 1:
        raise Refused(f"run {run_id} doesn't have one plan job")
    if plan[0].get("conclusion") == "failure":
        raise Skipped("its plan rejected the input")
    if plan[0].get("conclusion") != "success":
        raise Refused(f"run {run_id}'s plan job didn't succeed")
    plan_log = gh.log(run_id, plan[0]["id"])
    row = plan_row(projects_from_log(plan_log))
    row["target"] = target_from_log(plan_log)
    row["builder"] = builder_from_log(plan_log)
    prove = [j for j in jobs if j.get("name") not in ("plan", "summary")]
    if len(prove) != 1 or prove[0].get("name") != row["repo"] or prove[0].get("conclusion") != "success":
        raise Refused(f"run {run_id} doesn't have exactly one successful prove job for {row['repo']}")
    labels = prove[0].get("labels")
    if (labels is not None or row["target"] != "win_arm64") and labels != [RUNNERS[row["target"]]]:
        raise Refused(f"run {run_id}'s prove job didn't run on {RUNNERS[row['target']]}")
    # The runner logs the checkout's inputs before the project's code runs: the job built what the plan says.
    log = [ANSI.sub("", line) for line in gh.log(run_id, prove[0]["id"]).splitlines()]
    # Only the runner's lines before the project's code ran are trusted; the rest (the build log's tail) speaks only
    # for this one project, like its result.json, and is read for its pytest summary and known harness limits.
    content = [re.sub(r"^.*?\d{4}-\d\d-\d\dT[\d:.]+Z ?", "", line).strip() for line in log]
    for want in (f"repository: {row['repo']}", f"ref: {row['sha']}"):
        if not any(re.search(rf"Z\s+{re.escape(want)}$", line) for line in log):
            raise Refused(f"run {run_id}'s prove job log doesn't show the checkout's {want.split(':')[0]}")
    with tempfile.TemporaryDirectory() as temp:
        gh.download(run_id, "proof-0", Path(temp))
        files = [p for p in Path(temp).rglob("*") if p.is_file()]
        if [p.name for p in files] != ["result.json"] or files[0].is_symlink() or files[0].stat().st_size > MAX_BYTES:
            raise Refused(f"run {run_id}'s artifact proof-0 isn't one small result.json")
        try:
            result = json.loads(files[0].read_text(encoding="utf-8"))
        except (ValueError, RecursionError) as error:  # RecursionError: nesting deep enough to overflow the parser
            raise Refused(f"run {run_id}'s result.json isn't JSON we can read") from error
    result = validate_result(result, row)
    summary = result.get("tests_summary")
    if summary is None and result["tests_ran"]:
        lines = [line for line in content if SUMMARY_LINE.fullmatch(line)]
        cleaned = re.sub(r"[^A-Za-z0-9 ,.:()=_-]", "", lines[-1])[:120] if lines else ""
        summary = cleaned if cleaned and SUMMARY_LINE.fullmatch(cleaned) else None
    note = None
    if result["outcome"] == "failed" and row["builder"] == "cibuildwheel":
        note = next((why for why, pattern in HARNESS_LIMITS.items() if any(pattern.search(x) for x in content)), None)
    target = row["target"]
    extra = (
        {"arm64_wheels": result["arm64_wheels"]}
        if target == "win_arm64"
        else {
            "cp314t_wheels": result["cp314t_wheels"],
            "import_check": result["import_check"],
            "gil_enabled_after_import": result["gil_enabled_after_import"],
            "gil_module": result["gil_module"],
            "extensions_total": result["extensions_total"],
            "extensions_checked": result["extensions_checked"],
        }
    )
    built_with = (
        {"cibuildwheel": result["cibuildwheel"]}
        if row["builder"] == "cibuildwheel"
        else {k: result[k] for k in sorted(MATURIN_KEYS)}
    )
    return {
        "key": key(row["repo"], row["pr"], row["sha"], target),
        "target": target,
        "repo": row["repo"],
        "pr": row["pr"],
        "sha": row["sha"],
        "dir": row["dir"],
        "run_id": run_id,
        "run_url": RUN_URL.format(id=run_id),
        "date": str(run.get("run_started_at") or run.get("created_at") or "")[:20],
        "outcome": result["outcome"],
        **extra,
        "tests_ran": result["tests_ran"],
        "tests_passed": result["tests_passed"],
        "seconds": result["seconds"],
        **built_with,
        "tests_summary": summary,
        "note": note,
        # 2: the harness applies the project's workflow-level CIBW_ settings (harness 1 runs are refused).
        "harness": 2,
        "workflow_job": result.get("workflow_job"),
        "workflow_env_applied": result.get("workflow_env_applied") or [],
        "skipped_env": result.get("skipped_env") or [],
        "workflow_note": result.get("workflow_note"),
    }


def key(repo: str, pr: int | None, sha: str, target: str = "win_arm64") -> str:
    base = f"{repo.lower()}#{pr}" if pr else f"{repo.lower()}@{sha}"
    return base if target == "win_arm64" else f"{target}:{base}"


COMMON_FIELDS = {
    "key": str, "target": str, "repo": str, "pr": (int, type(None)), "sha": str, "dir": str, "run_id": int,
    "run_url": str, "date": str, "outcome": str, "tests_ran": bool, "tests_passed": bool, "seconds": int,
    "tests_summary": (str, type(None)), "note": (str, type(None)), "harness": int,
    "workflow_job": (str, type(None)), "workflow_env_applied": list, "skipped_env": list,
    "workflow_note": (str, type(None)),
}  # fmt: skip
TARGET_FIELDS = {
    "win_arm64": {"arm64_wheels": int},
    "freethreaded": {"cp314t_wheels": int, "import_check": (str, type(None)),
                     "gil_enabled_after_import": (bool, type(None)), "gil_module": (str, type(None)),
                     "extensions_total": (int, type(None)), "extensions_checked": (int, type(None))},
}  # fmt: skip
# Per builder: a cibuildwheel record has no "builder" field (older records) or "builder": "cibuildwheel".
BUILDER_FIELDS = {
    "cibuildwheel": {"cibuildwheel": str},
    "maturin": {"builder": str, "maturin": str, "rustc": (str, type(None)), "tests_note": (str, type(None)),
                "workflow_args_applied": list, "skipped_args": list, "workflow_inputs_unused": list},
}  # fmt: skip
# A Windows on ARM record, built with cibuildwheel.
PROOF_FIELDS = {**COMMON_FIELDS, **TARGET_FIELDS["win_arm64"], **BUILDER_FIELDS["cibuildwheel"]}


def check(data: object) -> list[str]:
    """What's wrong with an upstream-proofs file's shape ([] when nothing is). Standard library only; the page uses it."""
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("proofs"), list):
        return ['not {"schema": 1, "proofs": [...]}']
    problems = []
    keys = set()
    for i, proof in enumerate(data["proofs"]):
        builder = proof.get("builder", "cibuildwheel") if isinstance(proof, dict) else None
        fields = (
            {**COMMON_FIELDS, **TARGET_FIELDS.get(proof.get("target"), {}), **BUILDER_FIELDS.get(builder, {})}
            if isinstance(proof, dict)
            else {}
        )
        if (
            not isinstance(proof, dict)
            or proof.get("target") not in TARGET_FIELDS
            or builder not in BUILDER_FIELDS
            or set(proof) - {"pr_state", "builder"} != set(fields) - {"builder"}
        ):
            problems.append(f"proofs[{i}] doesn't have exactly the expected fields")
            continue
        if "pr_state" in proof and (proof["pr_state"] not in PR_STATES or proof.get("pr") is None):
            problems.append(f"proofs[{i}].pr_state isn't closed or merged on a PR's proof")
            continue
        for field, kind in fields.items():
            value = proof[field]
            if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
                problems.append(f"proofs[{i}].{field} has the wrong type")
        if problems:
            continue
        if not PROJECT.match(f"{proof['repo']}@{proof['sha']}") or proof["outcome"] not in OUTCOMES:
            problems.append(f"proofs[{i}] has a bad repo, sha or outcome")
        if proof["tests_summary"] is not None and not (
            PLAIN.fullmatch(proof["tests_summary"]) and SUMMARY_LINE.fullmatch(proof["tests_summary"])
        ):
            problems.append(f"proofs[{i}].tests_summary isn't a plain pytest summary line")
        name = ENV_NAME if builder == "maturin" else CIBW_NAME
        if proof["harness"] != 2 or not all(
            isinstance(n, str) and name.fullmatch(n) for n in proof["workflow_env_applied"] + proof["skipped_env"]
        ):
            problems.append(f"proofs[{i}] has a bad harness or env name list")
        if builder == "maturin" and maturin_problem(proof):
            problems.append(f"proofs[{i}] has bad maturin fields")
        if proof["workflow_job"] is not None and not JOB_REF.fullmatch(proof["workflow_job"]):
            problems.append(f"proofs[{i}].workflow_job isn't file:job")
        if proof["workflow_note"] is not None and not NOTE.fullmatch(proof["workflow_note"]):
            problems.append(f"proofs[{i}].workflow_note isn't plain text")
        if proof["note"] not in (None, *HARNESS_LIMITS):
            problems.append(f"proofs[{i}].note is unknown")
        if proof["run_url"] != RUN_URL.format(id=proof["run_id"]):
            problems.append(f"proofs[{i}].run_url isn't its run's URL")
        if proof["target"] == "freethreaded" and import_problem(proof["outcome"], proof):
            problems.append(f"proofs[{i}] has inconsistent import check fields")
        if proof["key"] != key(proof["repo"], proof["pr"], proof["sha"], proof["target"]) or proof["key"] in keys:
            problems.append(f"proofs[{i}] has a bad or repeated key")
        keys.add(proof["key"])
    return problems


def merge(data: dict, records: list[dict]) -> dict:
    """Add records, keeping only the newest run (by date, then run id) for each key."""
    by_key = {p["key"]: p for p in data.get("proofs") or []}
    for record in records:
        old = by_key.get(record["key"])
        if old is None or (record["date"], record["run_id"]) > (old["date"], old["run_id"]):
            by_key[record["key"]] = record
    return {"schema": SCHEMA, "proofs": sorted(by_key.values(), key=lambda p: p["key"])}


def recent_runs(gh: Gh, recorded: set[int], now: dt.datetime | None = None) -> list[int]:
    """The run ids for --recent, oldest first."""
    now = now or dt.datetime.now(dt.timezone.utc)
    last = gh.last_record()
    start = now - dt.timedelta(days=FIRST_DAYS)
    if last:
        try:
            start = dt.datetime.fromisoformat(str(last).replace("Z", "+00:00"))
            start -= dt.timedelta(days=RECENT_OVERLAP_DAYS)
        except ValueError as error:
            raise Refused(f"the recorder's last run has a bad created_at {str(last)[:40]!r}") from error
    start = max(start, now - dt.timedelta(days=MAX_DAYS))
    ids = set()
    for run in gh.proof_runs(start.date().isoformat()):
        run_id = run.get("id")
        if _is_int(run_id) and run.get("conclusion") in ("success", "failure") and run_id not in recorded:
            ids.add(run_id)
    return sorted(ids)


def apply_pr_states(data: dict, plan: object) -> list[str]:
    """Set or clear pr_state from plan_proofs.py --json's pr_states; what changed, in words."""
    states = plan.get("pr_states") if isinstance(plan, dict) else None
    if not isinstance(states, list):
        raise Refused("the plan has no pr_states list")
    wanted: dict[tuple[str, int], str] = {}
    for s in states:
        if not (
            isinstance(s, dict)
            and isinstance(s.get("repo"), str)
            and PROJECT.match(f"{s['repo']}@{'0' * 40}")
            and _is_int(s.get("pr"))
            and s.get("state") in ("open", *PR_STATES)
        ):
            raise Refused(f"the plan has a bad pr_states entry: {str(s)[:120]}")
        wanted[(s["repo"].lower(), s["pr"])] = s["state"]
    changed = []
    for proof in data["proofs"]:
        state = wanted.get((proof["repo"].lower(), proof["pr"])) if proof["pr"] is not None else None
        if state is None or state == proof.get("pr_state", "open"):
            continue
        if state == "open":
            proof.pop("pr_state", None)
        else:
            proof["pr_state"] = state
        changed.append(f"{proof['key']}: PR {state}")
    return changed


def check_against(new_path: Path, old_path: Path) -> list[str]:
    """--check: the new file's problems, and any key of the committed file it lost."""
    if new_path.is_symlink() or new_path.stat().st_size > 5 * MAX_BYTES:
        return [f"{new_path} is a link or too big"]
    new = json.loads(new_path.read_text(encoding="utf-8"))
    problems = check(new)
    if problems or not old_path.exists():
        return problems
    old = {p["key"] for p in read(old_path)["proofs"]}
    lost = sorted(old - {p["key"] for p in new["proofs"]})
    return [f"it drops {len(lost)} recorded proofs ({', '.join(lost[:3])})"] if lost else []


def read(path: Path) -> dict:
    if not path.exists():
        return {"schema": SCHEMA, "proofs": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    problems = check(data)
    if problems:
        raise Refused(f"{path}: " + "; ".join(problems[:5]))
    return data


USAGE = (
    "usage: record_proofs.py [--data FILE] [--recent] [--keep-going] [--pr-states PLAN_JSON] [RUN_ID ...]\n"
    "       record_proofs.py --check NEW --against OLD"
)


def main(argv: list[str], gh: Gh | None = None) -> int:
    args = list(argv)
    if args[:1] == ["--check"]:
        if len(args) != 4 or args[2] != "--against":
            print(USAGE, file=sys.stderr)
            return 2
        try:
            problems = check_against(Path(args[1]), Path(args[3]))
        except (Refused, OSError, ValueError, KeyError, TypeError) as error:
            problems = [str(error)]
        for problem in problems[:10]:
            print(f"record_proofs: {args[1]}: {problem}", file=sys.stderr)
        return 1 if problems else 0
    path, states_path, recent, keep_going = DEFAULT_DATA, None, False, False
    while args and args[0].startswith("--"):
        if args[0] == "--data" and len(args) >= 2:
            path, args = Path(args[1]), args[2:]
        elif args[0] == "--pr-states" and len(args) >= 2:
            states_path, args = Path(args[1]), args[2:]
        elif args[0] == "--recent":
            recent, args = True, args[1:]
        elif args[0] == "--keep-going":
            keep_going, args = True, args[1:]
        else:
            break
    if not all(re.fullmatch(r"[0-9]{1,15}", a) for a in args) or not (args or recent or states_path):
        print(USAGE, file=sys.stderr)
        return 2
    gh = gh or Gh()
    try:
        data = read(path)
        ids = [int(a) for a in args]
        if recent:
            found = recent_runs(gh, {p["run_id"] for p in data["proofs"]})
            print(f"record_proofs: {len(found)} recent runs to check")
            ids += [i for i in found if i not in ids]
        records = []
        for run_id in ids:
            try:
                records.append(prove_run(gh, run_id))
            except Skipped as why:
                print(f"record_proofs: run {run_id} skipped: {why}")
            except Refused as why:
                if not keep_going:
                    raise
                print(f"::warning::record_proofs: run {run_id} left out: {why}")
            except Exception as error:  # noqa: BLE001 -- one upstream's run must not stop every night's record
                if not keep_going:
                    raise
                print(f"::warning::record_proofs: run {run_id} left out: {type(error).__name__}")
        merged = merge(data, records)
        changed = apply_pr_states(merged, json.loads(states_path.read_text(encoding="utf-8"))) if states_path else []
        problems = check(merged)
        if problems:
            raise Refused("; ".join(problems[:5]))
    except (Refused, OSError, ValueError, KeyError, TypeError) as error:
        print(f"record_proofs: {error}; nothing written", file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(merged, indent=1) + "\n", encoding="utf-8")
    for record in records:
        print(f"record_proofs: run {record['run_id']}: {record['key']} {record['outcome']}")
    for line in changed:
        print(f"record_proofs: {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
