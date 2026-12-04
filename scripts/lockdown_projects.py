"""Run `wheelgap lockdown` on the committed uv.lock of each project in data/lockdown_projects.toml, for the Lockdown
page (build_lockdown_page.py).

    uv run --no-project --with "wheelgap==X.Y.Z" python scripts/lockdown_projects.py \
        data/lockdown_projects.toml lockdown/lockdown.json --previous data/lockdown.json

For each project: the default branch's HEAD commit from the GitHub API (with $GITHUB_TOKEN if it's set; it works
without one, at a lower rate limit), then the lockfile and the pyproject.toml beside it at that commit from
raw.githubusercontent.com into an empty temporary folder, and `python -m wheelgap lockdown uv.lock -p PY -t TARGETS
--json` there, with the wheelgap this Python has installed (scan.yml installs the scan's pin). The files are only
read: wheelgap lockdown reads the lockfile and never builds or installs anything, and no project's code runs.

One project's failure (a fetch, a timeout, a wheelgap error) doesn't stop the others: it gets an `error`, and if the
previous file (--previous) has a result for it with the same Python and targets, that result is kept, with its own
date and commit, beside the error. If no project could be checked this time, nothing is written and it exits 1, so
the previous file stays. The output is written whole or not at all; check_lockdown.py checks its shape.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

if __package__:  # imported as scripts.lockdown_projects (the tests)
    from . import check_lockdown
else:
    import check_lockdown

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
FETCH_TIMEOUT = 30  # seconds, per request
PROJECT_TIMEOUT = 150  # seconds for one wheelgap run
RUN_TIMEOUT = 15 * 60  # seconds for the whole run: projects after it are left unchecked
LOCK_LIMIT = 30_000_000  # bytes
PYPROJECT_LIMIT = 1_000_000
USER_AGENT = "wheelgap-tracker-lockdown"
# Environment variables a wheelgap run doesn't get: it needs no credentials.
SECRET_ENV = ("GITHUB_TOKEN", "GH_TOKEN", "ACTIONS_RUNTIME_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_TOKEN")

Fetch = Callable[[str, int, dict[str, str]], bytes]
Run = Callable[[Path, str, list[str], float], dict]


class ProjectError(Exception):
    """A project couldn't be checked; the message goes in its `error`."""


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_config(path: Path) -> dict:
    """The config, checked: {python, targets, projects: [{repo, lockfile}]}."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    python, targets, projects = data.get("python"), data.get("targets"), data.get("project")
    if not check_lockdown._match(check_lockdown.PYTHON, python):
        raise ValueError(f"{path}: python isn't a Python version")
    if not (isinstance(targets, list) and targets and all(check_lockdown._match(check_lockdown.TARGET, t) for t in targets)):
        raise ValueError(f"{path}: targets isn't a list of platforms")
    if not isinstance(projects, list) or not 0 < len(projects) <= check_lockdown.MAX_PROJECTS:
        raise ValueError(f"{path}: needs 1 to {check_lockdown.MAX_PROJECTS} [[project]] tables")
    out = []
    for p in projects:
        if not (
            isinstance(p, dict)
            and set(p) == {"repo", "lockfile"}
            and check_lockdown._match(check_lockdown.REPO, p["repo"])
            and check_lockdown._match(check_lockdown.LOCKFILE, p["lockfile"])
        ):
            raise ValueError(f"{path}: each [[project]] needs only repo (owner/name) and lockfile (a uv.lock path)")
        out.append({"repo": p["repo"], "lockfile": p["lockfile"]})
    if len({p["repo"].lower() for p in out}) != len(out):
        raise ValueError(f"{path}: a repo is listed twice")
    return {"python": python, "targets": list(targets), "projects": out}


def fetch(url: str, limit: int, headers: dict[str, str]) -> bytes:
    """GET `url`, at most `limit` bytes; any failure is a ProjectError."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT) as response:
            body = response.read(limit + 1)
    except urllib.error.HTTPError as err:
        raise ProjectError(f"{urllib.parse.urlsplit(url).netloc} answered HTTP {err.code}") from None
    except (urllib.error.URLError, OSError, TimeoutError) as err:
        reason = getattr(err, "reason", err)
        raise ProjectError(f"couldn't reach {urllib.parse.urlsplit(url).netloc}: {reason}") from None
    if len(body) > limit:
        raise ProjectError(f"{url.rsplit('/', 1)[-1]} is bigger than {limit:,} bytes")
    return body


def head(repo: str, get: Fetch, token: str | None) -> tuple[str, str]:
    """The default branch's name and its HEAD commit."""
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        info = json.loads(get(f"{API}/repos/{repo}", 1_000_000, headers))
        branch = info["default_branch"]
        if not check_lockdown._match(check_lockdown.BRANCH, branch):
            raise ProjectError("the default branch's name isn't a plain branch name")
        commit = json.loads(get(f"{API}/repos/{repo}/commits/{urllib.parse.quote(branch, safe='')}", 2_000_000, headers))
        sha = commit["sha"]
    except (ValueError, KeyError, TypeError):
        raise ProjectError("the GitHub API's answer wasn't the expected JSON") from None
    if not check_lockdown._match(check_lockdown.SHA, sha):
        raise ProjectError("the GitHub API's commit isn't a SHA")
    return branch, sha


def run_wheelgap(folder: Path, python: str, targets: list[str], timeout: float) -> dict:
    """`wheelgap lockdown` on folder/uv.lock, as JSON."""
    env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV}
    command = [sys.executable, "-m", "wheelgap", "lockdown", "uv.lock", "-p", python, "-t", ",".join(targets),
               "--json", "--color", "never"]  # fmt: skip
    try:
        process = subprocess.run(
            command, cwd=folder, env=env, capture_output=True, encoding="utf-8", timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        raise ProjectError(f"wheelgap took longer than {int(timeout)} seconds") from None
    except OSError as err:
        raise ProjectError(f"couldn't run wheelgap: {err}") from None
    # 1 is a report with gaps; anything else is an error.
    if process.returncode not in (0, 1):
        last = (process.stderr.strip().splitlines() or ["no message"])[-1]
        raise ProjectError(f"wheelgap exited {process.returncode}: {last}")
    try:
        report = json.loads(process.stdout)
    except ValueError:
        raise ProjectError("wheelgap's output wasn't JSON") from None
    if not isinstance(report, dict) or not isinstance(report.get("lockdown"), dict):
        raise ProjectError("wheelgap's report has no lockdown plan")
    return report


def _way_out(fix: object) -> list[dict]:
    """A split package's per-target fixes (wheelgap's `fix`), trimmed to what the page shows."""
    if not isinstance(fix, dict):
        return []
    out = []
    for target, cell in fix.items():
        if not isinstance(cell, dict):
            continue
        gap = cell.get("wheel") if cell.get("kind") == "gap_wheel" else None
        out.append({
            "target": target,
            "kind": cell.get("kind"),
            "version": cell.get("version") if cell.get("kind") == "upgrade" else None,
            "wheel": gap,
            "reason": cell.get("reason") if cell.get("kind") == "none" else None,
            "how": cell.get("how") if cell.get("kind") == "upgrade" else None,
        })  # fmt: skip
    return out


def summarize(report: dict) -> dict:
    """The fields of a project's entry that come from its wheelgap report."""
    plan = report["lockdown"]
    summary = report.get("summary")
    packages = summary.get("packages") if isinstance(summary, dict) else None
    try:
        return {
            "packages": packages,
            "file": plan["file"],
            "table": plan["table"],
            "allowed": [
                {"name": a["name"], "version": a.get("version"), "builds_on": list(a.get("builds_on", [])),
                 "source": a.get("source")}
                for a in plan["allowed"]
            ],  # fmt: skip
            "split": [
                {"name": s["name"], "version": s.get("version"), "builds_on": list(s["builds_on"]),
                 "wheel_on": list(s["wheel_on"]), "source": s.get("source"), "way_out": _way_out(s.get("fix"))}
                for s in plan["split"]
            ],  # fmt: skip
            "unknown": list(plan["unknown"]),
            "missing": [{"name": m["name"], "version": m.get("version"), "on": list(m["on"])} for m in plan["missing"]],
            "complete": plan["complete"],
            "settings": plan["settings"],
        }
    except (KeyError, TypeError, AttributeError):
        raise ProjectError("wheelgap's lockdown plan wasn't the expected shape") from None


def _error_entry(project: dict, error: str, when: str, previous: dict | None) -> dict:
    if previous is not None and previous.get("sha") is not None:
        return {**previous, "error": error}  # the last good result, with its own date and commit
    return {
        "repo": project["repo"], "lockfile": project["lockfile"], "branch": None, "sha": None, "generated": when,
        "packages": None, "file": None, "table": None, "allowed": [], "split": [], "unknown": [], "missing": [],
        "complete": None, "settings": None, "error": error,
    }  # fmt: skip


def _short(message: str) -> str:
    text = "".join(c if c.isprintable() else " " for c in message).strip() or "failed"
    return text[:297] + "..." if len(text) > 300 else text


def check_project(
    project: dict, config: dict, get: Fetch, run: Run, token: str | None, deadline: float
) -> tuple[dict, str | None]:
    """The project's entry (without `error`), and the wheelgap version that made it."""
    repo, lockfile = project["repo"], project["lockfile"]
    branch, sha = head(repo, get, token)
    folder_path = lockfile.rpartition("/")[0]
    pyproject = f"{folder_path}/pyproject.toml" if folder_path else "pyproject.toml"
    with tempfile.TemporaryDirectory(prefix="lockdown-") as tmp:
        folder = Path(tmp)
        (folder / "uv.lock").write_bytes(get(f"{RAW}/{repo}/{sha}/{lockfile}", LOCK_LIMIT, {}))
        try:
            (folder / "pyproject.toml").write_bytes(get(f"{RAW}/{repo}/{sha}/{pyproject}", PYPROJECT_LIMIT, {}))
        except ProjectError:
            pass  # wheelgap reads a uv.lock alone; the pyproject.toml only says where the settings go
        timeout = min(PROJECT_TIMEOUT, deadline - time.monotonic())
        if timeout <= 0:
            raise ProjectError("not checked: the run's time limit passed")
        report = run(folder, config["python"], config["targets"], timeout)
    entry = {"repo": repo, "lockfile": lockfile, "branch": branch, "sha": sha, "generated": now(), **summarize(report)}
    version = report.get("version")
    return entry, version if isinstance(version, str) else None


def collect(
    config: dict,
    previous: dict | None,
    get: Fetch | None = None,
    run: Run | None = None,
    token: str | None = None,
    run_timeout: float = RUN_TIMEOUT,
) -> tuple[dict, int]:
    """The whole file, and how many projects were checked this time. get and run default to fetch and run_wheelgap."""
    get = get or fetch
    run = run or run_wheelgap
    started = now()
    deadline = time.monotonic() + run_timeout
    same = (
        isinstance(previous, dict)
        and previous.get("python") == config["python"]
        and previous.get("targets") == config["targets"]
        and not check_lockdown.problems(previous)
    )
    before = {p["repo"].lower(): p for p in previous["projects"]} if same else {}
    projects, versions, checked = [], [], 0
    for project in config["projects"]:
        try:
            if time.monotonic() >= deadline:
                raise ProjectError("not checked: the run's time limit passed")
            entry, version = check_project(project, config, get, run, token, deadline)
            entry["error"] = None
            problems = check_lockdown._project(entry, set(config["targets"]))
            if problems:
                raise ProjectError("wheelgap's report didn't pass the shape check: " + problems[0])
            checked += 1
            if version:
                versions.append(version)
        except ProjectError as err:
            entry = _error_entry(project, _short(str(err)), started, before.get(project["repo"].lower()))
        except Exception as err:  # noqa: BLE001 - one project's surprise mustn't stop the rest
            entry = _error_entry(
                project, _short(f"{type(err).__name__}: {err}"), started, before.get(project["repo"].lower())
            )
        print(f"lockdown: {project['repo']}: " + (entry["error"] or f"{entry['packages']} packages"), file=sys.stderr)
        projects.append(entry)
    wheelgap = versions[0] if versions else (previous.get("wheelgap") if same else None)
    data = {
        "schema": 1, "generated": started, "wheelgap": wheelgap, "python": config["python"],
        "targets": config["targets"], "projects": projects,
    }  # fmt: skip
    return data, checked


def write(data: dict, path: Path) -> None:
    """Write `data` whole or not at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False, suffix=".tmp") as out:
        tmp = Path(out.name)
        out.write(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    try:
        tmp.chmod(0o644)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("config", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--previous", type=Path, help="the last published lockdown.json (default: OUT)")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    previous = None
    previous_path = args.previous or args.out
    try:
        previous = json.loads(previous_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    data, checked = collect(config, previous, token=os.environ.get("GITHUB_TOKEN") or None)
    if checked == 0:
        print("lockdown: no project could be checked; leaving the previous file as it was", file=sys.stderr)
        return 1
    if problems := check_lockdown.problems(data):
        print("lockdown: not writing a file that fails check_lockdown: " + "; ".join(problems[:5]), file=sys.stderr)
        return 1
    write(data, args.out)
    print(f"lockdown: checked {checked} of {len(data['projects'])} projects, wrote {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
