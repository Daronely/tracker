"""Rebuild, from PyPI's release history, how many top compiled packages shipped a wheel for each platform, month
by month since 2019, and write data/timeline.json for the Platform history page (build_platform_history.py).

    python3 scripts/build_timeline.py fetch data/coverage.json CACHE_DIR
    uv run --no-project --with packaging==26.1 python scripts/build_timeline.py compute data/coverage.json CACHE_DIR data/timeline.json
    python3 scripts/build_timeline.py check NEW_TIMELINE --against data/timeline.json

`fetch` downloads https://pypi.org/pypi/NAME/json for every package in the scan that isn't pure and had no lookup
error, and keeps only what `compute` needs (each file's name, upload time, yanked flag and type) as
CACHE_DIR/NAME.json. A file already in CACHE_DIR is kept, so start from an empty directory for fresh data. It exits 1
when more than MAX_MISSING of the packages couldn't be fetched.

`compute` reads those files and writes the timeline. It needs `packaging` (for wheel tags and PEP 440 versions), which
the scan's tools already bring in; `fetch` and `check` are standard library only. `check` validates a timeline's shape
and size and, with --against, that it is plausible next to the committed one (at least MIN_MONTHS months, no big drop
in packages, no share moving more than MAX_SHARE_MOVE points in a month both have), for the weekly workflow's commit
job, which runs no third-party code.

The rules, which the page's "How this is measured" section repeats:

- Only final releases count (no pre- or dev releases); yanked files are left out, and a release with nothing left
  isn't a release.
- Each month's point is the package's newest final release at the end of that month (00:00 UTC on the first day of
  the next month), with only the files uploaded by then. The current month's point is as of `generated`.
- A package counts that month only if that release has at least one wheel that isn't `any` ("compiled"), and counts
  for a platform if any of those files has a wheel for it, for any CPython version.
- Free-threaded is a share of the extension packages (`extensions`): the compiled ones with a wheel built for a CPython
  ABI. A wheel with ABI `none` (an executable or a shared library, such as ruff's or a CUDA library's) installs on a
  free-threaded Python as it is, so it has nothing to build.
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCHEMA = 1
START = (2019, 1)
SOURCE = "https://pypi.org/pypi/NAME/json"
USER_AGENT = "wheelgap-tracker-timeline (https://github.com/wheelgap/tracker)"
WORKERS = 8
ATTEMPTS = 4
MAX_MISSING = 0.05  # fetch fails, and compute refuses, past this share of packages without release data
MISSING_SHOWN = 50
GAINED_MONTHS = 3  # gained.win_arm64 compares now with the first day of the month this many months back
MAX_BYTES = 2_000_000  # check: a timeline is about 60 KB
# A package name that is safe as a file name in the cache (the scan's names are already normalized).
SAFE_NAME = re.compile(r"[A-Za-z0-9]([A-Za-z0-9._-]{0,200}[A-Za-z0-9])?", re.ASCII)

# The series, in data/timeline.json's order. Each platform's tags: what pip on that platform can install.
KEYS = (
    "intel_mac",
    "apple_silicon",
    "win_arm64",
    "win_amd64",
    "linux_aarch64",
    "linux_x86_64",
    "musl_x86_64",
    "freethreaded",
)
PLATFORMS = {
    # universal2, and the older fat builds that include x86_64, install on an Intel Mac.
    "intel_mac": re.compile(r"macosx_\d+_\d+_(x86_64|universal2|intel|universal|fat3|fat64)"),
    "apple_silicon": re.compile(r"macosx_\d+_\d+_(arm64|universal2)"),
    "win_arm64": re.compile(r"win_arm64"),
    "win_amd64": re.compile(r"win_amd64"),
    # manylinux only: musllinux wheels don't install on glibc Linux, and a bare linux_* tag can't be uploaded.
    "linux_aarch64": re.compile(r"manylinux(1|2010|2014|_\d+_\d+)_aarch64"),
    "linux_x86_64": re.compile(r"manylinux(1|2010|2014|_\d+_\d+)_x86_64"),
    "musl_x86_64": re.compile(r"musllinux_\d+_\d+_x86_64"),
}
FREE_THREADED_ABI = re.compile(r"cp3\d+t|abi3t")  # abi3t: the free-threaded stable ABI (Python 3.15+)
# A wheel built against CPython's C API: a Python extension module. Wheels with ABI `none` on a platform (ruff, ninja,
# CUDA libraries) hold executables or shared libraries that any Python installs, free-threaded ones included.
CPYTHON_ABI = re.compile(r"cp\d+[dmut]*|abi3t?")
# Each series key's denominator: free-threaded counts among the extension packages, everything else among the compiled.
DENOMINATORS = {"freethreaded": "extensions"}
# check_against(): how far a new timeline may move from the committed one before it is refused.
MIN_MONTHS = 80
MIN_COMPILED_SHARE = 0.90  # the latest month's compiled count, against the committed file's latest
MIN_PACKAGES_SHARE = 0.95
MAX_SHARE_MOVE = 15.0  # percentage points, for any series in any month both files have
CPYTHON = re.compile(r"cp(\d)(\d+)")

METHOD = (
    "For each package in today's scan that isn't pure Python, its release history from PyPI's JSON API. At the end "
    "of each month (00:00 UTC on the first day of the next one; the current month: when the data was fetched), take "
    "its newest final release (no pre- or dev releases), with only the files uploaded by then and none that are "
    "yanked. The package counts as compiled that month if that release has at least one wheel that isn't for "
    "`any` platform, and counts for a platform if one of its wheels is for that platform, for any CPython version. "
    "intel_mac: macosx x86_64, universal2, intel, universal, fat3 or fat64; apple_silicon: macosx arm64 or "
    "universal2; win_arm64 and win_amd64: those tags; linux_aarch64 and linux_x86_64: manylinux (not musllinux); "
    "musl_x86_64: musllinux x86_64. extensions counts the compiled packages with at least one wheel built for a "
    "CPython ABI (cp3XX, cp3XXt, abi3, abi3t), that is, Python extension packages; freethreaded counts the "
    "extension packages that ship a free-threaded build (a cp3XXt or abi3t ABI), so its share is of extensions, "
    "not of compiled. The package set is today's top packages, so it leaves out projects that fell out of the top "
    "or stopped existing (survivorship bias). one_config_away.win_arm64 lists every compiled package whose latest "
    "release has a win_amd64 wheel and no win_arm64 wheel: it already ships for Windows, just not for its ARM64 build. "
    "one_config_away.freethreaded lists every compiled package whose latest release has a wheel for CPython 3.14 "
    "(cp314, or abi3 from a CPython 3.14 or older tag) and neither a cp314t wheel nor an abi3t one (the "
    "free-threaded stable ABI): it already ships for 3.14, just not for its free-threaded build."
)


def wanted_packages(scan: dict) -> list[dict]:
    """The scan's packages that aren't pure and had no lookup error, as {rank, name}, by rank, with safe names."""
    rows = []
    for package in scan.get("packages", []):
        name, rank = package.get("name"), package.get("rank")
        if package.get("pure") or package.get("error") or not isinstance(name, str) or not isinstance(rank, int):
            continue
        if SAFE_NAME.fullmatch(name):
            rows.append({"rank": rank, "name": name})
    return sorted(rows, key=lambda row: row["rank"])


def load_scan(path: Path) -> dict:
    scan = json.loads(path.read_text(encoding="utf-8"))
    if scan.get("schema") != 1:
        sys.exit(f"build_timeline: coverage.json schema {scan.get('schema')!r}, expected 1")
    return scan


# -- fetch ------------------------------------------------------------------------------------------------------


def slim(project: dict, fetched: str) -> dict:
    """The parts of PyPI's JSON for a project that compute() reads."""
    return {
        "name": project["info"]["name"],
        "fetched": fetched,
        "releases": {
            version: [
                {
                    "filename": f["filename"],
                    "upload_time": f["upload_time_iso_8601"],
                    "yanked": bool(f.get("yanked", False)),
                    "packagetype": f["packagetype"],
                }
                for f in files
            ]
            for version, files in project["releases"].items()
        },
    }


def write_atomic(path: Path, text: str) -> None:
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False, suffix=".tmp") as out:
        out.write(text)
    Path(out.name).replace(path)


def fetch_one(name: str, cache: Path, opener=urllib.request.urlopen) -> tuple[str, str]:
    """(name, "ok" | "cached" | "failed: why") after fetching one project into the cache."""
    path = cache / f"{name}.json"
    if path.exists():
        return name, "cached"
    url = SOURCE.replace("NAME", urllib.parse.quote(name, safe=""))
    why = ""
    for attempt in range(ATTEMPTS):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with opener(request, timeout=60) as response:
                project = json.load(response)
            fetched = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            write_atomic(path, json.dumps(slim(project, fetched), separators=(",", ":")))
            return name, "ok"
        except urllib.error.HTTPError as error:
            why = f"HTTP {error.code}"
            if error.code == 404:
                break  # gone from PyPI: retrying won't help
        except (OSError, ValueError, KeyError, TypeError) as error:
            why = repr(error)
        time.sleep(2 * (attempt + 1))
    return name, f"failed: {why}"


def fetch(coverage: Path, cache: Path) -> int:
    names = [row["name"] for row in wanted_packages(load_scan(coverage))]
    cache.mkdir(parents=True, exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda name: fetch_one(name, cache), names))
    failed = [(name, why) for name, why in results if why.startswith("failed")]
    print(f"build_timeline: {len(names) - len(failed)} of {len(names)} packages in {cache}")
    for name, why in failed[:20]:
        print(f"  {name}: {why}")
    if names and len(failed) > MAX_MISSING * len(names):
        print(f"build_timeline: more than {MAX_MISSING:.0%} of the packages couldn't be fetched", file=sys.stderr)
        return 1
    return 0


# -- compute ----------------------------------------------------------------------------------------------------


def wheel_tags(filename: str):
    """The packaging Tags of a wheel's file name, or None if it isn't a valid wheel name."""
    from packaging.utils import InvalidWheelFilename, parse_wheel_filename
    from packaging.version import InvalidVersion

    try:
        return parse_wheel_filename(filename)[3]
    except (InvalidWheelFilename, InvalidVersion):
        return None


def tag_flags(tags) -> set[str]:
    """What a wheel's tags give: "compiled" (a platform that isn't `any`), "extension" (built for a CPython ABI), each
    key of KEYS it has a wheel for, and "any" for a wheel any platform installs."""
    flags: set[str] = set()
    for tag in tags:
        if tag.platform == "any":
            flags.add("any")
            continue
        flags.add("compiled")
        for key, pattern in PLATFORMS.items():
            if pattern.fullmatch(tag.platform):
                flags.add(key)
        if CPYTHON_ABI.fullmatch(tag.abi):
            flags.add("extension")
        if FREE_THREADED_ABI.fullmatch(tag.abi):
            flags.add("freethreaded")
    return flags


def share(row: dict, key: str) -> float | None:
    """A series row's percentage for `key`, of its denominator (DENOMINATORS); None when that is 0."""
    total = row.get(DENOMINATORS.get(key, "compiled"))
    if not isinstance(total, int) or isinstance(total, bool) or total <= 0:
        return None
    return row[key] * 100 / total


def file_flags(filename: str) -> set[str]:
    if not filename.endswith(".whl"):
        return set()
    tags = wheel_tags(filename)
    return tag_flags(tags) if tags is not None else set()


def parse_time(value: str) -> dt.datetime:
    when = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)


def releases(project: dict) -> list[dict]:
    """A project's final releases, newest version first, each {version, key, first, files: [(time, flags, filename,
    packagetype)]}: no pre- or dev releases, no yanked files, and no release that has no file left."""
    from packaging.version import InvalidVersion, Version

    out = []
    for version, files in (project.get("releases") or {}).items():
        try:
            key = Version(version)
        except InvalidVersion:
            continue
        if key.is_prerelease or key.is_devrelease:
            continue
        kept = [
            (parse_time(f["upload_time"]), file_flags(f["filename"]), f["filename"], f.get("packagetype"))
            for f in files
            if not f.get("yanked")
        ]
        if kept:
            kept.sort(key=lambda item: item[0])
            out.append({"version": version, "key": key, "first": kept[0][0], "files": kept})
    out.sort(key=lambda release: release["key"], reverse=True)
    return out


def at(history: list[dict], when: dt.datetime) -> tuple[dict, set[str]] | None:
    """The newest final release with a file uploaded before `when`, and the flags of its files uploaded by then."""
    for release in history:
        if release["first"] < when:
            flags: set[str] = set()
            for uploaded, file_flags_, _, _ in release["files"]:
                if uploaded < when:
                    flags |= file_flags_
            return release, flags
    return None


def months(now: dt.datetime) -> list[tuple[str, dt.datetime]]:
    """(label, cut-off) for each month from START to now's month: the first instant of the next month, or now."""
    out = []
    year, month = START
    while (year, month) <= (now.year, now.month):
        nxt = (year + month // 12, month % 12 + 1)
        cutoff = min(dt.datetime(*nxt, 1, tzinfo=dt.timezone.utc), now)
        out.append((f"{year}-{month:02d}", cutoff))
        year, month = nxt
    return out


def months_back(now: dt.datetime, count: int) -> dt.datetime:
    """The first day of the month `count` months before now's."""
    index = now.year * 12 + now.month - 1 - count
    return dt.datetime(index // 12, index % 12 + 1, 1, tzinfo=dt.timezone.utc)


def python_label(interpreter: str, abi: str) -> str | None:
    """The Python a wheel tag is for: "3.12", "3.13t" (free-threaded), "3.8+" (abi3), "3.15t+" (abi3t), or "py3" for
    a tag like py3-none, which any Python 3 installs. None for another interpreter (PyPy, GraalPy)."""
    generic = re.fullmatch(r"py(\d)", interpreter)
    if generic:
        return interpreter
    match = CPYTHON.fullmatch(interpreter)
    if not match:
        return None
    version = f"{match.group(1)}.{match.group(2)}"
    if abi == "abi3":
        return version + "+"
    if abi == "abi3t":
        return version + "t+"
    if FREE_THREADED_ABI.fullmatch(abi):
        return version + "t"
    return version


def python_sort_key(label: str) -> tuple[int, int, str]:
    generic = re.fullmatch(r"py(\d)", label)
    if generic:
        return int(generic.group(1)), -1, label
    major, minor = re.match(r"(\d+)\.(\d+)", label).groups()
    return int(major), int(minor), label


def pythons_for(release: dict, key: str) -> list[str]:
    """The CPython versions a release's wheels for one platform key cover, oldest first."""
    found = set()
    for _, _, filename, _ in release["files"]:
        if not filename.endswith(".whl"):
            continue
        for tag in wheel_tags(filename) or ():
            if tag.platform != "any" and key in tag_flags([tag]):
                label = python_label(tag.interpreter, tag.abi)
                if label:
                    found.add(label)
    return sorted(found, key=python_sort_key)


def py314_flags(release: dict) -> set[str]:
    """What a release's wheels (not `any`) give CPython 3.14: "cp314" for a cp314 wheel or an abi3 one from a CPython
    tag up to cp314, which 3.14 installs; "cp314t" for a cp314t wheel, or an abi3t one (the free-threaded stable ABI,
    for 3.15 and later), which the free-threaded share counts too."""
    found: set[str] = set()
    for _, _, filename, _ in release["files"]:
        if not filename.endswith(".whl"):
            continue
        for tag in wheel_tags(filename) or ():
            match = CPYTHON.fullmatch(tag.interpreter)
            if tag.platform == "any" or not match:
                continue
            version = (int(match.group(1)), int(match.group(2)))
            if tag.abi == "cp314" or (tag.abi == "abi3" and version <= (3, 14)):
                found.add("cp314")
            elif tag.abi == "cp314t" or tag.abi == "abi3t":
                found.add("cp314t")
    return found


def last_with(history: list[dict], key: str) -> dict | None:
    """The newest final release with a wheel for `key` (any of its files, whenever uploaded), or None."""
    return next((r for r in history if any(key in f for _, f, _, _ in r["files"])), None)


def has_sdist(release: dict) -> bool:
    return any(packagetype == "sdist" for _, _, _, packagetype in release["files"])


def compute(packages: list[dict], projects: dict[str, dict], now: dt.datetime) -> dict:
    """The timeline (without `generated` and the other top-level fields) for packages [{rank, name}], from
    projects {name: slim PyPI JSON}; a package without a project is left out."""
    histories = {row["name"]: releases(projects[row["name"]]) for row in packages if row["name"] in projects}
    ranks = {row["name"]: row["rank"] for row in packages}
    series = []
    for label, cutoff in months(now):
        counts = dict.fromkeys(KEYS, 0)
        compiled = extensions = 0
        for history in histories.values():
            found = at(history, cutoff)
            if not found or "compiled" not in found[1]:
                continue
            compiled += 1
            extensions += "extension" in found[1]
            for key in KEYS:
                counts[key] += key in found[1]
        series.append({
            "month": label,
            "as_of": cutoff.isoformat(timespec="seconds"),
            "compiled": compiled,
            "extensions": extensions,
            **counts,
        })  # fmt: skip

    since = months_back(now, GAINED_MONTHS)
    dropped, dropped_arm, gained, missing, one_away, one_away_ft = [], [], [], [], [], []
    for name, history in histories.items():
        latest = at(history, now)
        if not latest or "compiled" not in latest[1]:
            continue
        release, flags = latest
        rank = ranks[name]
        py314 = py314_flags(release)
        if "cp314" in py314 and "cp314t" not in py314:
            one_away_ft.append({"name": name, "rank": rank, "latest_version": release["version"]})
        last_mac = last_with(history, "intel_mac") if "intel_mac" not in flags else None
        if last_mac:
            dropped.append({
                "name": name,
                "rank": rank,
                "last_version": last_mac["version"],
                "last_pythons": pythons_for(last_mac, "intel_mac"),
                "latest_version": release["version"],
                "latest_has_sdist": has_sdist(release),
                "latest_has_apple_silicon": "apple_silicon" in flags,
                "latest_has_any_wheel": "any" in flags,
            })  # fmt: skip
        last_arm = last_with(history, "win_arm64") if "win_arm64" not in flags else None
        if last_arm:
            dropped_arm.append({
                "name": name,
                "rank": rank,
                "last_version": last_arm["version"],
                "last_pythons": pythons_for(last_arm, "win_arm64"),
                "latest_version": release["version"],
                "latest_has_sdist": has_sdist(release),
                "latest_has_win_amd64": "win_amd64" in flags,
                "latest_has_any_wheel": "any" in flags,
            })  # fmt: skip
        if "win_arm64" in flags:
            before = at(history, since)
            # Only projects that had a release then: a project first released since isn't a gain.
            if before and "win_arm64" not in before[1]:
                uploads = sorted(
                    (uploaded, r["version"])
                    for r in history
                    for uploaded, f, _, _ in r["files"]
                    if "win_arm64" in f and uploaded >= since
                ) or sorted(
                    (uploaded, release["version"]) for uploaded, f, _, _ in release["files"] if "win_arm64" in f
                )
                first, version = uploads[0]
                gained.append({"name": name, "rank": rank, "first_version": version, "month": f"{first:%Y-%m}"})
        else:
            if "win_amd64" in flags:
                one_away.append({"name": name, "rank": rank, "latest_version": release["version"]})
            missing.append({
                "name": name,
                "rank": rank,
                "latest_version": release["version"],
                "has_sdist": has_sdist(release),
                "has_win_amd64": "win_amd64" in flags,
                "last_win_arm64": last_arm["version"] if last_arm else None,
            })  # fmt: skip

    def by_rank(rows: list[dict]) -> list[dict]:
        return sorted(rows, key=lambda row: (row["rank"], row["name"]))

    return {
        "packages": len(histories),
        "series": series,
        "dropped": {"intel_mac": by_rank(dropped), "win_arm64": by_rank(dropped_arm)},
        "gained": {"since": f"{since:%Y-%m-%d}", "win_arm64": by_rank(gained)},
        "missing": {"win_arm64": by_rank(missing)[:MISSING_SHOWN]},
        "one_config_away": {"win_arm64": by_rank(one_away), "freethreaded": by_rank(one_away_ft)},
    }


def read_cache(cache: Path, packages: list[dict]) -> dict[str, dict]:
    projects = {}
    for row in packages:
        path = cache / f"{row['name']}.json"
        if path.is_file():
            project = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(project.get("fetched"), str):  # an older cache: the file's time is when it was fetched
                mtime = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc)
                project["fetched"] = mtime.isoformat(timespec="seconds")
            projects[row["name"]] = project
    return projects


def build(coverage: Path, cache: Path, out: Path, now: dt.datetime | None = None) -> dict:
    scan = load_scan(coverage)
    packages = wanted_packages(scan)
    projects = read_cache(cache, packages)
    if not packages or len(packages) - len(projects) > MAX_MISSING * len(packages):
        sys.exit(f"build_timeline: only {len(projects)} of {len(packages)} packages have release data in {cache}")
    now = now or dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    fetched = [p["fetched"] for p in projects.values() if isinstance(p.get("fetched"), str)]
    timeline = {
        "schema": SCHEMA,
        "generated": now.isoformat(timespec="seconds"),
        "fetched": min(fetched) if fetched else None,
        "source": SOURCE.replace("NAME", "<name>"),
        "coverage_generated": scan.get("generated"),
        "method": METHOD,
        **compute(packages, projects, now),
    }
    problems = check(timeline)
    if problems:
        sys.exit("build_timeline: " + "; ".join(problems))
    write_atomic(out, json.dumps(timeline, indent=1, ensure_ascii=False) + "\n")
    return timeline


# -- check ------------------------------------------------------------------------------------------------------


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _rows(value: object, fields: dict[str, type | tuple]) -> bool:
    return isinstance(value, list) and all(
        isinstance(row, dict) and all(isinstance(row.get(k), t) and not (t is int and isinstance(row.get(k), bool))
                                      for k, t in fields.items())
        for row in value
    )  # fmt: skip


def check(timeline: object) -> list[str]:
    """What's wrong with a timeline's shape ([] when nothing is). Standard library only."""
    if not isinstance(timeline, dict):
        return ["not a JSON object"]
    problems = []
    if timeline.get("schema") != SCHEMA:
        problems.append(f"schema {timeline.get('schema')!r}, expected {SCHEMA}")
    for field in ("generated", "source", "method"):
        if not isinstance(timeline.get(field), str):
            problems.append(f"{field} isn't a string")
    if not _is_int(timeline.get("packages")) or timeline["packages"] <= 0:
        problems.append("packages isn't a positive count")
    series = timeline.get("series")
    fields = {"month": str, "as_of": str, "compiled": int, "extensions": int, **dict.fromkeys(KEYS, int)}
    if not _rows(series, fields) or not series:
        problems.append("series isn't a list of {" + ", ".join(fields) + "}")
    else:
        labels = [row["month"] for row in series]
        if labels != sorted(set(labels)) or not all(re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", m) for m in labels):
            problems.append("series months aren't unique YYYY-MM, oldest first")
        if any(not 0 <= row["extensions"] <= row["compiled"] for row in series) or any(
            not 0 <= row[k] <= row[DENOMINATORS.get(k, "compiled")] for row in series for k in KEYS
        ):
            problems.append("a series count is outside 0..its denominator")
    dropped = timeline.get("dropped")
    if not isinstance(dropped, dict) or not _rows(dropped.get("intel_mac"), {
        "name": str, "rank": int, "last_version": str, "last_pythons": list, "latest_version": str,
        "latest_has_sdist": bool, "latest_has_apple_silicon": bool, "latest_has_any_wheel": bool,
    }):  # fmt: skip
        problems.append("dropped.intel_mac has another shape")
    if not isinstance(dropped, dict) or not _rows(dropped.get("win_arm64"), {
        "name": str, "rank": int, "last_version": str, "last_pythons": list, "latest_version": str,
        "latest_has_sdist": bool, "latest_has_win_amd64": bool, "latest_has_any_wheel": bool,
    }):  # fmt: skip
        problems.append("dropped.win_arm64 has another shape")
    gained = timeline.get("gained")
    if (
        not isinstance(gained, dict)
        or not isinstance(gained.get("since"), str)
        or not _rows(gained.get("win_arm64"), {"name": str, "rank": int, "first_version": str, "month": str})
    ):
        problems.append("gained has another shape")
    missing = timeline.get("missing")
    if not isinstance(missing, dict) or not _rows(
        missing.get("win_arm64"), {"name": str, "rank": int, "latest_version": str, "has_sdist": bool,
                                   "has_win_amd64": bool, "last_win_arm64": (str, type(None))}
    ):  # fmt: skip
        problems.append("missing.win_arm64 has another shape")
    # Added after the first timelines: optional, so a file from before it still passes.
    if "one_config_away" in timeline:
        away = timeline["one_config_away"]
        if not isinstance(away, dict) or not _rows(
            away.get("win_arm64"), {"name": str, "rank": int, "latest_version": str}
        ):
            problems.append("one_config_away.win_arm64 has another shape")
        elif "freethreaded" in away and not _rows(
            away["freethreaded"], {"name": str, "rank": int, "latest_version": str}
        ):
            problems.append("one_config_away.freethreaded has another shape")
    return problems


def check_against(timeline: dict, committed: object) -> list[str]:
    """Why a new timeline (which passed check()) is implausible next to the committed one ([] when it isn't). Fails
    closed: a committed file that can't be compared is a problem too. Standard library only."""
    if not isinstance(committed, dict) or check(committed):
        return ["the committed timeline can't be read to compare against"]
    problems = []
    series, old = timeline["series"], committed["series"]
    if len(series) < MIN_MONTHS:
        problems.append(f"only {len(series)} months, expected at least {MIN_MONTHS}")
    if series[-1]["compiled"] < MIN_COMPILED_SHARE * old[-1]["compiled"]:
        problems.append(
            f"the latest month has {series[-1]['compiled']} compiled packages, under {MIN_COMPILED_SHARE:.0%} of "
            f"the committed {old[-1]['compiled']}"
        )
    if timeline["packages"] < MIN_PACKAGES_SHARE * committed["packages"]:
        problems.append(
            f"{timeline['packages']} packages, under {MIN_PACKAGES_SHARE:.0%} of the committed {committed['packages']}"
        )
    before = {row["month"]: row for row in old}
    for row in series:
        then = before.get(row["month"])
        if then is None:
            continue
        for key in KEYS:
            new, was = share(row, key), share(then, key)
            if new is not None and was is not None and abs(new - was) > MAX_SHARE_MOVE:
                problems.append(f"{key} in {row['month']} moved {new - was:+.1f} points from the committed file")
    return problems


def read_json(path: Path) -> object:
    """A file's JSON, or None if it isn't a regular file of at most MAX_BYTES holding JSON."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def check_file(path: Path, committed: Path | None = None) -> int:
    """0 if `path` is a well-formed timeline and, with `committed`, a plausible successor to it; 1 otherwise."""
    timeline = read_json(path)
    if timeline is None:
        print(f"build_timeline: {path} isn't a regular JSON file of at most {MAX_BYTES:,} bytes", file=sys.stderr)
        return 1
    problems = check(timeline)
    if not problems and committed is not None:
        problems = check_against(timeline, read_json(committed))
    for problem in problems:
        print(f"build_timeline: {path}: {problem}", file=sys.stderr)
    return 1 if problems else 0


def main(argv: list[str]) -> int:
    usage = "usage: build_timeline.py fetch COVERAGE CACHE | compute COVERAGE CACHE OUT | check TIMELINE [--against COMMITTED]"
    if argv[:1] == ["fetch"] and len(argv) == 3:
        return fetch(Path(argv[1]), Path(argv[2]))
    if argv[:1] == ["compute"] and len(argv) == 4:
        timeline = build(Path(argv[1]), Path(argv[2]), Path(argv[3]))
        last = timeline["series"][-1]
        print(f"build_timeline: {timeline['packages']} packages, {len(timeline['series'])} months to {last['month']}")
        return 0
    if argv[:1] == ["check"] and len(argv) == 2:
        return check_file(Path(argv[1]))
    if argv[:1] == ["check"] and len(argv) == 4 and argv[2] == "--against":
        return check_file(Path(argv[1]), Path(argv[3]))
    print(usage, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
