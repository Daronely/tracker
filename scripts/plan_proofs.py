"""Which Upstream proof runs (.github/workflows/upstream-proof.yml) are due, for upstream-proof-weekly.yml.

    python3 scripts/plan_proofs.py            # the plan, in words
    python3 scripts/plan_proofs.py --json     # the plan as JSON
    python3 scripts/plan_proofs.py [--proofs FILE] --out PLAN.json   # both: the JSON to a file, the words printed

Uses the `gh` CLI (read access to public repositories is enough: the workflow gives it its read-only token). It reads
the two boards, data/upstream-fixes.json (win_arm64) and data/upstream-fixes-freethreaded.json (freethreaded), and
data/upstream-proofs.json, then:

1. For each package with status "proposed" (an open PR upstream) whose builder is cibuildwheel or maturin, and each
   open pull request linked from its row that counts (`relevant`), it reads the PR's current head commit from
   GitHub. The PR is queued as `owner/repo@sha[:subdir]#N` for the board's target, with the row's builder, when
   there's no proof for that repo#PR at that commit: it was never run, or its head moved. Not queued: repositories on
   SKIP (with the reason), PRs GitHub says are no longer open or that come from another repository's base, and
   inputs already dispatched (queued, running or finished, by the run's name: `Upstream proof: TARGET PROJECTS`, or
   `Upstream proof: TARGET maturin PROJECTS` for maturin) in the last LOOKBACK_DAYS, so a run that can't
   be recorded (it timed out, say) isn't dispatched again every week at the same commit. A cancelled run doesn't
   count, so it's tried again. At most CAP a target, never-proven PRs first, then by the board's rank; the rest are
   listed as held for next week.
2. For every recorded proof of a pull request, it reads the PR's state: `pr_states` lists each one as open, closed
   or merged, for record_proofs.py --pr-states, which marks the proofs of closed and merged PRs (and unmarks one that
   was reopened). The words output lists the closed and merged ones.

Nothing is dispatched or written here.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

if __package__:  # imported as scripts.plan_proofs (the tests)
    from . import record_proofs
else:
    import record_proofs

REPO = "wheelgap/tracker"
WORKFLOW = "upstream-proof.yml"
BOARDS = {"win_arm64": Path("data/upstream-fixes.json"), "freethreaded": Path("data/upstream-fixes-freethreaded.json")}
PROOFS = Path("data/upstream-proofs.json")
CAP = 25  # per target per week
LOOKBACK_DAYS = 35  # the dispatched runs read for inputs already tried (the proof artifacts are kept 30 days)
# Repositories whose PRs aren't proven automatically, and why. Keys are lowercase owner/repo.
SKIP = {
    "psycopg/psycopg": "the package is in a subfolder built with the project's own tooling",
    "kuelumbus/rdkit-pypi": "the build takes longer than the proof's 60 minutes",
    "google/tensorstore": "the build takes longer than the proof's 60 minutes",
    "opennmt/ctranslate2": "the build takes longer than the proof's 60 minutes",
}
REPO_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
SUBDIR = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*")
SHA = re.compile(r"[0-9a-f]{40}")
RUN_NAME = re.compile(r"Upstream proof: (win_arm64|freethreaded)(?: (maturin))? (\S+)")
BUILDERS = ("cibuildwheel", "maturin")  # the builders upstream-proof.yml can prove; "custom" rows aren't queued
TRIED = ("success", "failure", "timed_out", "neutral", "action_required")  # a cancelled or skipped run is tried again


class Gh:
    """The few `gh` calls this needs. Tests replace it with a fake."""

    def _api(self, path: str) -> object:
        done = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=120)
        if done.returncode != 0:
            raise RuntimeError(f"gh api {path.split('?')[0]} failed: {done.stderr.strip()[:200]}")
        return json.loads(done.stdout)

    def pull(self, repo: str, number: int) -> dict:
        return self._api(f"repos/{repo}/pulls/{number}")

    def dispatched(self, since: str) -> list[dict]:
        """The workflow_dispatch runs of upstream-proof.yml on main created since that date (YYYY-MM-DD)."""
        runs: list[dict] = []
        for page in range(1, 11):
            data = self._api(f"repos/{REPO}/actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&branch=main"
                             f"&created=%3E%3D{since}&per_page=100&page={page}")  # fmt: skip
            batch = data.get("workflow_runs") or [] if isinstance(data, dict) else []
            runs += batch
            if len(batch) < 100:
                break
        return runs


def pr_state(pull: dict) -> str:
    if pull.get("state") == "open":
        return "open"
    return "merged" if pull.get("merged") or pull.get("merged_at") else "closed"


def candidates(board: dict, target: str) -> list[dict]:
    """The board's counted open PRs on proposed cibuildwheel and maturin rows: {repo, dir, pr, rank, name, builder},
    one per repo#PR."""
    seen, out = set(), []
    for record in board.get("packages") or []:
        if record.get("status") != "proposed" or record.get("builder") not in BUILDERS:
            continue
        repo, subdir = str(record.get("repo") or ""), str(record.get("subdir") or ".")
        good_dir = subdir == "." or (SUBDIR.fullmatch(subdir) and ".." not in subdir.split("/"))
        if not REPO_NAME.fullmatch(repo) or not good_dir:
            continue
        for r in record.get("related") or []:
            if not (r.get("kind") == "pull request" and r.get("state") == "open" and r.get("relevant", True)):
                continue
            number = r.get("number")
            if not isinstance(number, int) or isinstance(number, bool) or not 0 < number < 10_000_000:
                continue
            if (repo.lower(), number) in seen:
                continue  # two packages from one repository (psycopg2 and psycopg2-binary)
            seen.add((repo.lower(), number))
            rank = record.get("rank") if isinstance(record.get("rank"), int) else 1_000_000
            out.append({"repo": repo, "dir": subdir, "pr": number, "rank": rank, "name": str(record.get("name")),
                        "builder": record["builder"]})  # fmt: skip
    return out


def projects_input(repo: str, sha: str, subdir: str, pr: int) -> str:
    return f"{repo}@{sha}" + (f":{subdir}" if subdir != "." else "") + f"#{pr}"


def tried_inputs(runs: list[dict]) -> set[tuple[str, str, str]]:
    """(target, builder, projects) of the runs that are queued, running, or finished with a result."""
    tried = set()
    for run in runs:
        match = RUN_NAME.fullmatch(str(run.get("display_title") or run.get("name") or ""))
        if not match:
            continue  # named before the workflow had run-name
        if run.get("status") == "completed" and run.get("conclusion") not in TRIED:
            continue
        tried.add((match.group(1), match.group(2) or "cibuildwheel", match.group(3).lower()))
    return tried


def plan(boards: dict[str, dict], proofs: list[dict], gh: Gh, today: dt.date | None = None) -> dict:
    today = today or dt.datetime.now(dt.timezone.utc).date()
    since = (today - dt.timedelta(days=LOOKBACK_DAYS)).isoformat()
    tried = tried_inputs(gh.dispatched(since))
    by_key = {p["key"]: p for p in proofs}
    pulls: dict[tuple[str, int], dict] = {}

    def pull(repo: str, number: int) -> dict:
        if (repo.lower(), number) not in pulls:
            pulls[(repo.lower(), number)] = gh.pull(repo, number)
        return pulls[(repo.lower(), number)]

    queue, held, skipped, current, already, closed = [], [], [], [], [], []
    for target, board in boards.items():
        due = []
        for c in candidates(board, target):
            label = f"{c['repo']}#{c['pr']} ({target})"
            if c["repo"].lower() in SKIP:
                skipped.append({"what": label, "why": SKIP[c["repo"].lower()]})
                continue
            try:
                p = pull(c["repo"], c["pr"])
            except RuntimeError as error:
                skipped.append({"what": label, "why": f"couldn't read the PR ({str(error)[:120]})"})
                continue
            head = (p.get("head") or {}).get("sha")
            base = ((p.get("base") or {}).get("repo") or {}).get("full_name") or ""
            if pr_state(p) != "open":
                closed.append({"what": label, "why": f"the board says open, GitHub says {pr_state(p)}"})
                continue
            if base.lower() != c["repo"].lower() or not isinstance(head, str) or not SHA.fullmatch(head):
                skipped.append({"what": label, "why": "GitHub's answer has another base repository or no head commit"})
                continue
            proof = by_key.get(record_proofs.key(c["repo"], c["pr"], head, target))
            if proof and proof["sha"] == head:
                current.append(label)
                continue
            projects = projects_input(c["repo"], head, c["dir"], c["pr"])
            if (target, c["builder"], projects.lower()) in tried:
                already.append(f"{projects} ({target}{', maturin' if c['builder'] == 'maturin' else ''})")
                continue
            due.append({"projects": projects, "target": target, "builder": c["builder"], "name": c["name"],
                        "rank": c["rank"], "why": "the head moved" if proof else "never proven"})  # fmt: skip
        due.sort(key=lambda d: (d["why"] != "never proven", d["rank"], d["projects"]))
        queue += due[:CAP]
        held += due[CAP:]

    states = []
    for proof in proofs:
        if proof["pr"] is None:
            continue
        try:
            state = pr_state(pull(proof["repo"], proof["pr"]))
        except RuntimeError as error:
            print(f"plan_proofs: {proof['key']}: {str(error)[:200]}", file=sys.stderr)
            continue
        states.append({"key": proof["key"], "repo": proof["repo"], "pr": proof["pr"], "state": state})
    return {
        "queue": [{"projects": d["projects"], "target": d["target"], "builder": d["builder"]} for d in queue],
        "queue_detail": queue,
        "held": held,
        "skipped": skipped,
        "current": current,
        "already_dispatched": already,
        "board_stale": closed,
        "pr_states": states,
    }


def words(result: dict) -> str:
    lines = [f"Queue ({len(result['queue'])}):"]
    lines += [f"  {d['target']:<12} {d['builder']:<12} {d['projects']}  ({d['name']}, {d['why']})"
              for d in result["queue_detail"]]  # fmt: skip
    if result["held"]:
        lines.append(f"Held for next week, over the cap of {CAP} a target ({len(result['held'])}):")
        lines += [f"  {d['target']:<12} {d['builder']:<12} {d['projects']}" for d in result["held"]]
    ended = [s for s in result["pr_states"] if s["state"] != "open"]
    lines.append(f"Proofs whose PR is closed or merged ({len(ended)}):")
    lines += [f"  {s['key']}: {s['state']}" for s in ended]
    lines.append(f"Already proven at the PR's head ({len(result['current'])}): " + ", ".join(result["current"]))
    if result["already_dispatched"]:
        lines.append("Dispatched recently at this head, not recorded (left alone): "
                     + ", ".join(result["already_dispatched"]))  # fmt: skip
    for s in result["skipped"]:
        lines.append(f"Skipped {s['what']}: {s['why']}")
    for s in result["board_stale"]:
        lines.append(f"Not queued {s['what']}: {s['why']}")
    return "\n".join(lines)


def main(argv: list[str], gh: Gh | None = None) -> int:
    args = list(argv)
    as_json, proofs_path, out = False, PROOFS, None
    while args:
        if args[0] == "--json":
            as_json, args = True, args[1:]
        elif args[0] in ("--proofs", "--out") and len(args) >= 2:
            if args[0] == "--proofs":
                proofs_path = Path(args[1])
            else:
                out = Path(args[1])
            args = args[2:]
        else:
            print("usage: plan_proofs.py [--proofs FILE] [--json | --out FILE]", file=sys.stderr)
            return 2
    try:
        boards = {t: json.loads(p.read_text(encoding="utf-8")) for t, p in BOARDS.items()}
        proofs = record_proofs.read(proofs_path)["proofs"]
        result = plan(boards, proofs, gh or Gh())
    except (record_proofs.Refused, RuntimeError, OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"plan_proofs: {error}", file=sys.stderr)
        return 1
    if out:
        out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=1) if as_json else words(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
