"""Check a lockdown.json from scripts/lockdown_projects.py before the commit job adds it to data/.

    python3 scripts/check_lockdown.py lockdown/lockdown.json

It comes from a job that ran third-party code (wheelgap from PyPI, on lockfiles downloaded from other projects), so
it's committed and published only if it has exactly the shape lockdown_projects.py writes: the expected keys and no
others, package names and versions that look like them, targets from the file's own list, short printable strings and
a size cap. Prints the problems and exits 1 if there are any. Standard library only, so the commit job runs no
third-party code. build_lockdown_page.py runs the same check before it builds the page.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

MAX_BYTES = 2_000_000
MAX_PROJECTS = 50
MAX_ROWS = 2_000  # allowed, split, unknown or missing entries in one project
KEYS = {"schema", "generated", "wheelgap", "python", "targets", "projects"}
PROJECT_KEYS = {
    *("repo", "lockfile", "branch", "sha", "generated", "packages", "file", "table"),
    *("allowed", "split", "unknown", "missing", "complete", "settings", "error"),
}
ALLOWED_KEYS = {"name", "version", "builds_on", "source"}
SPLIT_KEYS = {"name", "version", "builds_on", "wheel_on", "source", "way_out"}
WAY_OUT_KEYS = {"target", "kind", "version", "wheel", "reason", "how"}
MISSING_KEYS = {"name", "version", "on"}
KINDS = {"upgrade", "gap_wheel", "none"}
# The data fields a project has when it was checked (now, or on an earlier night it's carried over from).
CHECKED = ("branch", "sha", "packages", "file", "table", "complete", "settings")

REPO = re.compile(r"^[A-Za-z0-9-]{1,39}/(?!\.\.?$)[A-Za-z0-9._-]{1,100}$")
LOCKFILE = re.compile(r"^(?:(?!\.\.?/)[A-Za-z0-9._-]+/){0,5}uv\.lock$")  # no . or .. folders
SHA = re.compile(r"^[0-9a-f]{40}$")
BRANCH = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")
NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?$")
VERSION = re.compile(r"^[0-9A-Za-z.+!_-]{1,60}$")
PYTHON = re.compile(r"^3\.[0-9]{1,2}t?$")
TARGET = re.compile(r"^[a-z0-9_-]{1,40}$")
TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$")
SOURCE = re.compile(r"^[a-z_-]{1,20}$")
REASON = re.compile(r"^[a-z_]{1,40}$")
WHEEL = re.compile(r"^[A-Za-z0-9._+!-]{1,200}\.whl$")


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _text(value: object, limit: int, lines: bool = False) -> bool:
    """A non-empty string of at most `limit` printable characters (and newlines, with `lines`)."""
    if not isinstance(value, str) or not 0 < len(value) <= limit:
        return False
    return all(c.isprintable() or (lines and c == "\n") for c in value)


def _match(pattern: re.Pattern, value: object) -> bool:
    return isinstance(value, str) and pattern.match(value) is not None


def _optional(pattern: re.Pattern, value: object) -> bool:
    return value is None or _match(pattern, value)


def _targets(value: object, known: set[str]) -> bool:
    return isinstance(value, list) and all(isinstance(t, str) and t in known for t in value)


def _project(p: object, known: set[str]) -> list[str]:
    if not isinstance(p, dict):
        return ["a project isn't an object"]
    if set(p) != PROJECT_KEYS:
        return [f"a project's keys {sorted(set(p) ^ PROJECT_KEYS)} are missing or unexpected"]
    if not _match(REPO, p["repo"]):
        return ["a project's repo isn't owner/name"]
    repo = p["repo"]
    out = []
    if not _match(LOCKFILE, p["lockfile"]):
        out.append(f"{repo}: lockfile isn't a uv.lock path")
    if not _match(TIME, p["generated"]):
        out.append(f"{repo}: generated isn't a time")
    if p["error"] is not None and not _text(p["error"], 300):
        out.append(f"{repo}: error isn't a short string")
    checked = p["sha"] is not None
    if not checked:
        # Never checked: an error and nothing else.
        if p["error"] is None:
            out.append(f"{repo}: no sha and no error")
        if any(p[k] is not None for k in CHECKED) or any(p[k] for k in ("allowed", "split", "unknown", "missing")):
            out.append(f"{repo}: has results without a sha")
        return out
    if not _match(SHA, p["sha"]):
        out.append(f"{repo}: sha isn't a commit")
    if not _match(BRANCH, p["branch"]):
        out.append(f"{repo}: branch isn't a branch name")
    if not _count(p["packages"]) or p["packages"] > 100_000:
        out.append(f"{repo}: packages isn't a count")
    if not _text(p["file"], 100) or not (p["table"] is None or _text(p["table"], 100)):
        out.append(f"{repo}: file or table isn't a short string")
    if not isinstance(p["complete"], bool):
        out.append(f"{repo}: complete isn't true or false")
    if not _text(p["settings"], 50_000, lines=True):
        out.append(f"{repo}: settings isn't text")
    lists = {k: p[k] for k in ("allowed", "split", "unknown", "missing")}
    if not all(isinstance(v, list) and len(v) <= MAX_ROWS for v in lists.values()):
        return out + [f"{repo}: allowed, split, unknown or missing isn't a list"]
    for a in p["allowed"]:
        if not (
            isinstance(a, dict)
            and set(a) == ALLOWED_KEYS
            and _match(NAME, a["name"])
            and _optional(VERSION, a["version"])
            and _targets(a["builds_on"], known)
            and _optional(SOURCE, a["source"])
        ):
            out.append(f"{repo}: an allowed entry isn't {{name, version, builds_on, source}}")
            break
    for s in p["split"]:
        if not (
            isinstance(s, dict)
            and set(s) == SPLIT_KEYS
            and _match(NAME, s["name"])
            and _optional(VERSION, s["version"])
            and _targets(s["builds_on"], known)
            and _targets(s["wheel_on"], known)
            and _optional(SOURCE, s["source"])
            and isinstance(s["way_out"], list)
        ):
            out.append(f"{repo}: a split entry isn't {{name, version, builds_on, wheel_on, source, way_out}}")
            break
        for w in s["way_out"]:
            if not (
                isinstance(w, dict)
                and set(w) == WAY_OUT_KEYS
                and w["target"] in known
                and w["kind"] in KINDS
                and _optional(VERSION, w["version"])
                and _optional(WHEEL, w["wheel"])
                and _optional(REASON, w["reason"])
                and (w["how"] is None or _text(w["how"], 1_000))
            ):
                out.append(f"{repo}: {s['name']}'s way out isn't {{target, kind, version, wheel, reason, how}}")
                break
    if not all(_match(NAME, u) for u in p["unknown"]):
        out.append(f"{repo}: unknown isn't a list of names")
    for m in p["missing"]:
        if not (
            isinstance(m, dict)
            and set(m) == MISSING_KEYS
            and _match(NAME, m["name"])
            and _optional(VERSION, m["version"])
            and _targets(m["on"], known)
        ):
            out.append(f"{repo}: a missing entry isn't {{name, version, on}}")
            break
    if p["complete"] is True and (p["split"] or p["unknown"]):
        out.append(f"{repo}: complete, with split or unknown packages")
    return out


def problems(data: object) -> list[str]:
    if not isinstance(data, dict):
        return ["not a JSON object"]
    if set(data) != KEYS:
        return [f"keys {sorted(set(data) ^ KEYS)} missing or unexpected"]
    out = []
    if data["schema"] != 1:
        out.append(f"schema {data['schema']!r}, expected 1")
    if not _match(TIME, data["generated"]):
        out.append("generated isn't a time")
    if not _optional(VERSION, data["wheelgap"]):
        out.append("wheelgap isn't a version")
    if not _match(PYTHON, data["python"]):
        out.append("python isn't a Python version")
    targets = data["targets"]
    if not (isinstance(targets, list) and 0 < len(targets) <= 20 and all(_match(TARGET, t) for t in targets)):
        return out + ["targets isn't a short list of platforms"]
    projects = data["projects"]
    if not (isinstance(projects, list) and 0 < len(projects) <= MAX_PROJECTS):
        return out + ["projects isn't a list of 1 to 50 projects"]
    for p in projects:
        out += _project(p, set(targets))
    repos = [p["repo"] for p in projects if isinstance(p, dict) and isinstance(p.get("repo"), str)]
    if len(set(r.lower() for r in repos)) != len(repos):
        out.append("a repo is listed twice")
    if all(isinstance(p, dict) and p.get("sha") is None for p in projects):
        out.append("no project was checked")
    return out


def check_file(path: Path) -> list[str]:
    try:
        if path.stat().st_size > MAX_BYTES:
            return [f"bigger than {MAX_BYTES:,} bytes"]
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        return [str(err)]
    return problems(data)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: check_lockdown.py LOCKDOWN_JSON", file=sys.stderr)
        return 2
    found = check_file(Path(argv[0]))
    for problem in found[:20]:
        print(f"check_lockdown: {problem}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
