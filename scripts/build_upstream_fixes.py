"""Windows on ARM, where the top Python packages stand: for each top package whose latest release ships a Windows x64 (win_amd64)
wheel but no Windows on ARM (win_arm64) one, find how its maintainers build wheels and, where it's unambiguous, the
exact change to their release workflow that adds win_arm64. Writes data/upstream-fixes.json for the page
build_windows_arm.py publishes.

    GITHUB_TOKEN=... python3 scripts/build_upstream_fixes.py fetch data/timeline.json CACHE_DIR
    uv run --no-project --with pyyaml==6.0.3 python scripts/build_upstream_fixes.py analyze data/timeline.json \\
        data/builds.json data/coverage.json CACHE_DIR data/upstream-fixes.json
    python3 scripts/build_upstream_fixes.py check NEW [--against data/upstream-fixes.json]

The candidates are `one_config_away.win_arm64` in data/timeline.json (build_timeline.py), the top TOP of them by rank.

`fetch` (standard library only) reads, for each candidate, its PyPI JSON (for the project URLs), and from its GitHub
repo, at the default branch's HEAD commit: every .github/workflows/*.yml, pyproject.toml, cibuildwheel.toml and any
cibuildwheel package-dir or config-file the workflows name. It also runs one issue search per repo for Windows on
ARM issues and pull requests. The GitHub API calls send GITHUB_TOKEN (read-only is enough; locally, `gh auth token`);
files come from raw.githubusercontent.com at the commit, without the token. Each response is cached in
CACHE_DIR/http, so a second run is free, and each package's findings go to CACHE_DIR/bundles/NAME.json. Start from an
empty directory for fresh data. It exits 1 when more than MAX_FAILED of the packages couldn't be fetched.

`analyze` reads only the bundles (no network) and needs PyYAML. Upstream files are untrusted text: they are parsed
with yaml.safe_load / yaml.compose and tomllib, never run. A diff is produced only for a clean insertion into a
literal list (a runner in a matrix list, or a maturin-action matrix entry), and only if the edited file still parses
and loads to the original plus exactly that one item; anything else is described in words instead.

`check` validates a file's shape for the weekly workflow's commit job (standard library only), and with --against,
that it is plausible next to the committed one.

Build-lab evidence comes from data/builds.json (targets "3.14 win-arm64" and "3.14t win-arm64"). `analyze` reads it,
and build_windows_arm.py reads it again at publish time, so new lab results show without waiting for a refresh.

`--target freethreaded` (before the command) does the same for free-threaded CPython 3.14, for build_free_threaded.py:

    GITHUB_TOKEN=... python3 scripts/build_upstream_fixes.py --target freethreaded fetch data/timeline.json CACHE_DIR
    uv run --no-project --with pyyaml==6.0.3 python scripts/build_upstream_fixes.py --target freethreaded analyze \\
        data/timeline.json data/builds.json data/coverage.json CACHE_DIR data/upstream-fixes-freethreaded.json
    python3 scripts/build_upstream_fixes.py --target freethreaded check NEW [--against COMMITTED]

The candidates are `one_config_away.freethreaded`; the repo, files, archived/moved/unmaintained rules and statuses are
shared. What differs: the fetch also reads Cargo.toml (PyO3's version), the issue search looks for pull requests that
mention free-threading in their title or body (two searches, since GitHub allows five ORs a query), and the analysis
(the "free-threaded" section below) reads cibuildwheel's build/skip selection and version, or maturin-action's
interpreters and PyO3. Its file has `"target": "freethreaded"`, and one more status, gil-on. The default target,
win_arm64, writes exactly what it did before targets existed (tests/upstream_fixtures/windows_records.json).
"""

from __future__ import annotations

import concurrent.futures
import copy
import datetime as dt
import difflib
import fnmatch
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCHEMA = 1
TOP = 120
USER_AGENT = "wheelgap-tracker-upstream-fixes (https://github.com/wheelgap/tracker)"
API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
PYPI = "https://pypi.org/pypi/NAME/VERSION/json"  # one release's JSON: small, unlike a big project's full one
ATTEMPTS = 4
MAX_FAILED = 0.10  # fetch fails, and check refuses, past this share of packages that couldn't be fetched
MAX_WORKFLOWS = 60
MAX_FILE_BYTES = 512_000
MAX_RESPONSE_BYTES = 4_000_000
MAX_BYTES = 4_000_000  # check: the whole file
MAX_DIFF_BYTES = 20_000
SEARCH_GAP = 2.5  # seconds between uncached issue searches: the search API allows 30 a minute
MAX_RELATED = 5
LAB_TARGETS = ("3.14 win-arm64", "3.14t win-arm64")
LAB_MAIN = "3.14 win-arm64"

ARM_RUNNER = "windows-11-arm"
# The Windows x64 runner labels a diff may sit next to (GitHub's hosted images).
WINDOWS_X64 = ("windows-latest", "windows-2022", "windows-2025")
# cibuildwheel: the first release whose docs list windows-11-arm (GitHub Actions example config, pypa/cibuildwheel#2468).
CIBW_MIN = (3, 0, 1)
SOURCES = {
    "cibuildwheel_platforms": "https://cibuildwheel.pypa.io/en/stable/platforms/#windows-arm64",
    "cibuildwheel_archs": "https://cibuildwheel.pypa.io/en/stable/options/#archs",
    "cibuildwheel_build_identifiers": "https://cibuildwheel.pypa.io/en/stable/options/#build-skip",
    "cibuildwheel_example": "https://cibuildwheel.pypa.io/en/stable/ci-services/#github-actions",
    "cibuildwheel_changelog": "https://cibuildwheel.pypa.io/en/stable/changelog/",
    "cibuildwheel_docs_pr": "https://github.com/pypa/cibuildwheel/pull/2468",
    "maturin_action": "https://github.com/PyO3/maturin-action#readme",
    "maturin_generate_ci": "https://github.com/PyO3/maturin/blob/main/src/ci/github/__snapshot__/github_default.yml",
    "pytorch_index": "https://download.pytorch.org/whl/cpu/",
}

# Statuses, in the page's order. `change` is what the upstream analysis found; `status` adds the lab's evidence.
STATUSES = {
    "ready": "ready",
    "ready-untested": "ready, untested",
    "lab-failed": "lab build failed",
    "proposed": "open PR upstream",
    "done-upstream": "already done upstream",
    "released-elsewhere": "released elsewhere, not on PyPI",
    "manual": "needs a manual change",
    "custom": "custom build",
    "unmaintained": "unmaintained",
    "not-linked": "repo not linked on PyPI",
    "blocked": "blocked",
    "not-checked": "not checked",
}
CHANGES = (
    "diff", "done-upstream", "released-elsewhere", "manual", "custom", "unmaintained", "not-linked", "blocked",
    "not-checked",
)  # fmt: skip
# An open pull request upstream (status "proposed") outranks these findings, and no others: a finding that the change
# is already made, released elsewhere, blocked or unmaintained says more than a pull request does.
PROPOSED_OVER = ("diff", "manual", "custom")
BUILDERS = ("cibuildwheel", "maturin", "custom")

SAFE_NAME = re.compile(r"[A-Za-z0-9]([A-Za-z0-9._-]{0,200}[A-Za-z0-9])?", re.ASCII)
OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
REPO_NAME = r"[A-Za-z0-9._-]{1,100}"
FULL_NAME = re.compile(rf"{OWNER}/{REPO_NAME}", re.ASCII)
SHA = re.compile(r"[0-9a-f]{40}", re.ASCII)
SAFE_PATH = re.compile(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*", re.ASCII)
GITHUB_URL = re.compile(rf"https?://(?:www\.)?github\.com/({OWNER})/({REPO_NAME})(?:[/#?].*)?", re.ASCII)
NOT_OWNERS = {"sponsors", "orgs", "users", "features", "topics", "apps", "marketplace", "settings", "about"}
SOURCE_LABEL = re.compile(
    r"(source|sources|source code|sourcecode|repository|repo|code|github|homepage|home|home page|source repository|"
    r"download)",  # Download: tensorflow and ortools link only github.com/OWNER/REPO/tags or /releases there
    re.IGNORECASE,
)
# Repos PyPI doesn't link, each confirmed by hand on 2026-11-28 with `gh api repos/OWNER/REPO` (public, not
# archived) and the package name in that repo's build config: {PyPI name: (owner/repo, directory of the package)}.
REPO_OVERRIDES = {
    "numpy-financial": ("numpy/numpy-financial", "."),  # pyproject.toml: name = "numpy-financial"
    "capstone": ("capstone-engine/capstone", "bindings/python"),  # bindings/python/setup.py: name='capstone'
    "ndindex": ("Quansight-Labs/ndindex", "."),  # pyproject.toml: name="ndindex"
    "apache-beam": ("apache/beam", "sdks/python"),  # sdks/python/setup.py: PACKAGE_NAME = 'apache-beam'
    "mitmproxy-rs": ("mitmproxy/mitmproxy_rs", "mitmproxy-rs"),  # mitmproxy-rs/pyproject.toml: name = "mitmproxy_rs"
    "pylance": ("lance-format/lance", "python"),  # python/pyproject.toml: name = "pylance"
    "osqp": ("osqp/osqp-python", "."),  # pyproject.toml: name = "osqp"
    "openai-harmony": ("openai/harmony", "."),  # pyproject.toml: name = "openai-harmony"
    "sqlite-vec": ("asg017/sqlite-vec", "."),  # release.yaml: twine upload .sqlite-dist/pip/*
}
# Wheel indexes besides PyPI that the tracker already knows serve these projects (site/check/driver.py's snapshot).
PYTORCH_INDEX = "https://download.pytorch.org/whl/cpu/"
# A URL the page may link to: only ones this script builds.
SAFE_LINK = re.compile(
    r"https://(github\.com|pypi\.org|download\.pytorch\.org)/[A-Za-z0-9._~/#?=&%+:@-]{1,500}", re.ASCII
)

METHOD = (
    "The candidates are the compiled packages in PyPI's top 5,000 whose latest release has a win_amd64 wheel and no "
    "win_arm64 one (one_config_away.win_arm64 in data/timeline.json), the top {top} by rank. Blocked, from PyPI's own "
    "data: a CUDA 12 package whose CUDA 13 counterpart ships win_arm64 (NVIDIA builds Windows on ARM for CUDA 13 "
    "only), and a closed-source vendor build (a proprietary licence and no source repo), which only the publisher "
    "can add. Released elsewhere: a PyTorch project whose win_arm64 wheels for the same release series are on "
    "download.pytorch.org but not PyPI. The source repo is the GitHub repo the PyPI project URLs (Source, Repository, "
    "Code, Homepage, Download and the like) point at, only when they all agree, or one in a short hand-checked list; "
    "otherwise the repo isn't linked on PyPI. An archived repo whose description or README names its new GitHub home "
    "is followed there (the package's directory in it); one that doesn't is blocked. A repo whose README says it's "
    "unmaintained or deprecated, or with nothing pushed for 18 months, no maintainer comment in a year and no open "
    "pull request about it, is unmaintained and gets no diff. At the default "
    "branch's HEAD commit, every .github/workflows file, pyproject.toml and cibuildwheel.toml are read (parsed as YAML "
    "and TOML, never run). The wheel builder is cibuildwheel (pypa/cibuildwheel or a cibuildwheel command) or maturin "
    "(PyO3/maturin-action) in the job that builds the Windows wheels, otherwise custom. If windows-11-arm, ARM64 "
    "archs or an aarch64 Windows target is already in that build, the change is already done upstream. A diff is "
    "given only when it is a clean insertion into a literal list: windows-11-arm next to windows-latest, "
    "windows-2022 or windows-2025 in the build job's matrix (cibuildwheel), or a matrix entry with runner "
    "windows-11-arm and target aarch64 next to the x64 one (maturin-action), and only if nothing restricts Windows "
    "to x64 (cibuildwheel archs, build/skip selectors, x64-only steps or settings, steps that run only on the x64 "
    "runner, artifact names both Windows jobs would share). The edited file must parse and load to the original plus "
    "exactly that item. Anything else is described in words. Lab evidence is the wheelgap build lab's sdist build "
    "and import on GitHub's windows-11-arm runner (data/builds.json), not a run of the project's own workflow. A "
    "repo with an open pull request about Windows on ARM (a title search) that isn't a draft or a bot's and changes "
    "a file the wheel build uses (the workflow of a job that builds wheels: cibuildwheel, maturin-action or a custom "
    "wheel job; a script that job runs; or the package's build configuration: pyproject.toml, setup.py, setup.cfg, "
    "cibuildwheel.toml, Cargo.toml, CMakeLists.txt, meson.build; or a file in .github/, ci/, tools/, scripts/ or "
    "packaging/ whose path names wheels, or arm64 or aarch64 together with win or windows; not only tests or other "
    "CI) has status proposed when the finding is a "
    "diff, a manual change or a custom build; an already-done, released-elsewhere, blocked or unmaintained finding "
    "keeps its own status. Other open ones are listed but not counted."
)


# -- shared helpers (standard library) ---------------------------------------------------------------------------


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False, suffix=".tmp") as out:
        out.write(text)
    Path(out.name).replace(path)


def candidates(timeline: dict, top: int = TOP, target: str = "win_arm64") -> list[dict]:
    """The top `top` of one_config_away.<target> by rank, as {rank, name, version}."""
    rows = (timeline.get("one_config_away") or {}).get(target)
    if not isinstance(rows, list):
        sys.exit(f"build_upstream_fixes: data/timeline.json has no one_config_away.{target} (rebuild it)")
    out = []
    for row in sorted(rows, key=lambda r: (r["rank"], r["name"])):
        if isinstance(row.get("name"), str) and SAFE_NAME.fullmatch(row["name"]):
            out.append({"rank": row["rank"], "name": row["name"], "version": row["latest_version"]})
    return out[:top]


PROPRIETARY = re.compile(r"(?i)proprietary")


def vendor_block(pypi: dict, target: str = "win_arm64") -> str | None:
    """Why a package with no source repo is blocked, from its PyPI data (fetch_one's `pypi`), or None.

    For Windows on ARM, a CUDA 12 package (NAME-cu12) whose CUDA 13 counterpart (NAME-cu13 or NAME) ships a win_arm64
    wheel: NVIDIA builds Windows on ARM for CUDA 13 only. Otherwise, a proprietary licence: a closed-source vendor
    build."""
    counterpart = pypi.get("cuda13") or {}
    wheel = TARGET_WHEEL[target]
    if target == "win_arm64" and counterpart.get("win_arm64"):
        return (f"CUDA 12 has no Windows on ARM build; the CUDA 13 packages do ({counterpart['name']} "
                f"{counterpart['version']} ships win_arm64)")  # fmt: skip
    who = str(pypi.get("author") or pypi.get("maintainer") or "the publisher").strip()[:60]
    text = " ".join(str(pypi.get(k) or "") for k in ("license", "license_expression")).strip()
    classifiers = [c for c in re.split(r"(?=License ::)", str(pypi.get("classifiers") or "")) if c.strip()]
    marked = [c for c in classifiers if PROPRIETARY.search(c)]
    # Proprietary only when the licence says so: its text, or (with no text) every licence classifier.
    if PROPRIETARY.search(text) or (not text and classifiers and len(marked) == len(classifiers)):
        return f"closed-source vendor build (proprietary licence); only {who} can add a {wheel} wheel"
    # A licence that is partly proprietary, with no source on PyPI and no repo linked: binaries only.
    if (marked or re.search(r"LicenseRef-", text)) and pypi.get("has_sdist") is False and not pypi.get("repo_linked"):
        return f"binaries only (no sdist on PyPI, no source repo linked); only {who} can add a {wheel} wheel"
    return None


def _version_key(version: str) -> tuple:
    return tuple(int(p) if p.isdigit() else 0 for p in re.split(r"[.+-]", version)[:4])


def lab_results(builds: object, targets: tuple[str, ...] = LAB_TARGETS) -> dict[str, dict[str, dict]]:
    """{canonical name: {target: result}} for these lab targets (the Windows on ARM ones by default): per package and
    target, the result for the newest version the lab built, the latest-dated one for that version."""
    out: dict[str, dict[str, dict]] = {}
    if not isinstance(builds, dict) or not isinstance(builds.get("results"), list):
        return out
    for r in builds["results"]:
        if not isinstance(r, dict) or r.get("target") not in targets or not isinstance(r.get("name"), str):
            continue
        if not isinstance(r.get("version"), str):
            continue
        slot = out.setdefault(canonical(r["name"]), {})
        old = slot.get(r["target"])
        key = (_version_key(r["version"]), str(r.get("date") or ""))
        if old is None or key > (_version_key(old["version"]), str(old.get("date") or "")):
            slot[r["target"]] = r
    return out


def lab_kind(result: dict | None) -> tuple[str, str]:
    """(kind, words) for one lab result, using build_lab.lab_verdict (the site's own wording)."""
    if result is None:
        return "none", "no lab result yet"
    if __package__:
        from . import build_lab
    else:
        import build_lab
    verdict = build_lab.lab_verdict(result)
    return verdict["kind"], verdict["text"]


def lab_summary(result: dict | None) -> dict | None:
    if result is None:
        return None
    kind, text = lab_kind(result)
    log = result.get("log")
    return {
        "version": result.get("version"),
        "outcome": result.get("outcome"),
        "import": result.get("import"),
        "reason": result.get("reason"),
        "kind": kind,
        "verdict": text,
        "date": result.get("date"),
        "log": log if isinstance(log, str) and SAFE_LINK.fullmatch(log) else None,
    }


def open_pull_requests(related: list[dict] | None) -> list[dict]:
    """The open pull requests that change the wheel build (`relevant`, set by analyze_bundle(); a bot's sync or a
    change elsewhere in the repo doesn't count)."""
    return [
        r for r in related or []
        if r.get("kind") == "pull request" and r.get("state") == "open" and r.get("relevant", True)
    ]  # fmt: skip


def final_status(change: str, lab: dict | None, related: list[dict] | None = None, target: str = "win_arm64") -> str:
    """The page's status: the upstream finding; an open pull request about the platform in the repo, which a new
    one would duplicate; and for a diff, what the lab saw (Windows on ARM: windows-11-arm, Python 3.14; free-threaded:
    3.14t on Linux x86-64, where a build whose import turns the GIL back on is "gil-on")."""
    if change in PROPOSED_OVER and open_pull_requests(related):
        return "proposed"
    if change != "diff":
        return change
    if lab is None:
        return "ready-untested"
    if lab["kind"] == "works":
        return "ready"
    if target == "freethreaded" and lab["kind"] == "gil":
        return "gil-on"
    if lab["kind"] in ("pure", "partial"):  # built, but with no compiled module: no evidence the compiled part works
        return "ready-untested"
    return "lab-failed"


# -- fetch (standard library) ------------------------------------------------------------------------------------


class Fetcher:
    """GET with a file cache, retries, and the token sent to api.github.com only."""

    def __init__(self, cache: Path, token: str | None, opener=urllib.request.urlopen, sleep=time.sleep):
        self.cache = cache / "http"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.token = token
        self.opener = opener
        self.sleep = sleep
        self.last_search = 0.0
        self.search_lock = threading.Lock()

    def get(self, url: str, accept: str = "application/json") -> tuple[int, str]:
        """(status, body): 200 with the body, 404 with "", or raises OSError after the retries."""
        key = hashlib.sha256(f"{accept} {url}".encode()).hexdigest()
        path = self.cache / f"{key}.json"
        if path.is_file():
            hit = json.loads(path.read_text(encoding="utf-8"))
            return hit["status"], hit["body"]
        if "/search/" in url:
            with self.search_lock:  # one search at a time, SEARCH_GAP apart
                wait = self.last_search + SEARCH_GAP - time.monotonic()
                if wait > 0:
                    self.sleep(wait)
                try:
                    return self._fetch(url, accept, path)
                finally:
                    self.last_search = time.monotonic()
        return self._fetch(url, accept, path)

    def _fetch(self, url: str, accept: str, path: Path) -> tuple[int, str]:
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        if url.startswith(API + "/") and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
            headers["X-GitHub-Api-Version"] = "2022-11-28"
        why = ""
        for attempt in range(ATTEMPTS):
            try:
                with self.opener(urllib.request.Request(url, headers=headers), timeout=60) as response:
                    body = response.read(MAX_RESPONSE_BYTES + 1)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise OSError(f"{url}: response over {MAX_RESPONSE_BYTES} bytes")
                text = body.decode("utf-8", errors="replace")
                write_atomic(path, json.dumps({"url": url, "status": 200, "body": text}))
                return 200, text
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    write_atomic(path, json.dumps({"url": url, "status": 404, "body": ""}))
                    return 404, ""
                why = f"HTTP {error.code}"
                if error.code in (403, 429):  # rate limited: wait for the reset, up to a minute
                    reset = error.headers.get("Retry-After") or ""
                    self.sleep(min(60, int(reset)) if reset.isdigit() else 20 * (attempt + 1))
                    continue
            except (OSError, ValueError) as error:
                why = repr(error)
            self.sleep(2 * (attempt + 1))
        raise OSError(f"{url}: {why}")


def pick_repo(info: dict) -> tuple[str | None, list[str]]:
    """(owner/name, every GitHub repo seen): a repo only when every source-like project URL that points at GitHub
    names the same one."""
    urls = []
    for label, url in (info.get("project_urls") or {}).items():
        if isinstance(label, str) and isinstance(url, str) and SOURCE_LABEL.fullmatch(label.strip()):
            urls.append(url.strip())
    if isinstance(info.get("home_page"), str):
        urls.append(info["home_page"].strip())
    seen: dict[str, str] = {}
    for url in urls:
        match = GITHUB_URL.fullmatch(url)
        if not match or match.group(1).lower() in NOT_OWNERS:
            continue
        repo = match.group(2)
        repo = repo[:-4] if repo.endswith(".git") else repo
        if not repo or repo in (".", ".."):
            continue
        full = f"{match.group(1)}/{repo}"
        seen.setdefault(full.lower(), full)
    found = sorted(seen.values())
    return (found[0] if len(found) == 1 else None), found


EXTRA_PATH = re.compile(r"(?:package-dir|config-file|CIBW_CONFIG_FILE)\s*[:=]\s*['\"]?([A-Za-z0-9._/{}-]{1,200})")


def extra_paths(texts: list[str]) -> list[str]:
    """pyproject.toml in each cibuildwheel package-dir, and each config-file, the workflows name (literal paths)."""
    out = []
    for text in texts:
        for value in EXTRA_PATH.findall(text):
            value = value.strip("/")
            while value.startswith("./"):
                value = value[2:]
            if "{package}" in value:
                value = value.replace("{package}", ".").removeprefix("./")
            if value.endswith((".toml", ".cfg")):
                path = value
            elif value in ("", "."):
                continue
            else:
                path = f"{value}/pyproject.toml"
            if SAFE_PATH.fullmatch(path) and ".." not in path.split("/") and path not in out:
                out.append(path)
    return out[:10]


MOVED = re.compile(r"(?i)\b(moved|migrated|relocated|new home|now lives|now developed|has moved)\b")
GITHUB_TREE = re.compile(
    rf"https?://(?:www\.)?github\.com/({OWNER})/({REPO_NAME})(?:/tree/[^/\s)>\]]+/([^\s)>\]#?]+))?"
)
ANY_URL = re.compile(r"https?://[^\s)>\]]+")
WHEEL_FILE = re.compile(r"([A-Za-z0-9_.]+)-([0-9][^-]*)-[^-]+-[^-]+-win_arm64\.whl")
# Per target: the wheel a package is missing, and how its file is named on another index.
TARGET_WHEEL = {"win_arm64": "win_arm64", "freethreaded": "cp314t"}
ELSEWHERE_WHEEL = {
    "win_arm64": WHEEL_FILE,
    "freethreaded": re.compile(r"([A-Za-z0-9_.]+)-([0-9][^-]*)-cp314t-cp314t-[A-Za-z0-9_.]+\.whl"),
}
TARGET_NOUN = {"win_arm64": "Windows on ARM", "freethreaded": "free-threading"}
CARGO_PATH = re.compile(r"(?:--manifest-path[ =]|manifest-path\s*=\s*)['\"]?([A-Za-z0-9._/-]{1,200}Cargo\.toml)")


PACKAGE_DIR = re.compile(r"package-dir\s*[:=]\s*['\"]?([A-Za-z0-9._/-]{1,200})")


def package_dirs(files: dict[str, str]) -> list[str]:
    """The literal cibuildwheel package-dir values the workflows give (not the repo root)."""
    out = []
    for path, text in files.items():
        if path.startswith(".github/"):
            for value in PACKAGE_DIR.findall(text):
                value = value.strip("/").removeprefix("./")
                if value and value != "." and SAFE_PATH.fullmatch(value) and ".." not in value.split("/"):
                    out.append(value)
    return out[:3]


def cargo_paths(files: dict[str, str]) -> list[str]:
    """The Cargo.toml files the workflows (maturin --manifest-path) and pyproject.toml ([tool.maturin] manifest-path)
    name, as literal paths inside the repo."""
    out = []
    for path, text in files.items():
        base = path.rpartition("/")[0] if path.endswith("pyproject.toml") else ""
        for value in CARGO_PATH.findall(text):
            value = value.strip("/").removeprefix("./")
            full = f"{base}/{value}" if base and not path.startswith(".github/") else value
            if SAFE_PATH.fullmatch(full) and ".." not in full.split("/") and full not in out:
                out.append(full)
    return out[:5]


def pytorch_projects() -> set[str]:
    """The projects download.pytorch.org serves, from the snapshot in site/check/driver.py (no import: parsed)."""
    path = Path(__file__).resolve().parent.parent / "site" / "check" / "driver.py"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return set()
    block = re.search(r"PYTORCH_PROJECTS = \((.*?)\n\)", text, re.S)
    return {canonical(n) for n in re.findall(r'"([A-Za-z0-9._-]+)"', block.group(1))} if block else set()


def pypi_facts(fetcher: Fetcher, name: str, info: dict) -> dict:
    """The PyPI data analyze() needs to say why a package is blocked: licence, author and, for a CUDA 12 package
    (NAME-cu12), whether its CUDA 13 counterpart (NAME-cu13, or NAME) ships win_arm64 in its latest release."""
    facts = {
        "license": str(info.get("license") or "")[:200],
        "license_expression": str(info.get("license_expression") or "")[:200],
        "classifiers": " ".join(c for c in info.get("classifiers") or [] if isinstance(c, str) and "License" in c)[
            :300
        ],
        "author": str(info.get("author") or "")[:100],
        "maintainer": str(info.get("maintainer") or "")[:100],
        "has_sdist": None,
        "repo_linked": False,
        "cuda13": None,
    }
    base = canonical(name)
    if base.endswith("-cu12"):
        for other in (base[:-5] + "-cu13", base[:-5]):
            status, body = fetcher.get(f"https://pypi.org/pypi/{other}/json")
            if status == 200:
                data = json.loads(body)
                files = [u.get("filename", "") for u in data.get("urls") or [] if isinstance(u, dict)]
                found = {
                    "name": other,
                    "version": str((data.get("info") or {}).get("version") or ""),
                    "win_arm64": any(f.endswith("win_arm64.whl") for f in files),
                }
                if facts["cuda13"] is None or (found["win_arm64"] and not facts["cuda13"]["win_arm64"]):
                    facts["cuda13"] = found
    return facts


def moved_to(meta: dict, readme: str) -> str | None:
    """The new home an archived repo names: a GitHub URL in its description, or one near "moved" in its README."""
    description = str(meta.get("description") or "")
    for text in (description, *readme.splitlines()[:40]):
        if not MOVED.search(text):
            continue
        match = ANY_URL.search(text)
        if match:
            return match.group(0).rstrip(".,;:")
    return None


def fetch_one(
    fetcher: Fetcher, row: dict, search: bool = True, pytorch: set[str] | None = None, target: str = "win_arm64"
) -> dict:
    """One package's bundle: what analyze() reads. For the free-threaded target it also reads the Cargo.toml files a
    maturin build names (PyO3's version), and searches for free-threading issues and pull requests instead."""
    bundle = {
        "name": row["name"],
        "rank": row["rank"],
        "version": row["version"],
        "fetched": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "repo": None,
        "repos_seen": [],
        "pypi": {},
        "pytorch": None,
        "moved": None,
        "readme": "",
        "files": {},
        "absent": [],
        "related": [],
        "error": None,
    }
    try:
        url = PYPI.replace("NAME", urllib.parse.quote(row["name"], safe="")).replace(
            "VERSION", urllib.parse.quote(row["version"], safe="")
        )
        status, body = fetcher.get(url)
        if status != 200:
            bundle["error"] = "not on PyPI"
            return bundle
        release = json.loads(body)
        info = release.get("info") or {}
        bundle["pypi"] = pypi_facts(fetcher, row["name"], info)
        files = [u for u in release.get("urls") or [] if isinstance(u, dict)]
        bundle["pypi"]["has_sdist"] = any(u.get("packagetype") == "sdist" for u in files) if files else None
        if canonical(row["name"]) in (pytorch if pytorch is not None else pytorch_projects()):
            index = f"{PYTORCH_INDEX}{canonical(row['name'])}/"
            status, body = fetcher.get(index, accept="text/html")
            if status == 200:
                found = sorted({m.group(0) for m in ELSEWHERE_WHEEL[target].finditer(urllib.parse.unquote(body))})
                bundle["pytorch"] = {"url": index, "files": found[:300]}
        repo, seen = pick_repo(info)
        bundle["repos_seen"] = seen
        bundle["pypi"]["repo_linked"] = bool(seen)
        subdir, override = ".", False
        if repo is None and not seen and canonical(row["name"]) in REPO_OVERRIDES:
            (repo, subdir), override = REPO_OVERRIDES[canonical(row["name"])], True
        if repo is None:
            return bundle

        def resolve(name: str) -> dict | None:
            status, body = fetcher.get(f"{API}/repos/{name}")
            if status == 404 and name == repo and not override:
                bundle["repo_404"] = name  # PyPI links it, and GitHub says it doesn't exist or isn't public
            if status != 200:
                return None  # gone or private
            meta = json.loads(body)
            full, branch = meta.get("full_name"), meta.get("default_branch")
            if not isinstance(full, str) or not FULL_NAME.fullmatch(full) or not isinstance(branch, str):
                return None
            return meta

        def readme(full: str, path: str) -> str:
            where = f"{API}/repos/{full}/readme" + ("" if path == "." else f"/{urllib.parse.quote(path)}")
            status, body = fetcher.get(where, accept="application/vnd.github.raw")
            return body[:4000] if status == 200 else ""

        meta = resolve(repo)
        if meta is None:
            return bundle
        text = readme(meta["full_name"], subdir)
        if meta.get("archived"):
            target = moved_to(meta, text)
            if target:
                bundle["moved"] = {"from": meta["full_name"], "to": target[:300]}
                match = GITHUB_TREE.match(target)
                new = resolve(f"{match.group(1)}/{match.group(2)}") if match else None
                if new is None or new.get("archived"):
                    return bundle  # moved off GitHub, or somewhere we can't read: analyze() says so
                meta, subdir = new, (match.group(3) or ".").strip("/")
                if not SAFE_PATH.fullmatch(subdir) or ".." in subdir.split("/"):
                    subdir = "."
                text = readme(meta["full_name"], subdir)
        full, branch = meta["full_name"], meta["default_branch"]
        status, sha = fetcher.get(f"{API}/repos/{full}/commits/{urllib.parse.quote(branch, safe='')}",
                                  accept="application/vnd.github.sha")  # fmt: skip
        sha = sha.strip()
        if status != 200 or not SHA.fullmatch(sha):
            raise OSError(f"no commit for {full}@{branch}")
        bundle["readme"] = text
        bundle["repo"] = {
            "full_name": full,
            "default_branch": branch,
            "sha": sha,
            "archived": bool(meta.get("archived")),
            "pushed_at": meta.get("pushed_at") if isinstance(meta.get("pushed_at"), str) else None,
            "subdir": subdir,
            "override": override,
        }
        status, body = fetcher.get(f"{API}/repos/{full}/contents/.github/workflows?ref={sha}")
        listing = json.loads(body) if status == 200 else []
        names = sorted(
            item["path"]
            for item in listing
            if isinstance(item, dict) and item.get("type") == "file" and isinstance(item.get("path"), str)
            and item["path"].endswith((".yml", ".yaml")) and SAFE_PATH.fullmatch(item["path"])
            and ".." not in item["path"].split("/")
            and int(item.get("size") or 0) <= MAX_FILE_BYTES
        )[:MAX_WORKFLOWS]  # fmt: skip

        def raw(path: str) -> None:
            status, text = fetcher.get(f"{RAW}/{full}/{sha}/{urllib.parse.quote(path)}", accept="*/*")
            if status == 200 and len(text.encode()) <= MAX_FILE_BYTES:
                bundle["files"][path] = text
            elif status == 404:
                bundle["absent"].append(path)

        for path in names:
            raw(path)
        configs = ["pyproject.toml", "cibuildwheel.toml"]
        if subdir != ".":
            configs += [f"{subdir}/pyproject.toml", f"{subdir}/cibuildwheel.toml"]
        for path in [*configs, *extra_paths(list(bundle["files"].values()))]:
            if path not in bundle["files"] and path not in bundle["absent"]:
                raw(path)
        if target == "freethreaded":
            # PyO3's version, and whether the build declares the limited API (setup.py, setup.cfg).
            cargo = []
            for folder in dict.fromkeys([".", subdir, *package_dirs(bundle["files"])]):
                prefix = "" if folder == "." else f"{folder}/"
                cargo += [f"{prefix}Cargo.toml", f"{prefix}setup.py", f"{prefix}setup.cfg", f"{prefix}pyproject.toml"]
            for path in [*cargo, *cargo_paths(bundle["files"])]:
                if path not in bundle["files"] and path not in bundle["absent"]:
                    raw(path)
        if search:
            bundle["related"] = related(fetcher, full, target)
        pushed = str(meta.get("pushed_at") or "")[:10]
        today = dt.date.today()
        if pushed and (today - dt.date.fromisoformat(pushed)).days > STALE_DAYS:
            year_ago = (today - dt.timedelta(days=365)).isoformat()
            bundle["maintainer_activity"] = maintainer_activity(fetcher, full, year_ago)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        bundle["error"] = f"fetch failed: {error}"[:300]
    return bundle


RELATED_TITLE = re.compile(r"(?i)\bwin(dows?)?\b|win[_-]?arm|winarm")  # "Window ARM64" too (dbt-extractor#142)
ARM_TITLE = re.compile(r"(?i)arm64|aarch64|\barm\b|windows-11-arm")
# Free-threading in a title or body: the words, nogil, 3.13t/3.14t, cp313t/cp314t, or Py_GIL_DISABLED.
FT_TEXT = re.compile(
    r"(?i)free[- ]?thread(ed|ing)?|\bnogil\b|(?<![\w.])3\.1[3-9]t\b|\bcp31[3-9]t\b|\bPy_GIL_DISABLED\b|gil_used|"
    r"\bthreaded (wheels?|builds?|python)\b"
)
# GitHub's search allows five AND/OR/NOT operators a query, so the free-threading terms take two searches.
FT_QUERIES = (
    'is:pr in:title,body free-threaded OR free-threading OR freethreading OR "free threading" OR nogil',
    "is:pr in:title,body 3.13t OR 3.14t OR cp313t OR cp314t OR Py_GIL_DISABLED",
)
MAX_OPEN_FT = 8  # open free-threading pull requests whose files are read (a busy repo has several)


def related(fetcher: Fetcher, full: str, target: str = "win_arm64") -> list[dict]:
    """Up to MAX_RELATED issues and pull requests whose title is about Windows on ARM, open ones first. For the
    free-threaded target: pull requests whose title or body mentions free-threading, every open one up to
    MAX_OPEN_FT, then closed and merged ones up to MAX_RELATED in all."""
    if target == "freethreaded":
        queries = [f"repo:{full} {q}" for q in FT_QUERIES]
    else:
        queries = [f'repo:{full} in:title arm64 OR aarch64 OR win_arm64 OR "windows on arm" OR "windows arm"']
    items, seen = [], set()
    for query in queries:
        status, body = fetcher.get(f"{API}/search/issues?" + urllib.parse.urlencode({"q": query, "per_page": 30}))
        if status != 200:
            if target == "freethreaded":
                raise OSError(f"the issue search for {full} failed (HTTP {status})")
            return []
        for item in json.loads(body).get("items") or []:
            if isinstance(item, dict) and item.get("html_url") not in seen:
                seen.add(item.get("html_url"))
                items.append(item)
    out = []
    for item in items:
        title, url, state = item.get("title"), item.get("html_url"), item.get("state")
        if not (isinstance(title, str) and isinstance(url, str) and state in ("open", "closed")):
            continue
        if target == "freethreaded":
            if not (FT_TEXT.search(title) or FT_TEXT.search(str(item.get("body") or "")[:20_000])):
                continue
        elif not (RELATED_TITLE.search(title) and ARM_TITLE.search(title)):
            continue
        if not re.fullmatch(rf"https://github\.com/{re.escape(full)}/(issues|pull)/\d+", url, re.IGNORECASE):
            continue
        merged = bool((item.get("pull_request") or {}).get("merged_at"))
        user = item.get("user") if isinstance(item.get("user"), dict) else {}
        bot = user.get("type") == "Bot" or str(user.get("login") or "").endswith("[bot]")
        if target == "freethreaded":
            # Bots that post as users (pyup-bot, pre-commit-ci): their release-note bodies mention free-threading.
            bot = bot or bool(re.search(r"(?i)(-bot|^pre-commit-ci)$", str(user.get("login") or "")))
            if (merged or state == "closed") and (bot or not FT_TEXT.search(title)):
                continue  # a closed or merged one is listed only when it's about free-threading by its title
        out.append({
            "title": title[:200],
            "url": url,
            "state": "merged" if merged else state,
            "kind": "pull request" if item.get("pull_request") else "issue",
            "number": int(item.get("number") or 0),
            "bot": bot,
            "draft": bool(item.get("draft")),
        })  # fmt: skip
    out.sort(key=lambda r: (r["state"] != "open", -r["number"]))
    if target == "freethreaded":
        opened = [r for r in out if r["state"] == "open"][:MAX_OPEN_FT]
        out = opened + [r for r in out if r["state"] != "open"][: max(0, MAX_RELATED - len(opened))]
    else:
        out = out[:MAX_RELATED]
    for r in out:  # which files an open pull request changes: does it touch the wheel build?
        if r["kind"] == "pull request" and r["state"] == "open" and not r["bot"]:
            status, body = fetcher.get(f"{API}/repos/{full}/pulls/{r['number']}/files?per_page=100")
            files = json.loads(body) if status == 200 else []
            r["files"] = [
                f["filename"][:200] for f in files if isinstance(f, dict) and isinstance(f.get("filename"), str)
            ]
    return out


def maintainer_activity(fetcher: Fetcher, full: str, since: str) -> str | None:
    """The date of the newest issue or pull request comment by the repo's owner, a member or a collaborator since
    `since` (YYYY-MM-DD), or None."""
    query = urllib.parse.urlencode(
        {"since": f"{since}T00:00:00Z", "per_page": 100, "sort": "created", "direction": "desc"}
    )
    status, body = fetcher.get(f"{API}/repos/{full}/issues/comments?{query}")
    if status != 200:
        return None
    dates = [
        str(c.get("created_at"))[:10]
        for c in json.loads(body)
        if isinstance(c, dict) and c.get("author_association") in ("OWNER", "MEMBER", "COLLABORATOR")
    ]
    return max(dates) if dates else None


def fetch(timeline_path: Path, cache: Path, top: int = TOP, target: str = "win_arm64") -> int:
    rows = candidates(json.loads(timeline_path.read_text(encoding="utf-8")), top, target)
    token = os.environ.get("GITHUB_TOKEN") or None
    fetcher = Fetcher(cache, token)
    pytorch = pytorch_projects()
    bundles = cache / "bundles"
    bundles.mkdir(parents=True, exist_ok=True)
    # Files in parallel would be quicker, but searches must be spaced out anyway; 4 workers keeps under the limits.
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda row: fetch_one(fetcher, row, pytorch=pytorch, target=target), rows))
    failed = [b for b in results if b["error"] and b["error"].startswith("fetch failed")]
    for bundle in results:
        write_atomic(bundles / f"{bundle['name']}.json", json.dumps(bundle))
    print(f"build_upstream_fixes: {len(results) - len(failed)} of {len(results)} packages in {bundles}")
    for bundle in failed[:20]:
        print(f"  {bundle['name']}: {bundle['error']}")
    if rows and len(failed) > MAX_FAILED * len(rows):
        print(f"build_upstream_fixes: more than {MAX_FAILED:.0%} couldn't be fetched", file=sys.stderr)
        return 1
    return 0


# -- analyze (needs PyYAML) --------------------------------------------------------------------------------------

X64 = re.compile(r"(?i)(?<![a-z0-9])(x64|amd64|x86_64|x86-64|win64)(?![a-z0-9])")
EXPR = re.compile(r"\$\{\{")
MATRIX_REF = re.compile(r"\$\{\{\s*matrix\.([A-Za-z_][\w-]*)(?:\.([A-Za-z_][\w-]*))?\s*\}\}")
CIBW_USES = re.compile(r"(?i)pypa/cibuildwheel@(\S+)")
MATURIN_USES = re.compile(r"(?i)pyo3/maturin-action@(\S+)")
CIBW_RUN = re.compile(r"(?<![\w-])cibuildwheel(?![\w-])(?!\s*[=<>~!]=)")
CIBW_PIN = re.compile(r"cibuildwheel\s*(?:==|~=|>=)\s*v?(\d+(?:\.\d+)*)")
PUBLISH = re.compile(r"pypa/gh-action-pypi-publish|twine\s+upload|maturin\s+(publish|upload)|uv\s+publish")
NOT_WINDOWS_IF = re.compile(
    r"runner\.os\s*==\s*['\"](linux|macos)['\"]|matrix\.[\w.-]+\s*==\s*['\"][^'\"]*(ubuntu|macos|linux|darwin|apple|musl)"
    r"[^'\"]*['\"]|startsWith\(\s*matrix\.[\w.-]+\s*,\s*['\"](ubuntu|macos)|"
    r"contains\(\s*matrix\.[\w.-]+\s*,\s*['\"](ubuntu|macos|linux|darwin|apple|musl)|"
    r"endsWith\(\s*matrix\.[\w.-]+\s*,\s*['\"][^'\"]*(linux|darwin|musl|gnu)",
    re.IGNORECASE,
)
# Lines that say Windows on ARM is already built (outside comments).
ARM_EVIDENCE = re.compile(r"windows-11-arm|aarch64-pc-windows-msvc|\bARM64\b|win_arm64|win-arm64")
# ARM64 alone is also Linux's name for it: it counts only on a line that is about Windows.
WINDOWS_LINE = re.compile(r"(?i)win|CIBW_ARCHS_WINDOWS")
CIBW_PLATFORM_KEYS = re.compile(r"CIBW_(MANYLINUX|MUSLLINUX|CONTAINER)|_(LINUX|MACOS|IOS|ANDROID|PYODIDE)$")
SELECTOR_KEYS = {"CIBW_ARCHS", "CIBW_ARCHS_WINDOWS", "CIBW_BUILD", "CIBW_SKIP", "CIBW_TEST_SKIP", "CIBW_PLATFORM"}
ARM_IDS = [f"cp3{m}-win_arm64" for m in (11, 12, 13, 14)]
AMD_IDS = [f"cp3{m}-win_amd64" for m in (11, 12, 13, 14)]
BAD_BREAKS = re.compile(r"\r(?!\n)|[\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")  # a CRLF is fine


class Manual(Exception):
    """The change isn't a clean insertion: say what to do in words."""


def load_yaml(text: str):
    """(data, root node) of one workflow, or raises ValueError. Refuses many aliases (expansion bombs)."""
    import yaml

    if len(text.encode()) > MAX_FILE_BYTES:
        raise ValueError("file too large")
    events = 0
    aliases = 0
    try:
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            events += 1
            aliases += isinstance(event, yaml.AliasEvent)
            if events > 200_000 or aliases > 50:
                raise ValueError("too many YAML events or aliases")
        data = yaml.safe_load(text)
        node = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as error:
        raise ValueError(f"not valid YAML: {str(error)[:120]}") from error
    except RecursionError as error:
        raise ValueError("nested too deeply") from error
    return data, node


def child(node, key: str):
    """The value node of `key` in a mapping node, or None."""
    import yaml

    if not isinstance(node, yaml.MappingNode):
        return None
    for k, v in node.value:
        if isinstance(k, yaml.ScalarNode) and k.value == key:
            return v
    return None


def last_line(node) -> int:
    """The 0-based line a node's own text ends on (a collection's end mark is where the next token starts)."""
    import yaml

    while isinstance(node, (yaml.MappingNode, yaml.SequenceNode)) and node.value:
        node = node.value[-1][1] if isinstance(node, yaml.MappingNode) else node.value[-1]
    mark = node.end_mark
    return mark.line if mark.column > 0 else mark.line - 1


def strings(value) -> list[str]:
    """Every string in a loaded YAML/TOML value (keys of mappings too), depth-first."""
    out: list[str] = []
    stack = [value]
    while stack and len(out) < 10_000:
        item = stack.pop()
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            for k, v in item.items():
                if isinstance(k, str):
                    out.append(k)
                stack.append(v)
        elif isinstance(item, list):
            stack.extend(item)
    return out


def code_part(line: str) -> str:
    """A YAML or TOML line without its comment (a `#` at the start or after a space, outside quotes)."""
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def blob_url(repo: dict, path: str, line: int | None = None) -> str:
    url = f"https://github.com/{repo['full_name']}/blob/{repo['sha']}/{urllib.parse.quote(path)}"
    return url + (f"#L{line}" if line else "")


def version_tuple(text: str) -> tuple[int, ...] | None:
    match = re.fullmatch(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", text.strip())
    if not match:
        return None
    # A floating tag (v3, v2.23) means its newest release: pad with a large number.
    return tuple(int(g) if g is not None else 999 for g in match.groups())


def cibw_version(raw_line: str, run: str | None = None) -> str | None:
    """The cibuildwheel version a `uses:` line (its ref, or the `# vX.Y.Z` comment after a commit) or a run step's
    pin names, or None."""
    if run is not None:
        match = CIBW_PIN.search(run)
        return match.group(1) if match else None
    match = re.search(r"pypa/cibuildwheel@([\w.-]+)(?:\s+#\s*(v?\d+(?:\.\d+){0,2}))?", raw_line, re.IGNORECASE)
    if not match:
        return None
    ref, comment = match.groups()
    if version_tuple(ref):
        return ref
    return comment


def expand_braces(pattern: str) -> list[str]:
    match = re.search(r"\{([^{}]*)\}", pattern)
    if not match:
        return [pattern]
    out = []
    for part in match.group(1).split(","):
        out.extend(expand_braces(pattern[: match.start()] + part + pattern[match.end() :]))
    return out[:200]


def selects(patterns: list[str], identifier: str) -> bool:
    return any(fnmatch.fnmatchcase(identifier, p) for raw in patterns for p in expand_braces(raw))


def words(value, separators: str = r"\s+") -> list[str]:
    """A cibuildwheel list option (a string of space-separated items, or a TOML list) as its items. Build selectors
    keep their commas (`cp3{11,12}-*`); archs also split on them."""
    if isinstance(value, str):
        return [w for w in re.split(separators, value) if w]
    if isinstance(value, list):
        return [w for item in value if isinstance(item, str) for w in re.split(separators, item) if w]
    return []


class Workflow:
    def __init__(self, path: str, text: str):
        self.path = path
        self.text = text
        self.lines = text.split("\n")
        self.data, self.node = load_yaml(text)
        if not isinstance(self.data, dict):
            raise ValueError("not a mapping")
        jobs = self.data.get("jobs")
        self.jobs = jobs if isinstance(jobs, dict) else {}
        self.publishes = bool(PUBLISH.search(text))

    def config_lines(self, job: "Job") -> list[tuple[int, int]]:
        """0-based line ranges of a job's build configuration: runs-on, strategy, its job-level `with` and env, the
        workflow's env, and the builder step's `with` and env. Scripts and step names aren't configuration."""
        import yaml

        node = child(child(self.node, "jobs"), job.id)
        parts = [child(node, k) for k in ("runs-on", "strategy", "with", "env")] + [child(self.node, "env")]
        steps = child(node, "steps")
        if job.cibw_step is not None and isinstance(steps, yaml.SequenceNode):
            raw = self.jobs[job.id].get("steps") if isinstance(self.jobs[job.id], dict) else None
            if isinstance(raw, list) and len(raw) == len(steps.value):
                at = next((i for i, step in enumerate(raw) if step is job.cibw_step), None)
                if at is not None:
                    parts += [child(steps.value[at], "with"), child(steps.value[at], "env")]
        return [(n.start_mark.line, last_line(n)) for n in parts if n is not None]

    def job_lines(self, job_id: str) -> tuple[int, int]:
        """0-based [first, last] line of a job's mapping."""
        node = child(child(self.node, "jobs"), job_id)
        if node is None:
            return 0, -1
        return node.start_mark.line, last_line(node)


class Job:
    def __init__(self, workflow: Workflow, job_id: str):
        self.workflow = workflow
        self.id = job_id
        self.data = workflow.jobs[job_id] if isinstance(workflow.jobs[job_id], dict) else {}
        steps = self.data.get("steps")
        self.steps = [s for s in steps if isinstance(s, dict)] if isinstance(steps, list) else []
        self.builder = None
        self.cibw_step = None
        for step in self.steps:
            uses = step.get("uses") if isinstance(step.get("uses"), str) else ""
            run = step.get("run") if isinstance(step.get("run"), str) else ""
            if CIBW_USES.match(uses) or (run and CIBW_RUN.search(run)):
                self.builder, self.cibw_step = "cibuildwheel", step
                break
            if MATURIN_USES.match(uses):
                self.builder, self.cibw_step = "maturin", step
                break
        strategy = self.data.get("strategy")
        self.matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
        self.runs_on = self.data.get("runs-on")

    @property
    def where(self) -> str:
        return f"job `{self.id}` in {self.workflow.path}"

    def runners(self) -> list[str]:
        """The runner labels this job can run on, as far as the YAML says literally."""
        runs_on = self.runs_on
        if isinstance(runs_on, str):
            if not EXPR.search(runs_on):
                return [runs_on]
            # An expression: every matrix value it names, and every quoted label in it (`matrix.os || 'windows-2022'`).
            found = []
            for key, sub in re.findall(r"matrix\.([A-Za-z_][\w-]*)(?:\.([A-Za-z_][\w-]*))?", runs_on):
                found += [str(v) for v in self._matrix_values(key, sub or None)]
            found += re.findall(r"'([A-Za-z0-9][\w.-]*)'", runs_on)
            return found
        if isinstance(runs_on, list):
            return [str(v) for v in runs_on if isinstance(v, str)]
        return []

    def _matrix_values(self, key: str, sub: str | None) -> list:
        matrix = self.matrix if isinstance(self.matrix, dict) else {}
        values = []
        top = matrix.get(key)
        if isinstance(top, list):
            for item in top:
                if sub is None and isinstance(item, (str, int, float)):
                    values.append(item)
                elif sub is not None and isinstance(item, dict) and sub in item:
                    values.append(item[sub])
        for item in matrix.get("include") or []:
            if isinstance(item, dict):
                if sub is None and key in item:
                    values.append(item[key])
                elif sub is not None and isinstance(item.get(key), dict) and sub in item[key]:
                    values.append(item[key][sub])
        return values

    def builds_windows(self) -> bool:
        return any(is_windows(r) for r in self.runners())


WHEEL_STEP = re.compile(r"(?i)wheel|bdist|python3? -m build|\buv build\b|maturin build|pyproject-build")
RELEASE_FILE = re.compile(r"(?i)wheel|release|publish|build|dist|package|deploy|pypi|\bcd\.ya?ml$")
# Job and workflow names of builds that aren't the main release (when several jobs build Windows wheels).
SECONDARY = re.compile(
    r"(?i)pypy|pre-?release|rocm|cuda|win32|\b32\b|test|svn|\bdev\b|-rc\b|_rc\b|nightly|free-?thread|debug"
)


def wheel_like(job: Job) -> bool:
    """A job that seems to build wheels without cibuildwheel or maturin-action (a custom build)."""
    if job.builder:
        return True
    if isinstance(job.data.get("uses"), str):  # a reusable workflow: its name and inputs
        text = " ".join(strings({"uses": job.data["uses"], "with": job.data.get("with")}))
        return bool(re.search(r"(?i)wheel|publish|release|cibuildwheel|targets", text))
    text = " ".join(strings([{k: v for k, v in s.items() if k != "if"} for s in job.steps]))
    workflow = job.workflow
    return bool(WHEEL_STEP.search(text)) and (workflow.publishes or bool(RELEASE_FILE.search(workflow.path))
                                               or "upload-artifact" in text)  # fmt: skip


def is_windows(label: object) -> bool:
    """A Windows runner label: GitHub's windows-* or a provider's (blacksmith-8vcpu-windows-2025)."""
    return "windows" in str(label).lower()


def hosted_only(job: Job, windows: list[str]) -> str:
    """Why there's no diff when the Windows build doesn't run on one of GitHub's hosted x64 images."""
    others = sorted({w for w in windows if w not in WINDOWS_X64})
    if others:
        return (f"the Windows build in {job.where} runs on `{others[0]}`, not one of GitHub's hosted Windows runners, so "
                "this check can't say which ARM64 runner to add")  # fmt: skip
    return f"the matrix in {job.where} has no windows-latest, windows-2022 or windows-2025 entry"


MATRIX_FROM = re.compile(r"(?i)fromJson\(\s*needs\.([A-Za-z_][\w-]*)\.outputs")
SCRIPT_PATH = re.compile(r"(?<![\w/.-])((?:\.?[\w-]+/)*[\w.-]+\.(?:py|json|ya?ml|toml|sh|js|ts))(?![\w])")


def unread_runners(builders: list[Job]) -> str | None:
    """Where a builder job's runners come from when the YAML doesn't name them: the file the job that computes its
    matrix runs (fromJson(needs.JOB.outputs...)), which this check doesn't read; or None if they aren't computed."""
    for job in builders:
        text = " ".join(strings([job.runs_on, job.matrix]))
        match = MATRIX_FROM.search(text)
        if match:
            plan = job.workflow.jobs.get(match.group(1))
            runs = " ".join(str(s.get("run") or "") for s in (plan or {}).get("steps") or [] if isinstance(s, dict))
            files = sorted({f for f in SCRIPT_PATH.findall(runs)})
            where = f"`{files[0]}`" if files else f"job `{match.group(1)}`"
            return (f"the runners of {job.where} come from {where} (through fromJson(needs.{match.group(1)}.outputs)), "
                    "which this check doesn't read, so it gives no instruction")  # fmt: skip
        if re.search(r"(?i)fromJson\(", text):
            return f"the runners of {job.where} are computed at run time (fromJson), which this check doesn't read"
    return None


def find_jobs(workflows: list[Workflow]) -> list[Job]:
    jobs = []
    for workflow in workflows:
        for job_id in workflow.jobs:
            if isinstance(job_id, str):
                jobs.append(Job(workflow, job_id))
    return jobs


def arm_evidence(files: dict[str, str], repo: dict, ranges: dict[str, list[tuple[int, int]]]) -> list[dict]:
    """Lines (outside comments) in the Windows build jobs, or in a cibuildwheel config file, that already build Windows
    on ARM. `ranges` gives, per workflow path, the line ranges of those jobs; config files count whole."""
    out = []
    for path, text in files.items():
        is_config = path.endswith(".toml")
        if not is_config and path not in ranges:
            continue
        for i, line in enumerate(text.split("\n")):
            code = code_part(line)
            match = ARM_EVIDENCE.search(code)
            if not match:
                continue
            if is_config:
                # Only cibuildwheel's archs settings say it's built; a mention elsewhere (test-skip) isn't evidence.
                if not re.match(r"\s*archs\s*=", code) or "ARM64" not in code.upper():
                    continue
            elif not any(a <= i <= b for a, b in ranges[path]):
                continue
            if match.group(0) in ("win_arm64", "win-arm64") and re.search(r"(?i)skip", code):
                continue  # skipping win_arm64 (test-skip = "*-win_arm64") isn't building it
            if not is_config and not ARM_EVIDENCE.search(code.replace("ARM64", "")) and not WINDOWS_LINE.search(code):
                continue  # ARM64 on a line that doesn't say Windows (Linux ARM64)
            out.append({"text": line.strip()[:200], "url": blob_url(repo, path, i + 1), "path": path, "line": i + 1})
    return out[:10]


def commented_arm(files: dict[str, str], repo: dict, ranges: dict[str, list[tuple[int, int]]]) -> list[dict]:
    """Comment lines in the build jobs that mention Windows on ARM: a sign it was tried and put off."""
    out = []
    for path, text in files.items():
        for i, line in enumerate(text.split("\n")):
            comment = line[len(code_part(line)) :]
            if comment and re.search(r"(?i)windows-11-arm|win[_-]arm64|windows[ -]on[ -]arm|windows[ -]arm", comment):
                if any(a <= i <= b for a, b in ranges.get(path, [])):
                    out.append({"text": line.strip()[:200], "url": blob_url(repo, path, i + 1), "path": path,
                                "line": i + 1})  # fmt: skip
    return out[:5]


def cibw_options(files: dict[str, str], job: Job) -> tuple[dict, dict, list[str], dict]:
    """(environment CIBW_* settings for the build step, [tool.cibuildwheel] from its config, notes, the package's
    pyproject.toml)."""
    notes = []
    project: dict = {}
    env: dict[str, object] = {}
    for scope in (job.workflow.data.get("env"), job.data.get("env"), (job.cibw_step or {}).get("env")):
        if isinstance(scope, dict):
            env.update({str(k): v for k, v in scope.items() if str(k).startswith("CIBW_")})
    inputs = (job.cibw_step or {}).get("with") if isinstance((job.cibw_step or {}).get("with"), dict) else {}
    package_dir = str(inputs.get("package-dir") or ".").strip("/").removeprefix("./") or "."
    config_file = inputs.get("config-file") or env.get("CIBW_CONFIG_FILE")
    tool: dict = {}
    sources = []
    if isinstance(config_file, str) and config_file.strip():
        sources.append(config_file.replace("{package}", package_dir).strip("/").removeprefix("./"))
    sources.append("pyproject.toml" if package_dir == "." else f"{package_dir}/pyproject.toml")
    for source in sources:
        if EXPR.search(source):
            raise Manual(f"the cibuildwheel config path `{source}` is an expression, so its settings couldn't be read")
        text = files.get(source)
        if text is None:
            if source != "pyproject.toml":
                notes.append(f"{source} wasn't found, so its cibuildwheel settings weren't read")
            continue
        try:
            data = tomllib.loads(text)
        except (tomllib.TOMLDecodeError, ValueError) as error:
            raise Manual(
                f"{source} isn't valid TOML ({str(error)[:80]}), so its cibuildwheel settings couldn't be read"
            )
        if source == sources[-1]:
            project = data
        found = (data.get("tool") or {}).get("cibuildwheel")
        if isinstance(found, dict):
            # The config file overrides pyproject.toml for the options both set.
            tool = {**found, **tool}
    return env, tool, notes, project


REQ_NAME = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
GROUP_FLAG = re.compile(r"--(?:only-)?group[ =]([A-Za-z0-9._-]+)")
SCAN_TARGET = "3.14 win-arm64"


def requirement_names(value) -> list[str]:
    out = []
    for item in words(value) if isinstance(value, str) else (value or []):
        if isinstance(item, str):
            match = REQ_NAME.match(item)
            if match and not item.startswith("-"):
                out.append(canonical(match.group(1)))
    return out


def deps_without_wheels(names: list[str], scan: dict[str, dict]) -> list[str]:
    """Of these requirements, the ones that don't install from wheels on win_arm64, going by the scan: a compiled
    package with no win_arm64 wheel, or one whose dependency tree (the scan's whole-tree check, top 500) has one."""
    out = set()
    for name in names:
        info = scan.get(name)
        if info is None:
            continue
        blockers = [b for b in info.get("blockers") or [] if b != name and (scan.get(b) or {}).get("compiled")]
        if info["compiled"] and info["result"] in ("source", "missing"):
            out.add(name)
        elif blockers:
            out.add(f"{name} (through {', '.join(sorted(blockers)[:3])})")
    return sorted(out)


def test_deps_without_wheels(env: dict, tool: dict, project: dict, scan: dict[str, dict]) -> list[str]:
    """Test dependencies (test-requires, test-extras, test-groups, dependency groups the test commands sync) that
    have no win_arm64 wheel, when cibuildwheel runs tests on win_arm64."""
    windows = tool.get("windows") if isinstance(tool.get("windows"), dict) else {}

    def option(name: str):
        key = "CIBW_" + name.upper().replace("-", "_")
        for value in (env.get(key + "_WINDOWS"), env.get(key), windows.get(name), tool.get(name)):
            if value is not None:
                return value
        return None

    command = option("test-command")
    if not command or selects(words(option("test-skip")), "cp313-win_arm64"):
        return []
    names = requirement_names(option("test-requires"))
    extras = (project.get("project") or {}).get("optional-dependencies") or {}
    for extra in words(option("test-extras")):
        names += requirement_names(extras.get(extra))
    groups = project.get("dependency-groups") or {}
    wanted = words(option("test-groups"))
    for text in strings([option("before-test"), command]):
        wanted += GROUP_FLAG.findall(text)
    for group in wanted:
        names += requirement_names([g for g in groups.get(group) or [] if isinstance(g, str)])
    return deps_without_wheels(names, scan)


def arm_override(tool: dict) -> str | None:
    """An override that gives another platform's ARM builds their own settings: win_arm64 likely needs them too."""
    for override in tool.get("overrides") or []:
        if not isinstance(override, dict):
            continue
        patterns = words(override.get("select"))
        other = [i for i in ("cp313-macosx_arm64", "cp313-manylinux_aarch64", "cp313-musllinux_aarch64")
                 if selects(patterns, i)]  # fmt: skip
        if other and not selects(patterns, "cp313-win_arm64") and not selects(patterns, "cp313-win_amd64"):
            keys = ", ".join(k for k in override if k not in ("select", "inherit"))
            return (f"an override for `{' '.join(patterns)[:60]}` gives ARM builds their own {keys}: win_arm64 "
                    "probably needs the same")  # fmt: skip
    return None


def archs_change(env: dict, tool: dict) -> str | None:
    """None if Windows archs don't stop an ARM64 build on the ARM runner, else how they must change. Raises Manual
    when they can't be read."""
    windows = tool.get("windows") if isinstance(tool.get("windows"), dict) else {}
    for key, value, where in (
        ("CIBW_ARCHS_WINDOWS", env.get("CIBW_ARCHS_WINDOWS"), "CIBW_ARCHS_WINDOWS"),
        ("CIBW_ARCHS", env.get("CIBW_ARCHS"), "CIBW_ARCHS"),
        ("windows.archs", windows.get("archs"), "[tool.cibuildwheel.windows] archs"),
        ("archs", tool.get("archs"), "[tool.cibuildwheel] archs"),
    ):
        if value is None:
            continue
        if isinstance(value, str) and EXPR.search(value):
            raise Manual(f"{where} is set from an expression (`{value[:80]}`), so it can't be read here")
        items = [w.lower() for w in words(value, r"[\s,]+")]
        if not items or set(items) <= {"auto", "auto64", "native"}:
            return None
        text = " ".join(words(value))
        if set(items) == {"amd64"}:
            return f"{where} is `{text}`: change it to `auto64`, which is AMD64 on the x64 runner and ARM64 on windows-11-arm"
        if set(items) == {"amd64", "x86"}:
            return f"{where} is `{text}`: change it to `auto`, which is AMD64 and x86 on the x64 runner and ARM64 on windows-11-arm"
        return f"{where} is `{text}`, which doesn't build ARM64 on windows-11-arm: it needs `auto` or `ARM64` there"
    return None


def selector_change(env: dict, tool: dict) -> str | None:
    windows = tool.get("windows") if isinstance(tool.get("windows"), dict) else {}
    build = words(env.get("CIBW_BUILD")) or words(windows.get("build")) or words(tool.get("build"))
    skip = words(env.get("CIBW_SKIP")) or words(windows.get("skip")) or words(tool.get("skip"))
    for value in (env.get("CIBW_BUILD"), env.get("CIBW_SKIP")):
        if isinstance(value, str) and EXPR.search(value):
            raise Manual(f"the build selection is set from an expression (`{value[:80]}`)")

    def chosen(identifier: str) -> bool:
        return (not build or selects(build, identifier)) and not selects(skip, identifier)

    if any(chosen(i) for i in AMD_IDS) and not any(chosen(i) for i in ARM_IDS):
        return (f"the build selection (build `{' '.join(build) or '*'}`, skip `{' '.join(skip) or '-'}`) leaves out "
                "every win_arm64 build: it must allow `*-win_arm64`")  # fmt: skip
    return None


def x64_settings(env: dict, tool: dict) -> list[str]:
    """cibuildwheel settings that apply on Windows and name x64 explicitly."""
    found = []
    for key, value in env.items():
        if key in SELECTOR_KEYS or CIBW_PLATFORM_KEYS.search(key):
            continue
        for text in strings(value):
            if X64.search(text):
                found.append(f"{key} = `{snippet(text)}`")
                break
    windows = tool.get("windows") if isinstance(tool.get("windows"), dict) else {}
    generic = {k: v for k, v in tool.items() if not isinstance(v, dict) or k == "environment"}
    for where, table in (("[tool.cibuildwheel]", generic), ("[tool.cibuildwheel.windows]", windows)):
        for key, value in table.items():
            if key in ("archs", "build", "skip", "test-skip", "overrides"):
                continue
            for text in strings(value):
                if X64.search(text):
                    found.append(f"{where} {key} = `{snippet(text)}`")
                    break
    for override in tool.get("overrides") or []:
        if not isinstance(override, dict):
            continue
        patterns = words(override.get("select"))
        amd = any(selects(patterns, i) for i in AMD_IDS)
        arm = any(selects(patterns, i) for i in ARM_IDS)
        if amd and not arm:
            found.append(f"an override for `{' '.join(patterns)[:80]}` applies to win_amd64 only")
        elif arm and any(X64.search(t) for t in strings({k: v for k, v in override.items() if k != "select"})):
            found.append(f"the override for `{' '.join(patterns)[:80]}` names x64")
    return found


def snippet(text: str) -> str:
    """The line of `text` that names x64 (or its first line), on one line, short enough to quote."""
    lines = [line for line in text.splitlines() if X64.search(line)] or text.splitlines() or [""]
    return one_line(lines[0], 80)


def step_label(step: dict, index: int) -> str:
    name = step.get("name") if isinstance(step.get("name"), str) else step.get("uses")
    return f"`{str(name)[:80]}`" if name else f"step {index + 1}"


def step_checks(job: Job, windows_values: list[str], runner_ref: str) -> tuple[list[str], list[str]]:
    """(problems that stop a diff, notes to check) in the job's steps, other than the build step's CIBW settings."""
    problems, notes = [], []
    for where, scope in (("the workflow's env", job.workflow.data.get("env")), ("the job's env", job.data.get("env"))):
        if isinstance(scope, dict):
            for key, value in scope.items():
                if str(key).startswith("CIBW_") and job.builder == "cibuildwheel":
                    continue  # read as cibuildwheel settings
                hit = next((t for t in strings(value) if X64.search(t)), None)
                if hit is not None:
                    problems.append(f"{where} sets {str(key)[:40]} = `{snippet(hit)}`, which names x64")
    for i, step in enumerate(job.steps):
        cond = step.get("if") if isinstance(step.get("if"), str) else ""
        if cond and NOT_WINDOWS_IF.search(cond) and "||" not in cond and "!" not in cond:
            continue  # doesn't run on Windows
        for value in windows_values:
            if re.search(rf"{re.escape(runner_ref)}\s*==\s*['\"]{re.escape(value)}['\"]", cond):
                problems.append(f"{step_label(step, i)} runs only when {runner_ref} is {value}, so windows-11-arm "
                                "would skip it: decide whether the ARM build needs it")  # fmt: skip
        if step is job.cibw_step and job.builder == "cibuildwheel":
            run = step.get("run") if isinstance(step.get("run"), str) else ""
            if re.search(r"--archs|--only|--platform", run):
                problems.append(f"{step_label(step, i)} passes --archs, --only or --platform to cibuildwheel")
            if run and X64.search(run):
                problems.append(f"{step_label(step, i)} names x64 in its command")
            inputs = step.get("with") if isinstance(step.get("with"), dict) else {}
            if inputs.get("only"):
                problems.append(
                    f"{step_label(step, i)} builds a single identifier (`only: {str(inputs['only'])[:60]}`)"
                )
            continue
        if step is job.cibw_step:  # maturin-action: its inputs are checked with the matrix entry
            inputs = step.get("with") if isinstance(step.get("with"), dict) else {}
            # Inputs for Linux or macOS only (before-script-linux, docker-options...) don't run on Windows.
            texts = [
                t
                for k, v in inputs.items()
                if k != "target" and not re.search(r"(?i)-(linux|macos)$|^docker|^container|^manylinux", str(k))
                for t in strings(v)
            ]
        else:
            texts = strings({k: v for k, v in step.items() if k not in ("if", "name")})
        hit = next((t for t in texts if X64.search(t)), None)
        if hit is not None:
            problems.append(f"{step_label(step, i)} names x64 (`{snippet(hit)}`), so it may need an ARM64 variant")
        elif re.search(r"(?i)windows", cond):
            notes.append(f"{step_label(step, i)} runs on Windows only (`if: {cond[:80]}`): check it works on ARM64")
        uses = step.get("uses") if isinstance(step.get("uses"), str) else ""
        if uses.lower().startswith("actions/setup-python@") and isinstance(step.get("with"), dict):
            old = [v for v in words(str(step["with"].get("python-version") or ""))
                   if re.fullmatch(r"3\.(\d|10)(\.\d+)?", v)]  # fmt: skip
            if old:
                notes.append(f"setup-python asks for Python {', '.join(old)}: check windows-11-arm has an ARM64 "
                             "build of it")  # fmt: skip
        if uses.lower().startswith("actions/upload-artifact@"):
            inputs = step.get("with") if isinstance(step.get("with"), dict) else {}
            name = str(inputs.get("name") or "")
            major = re.match(r"actions/upload-artifact@v(\d+)", uses, re.IGNORECASE)
            if major and int(major.group(1)) <= 3:
                continue  # before v4, uploads with the same name are merged
            if not re.search(rf"{re.escape(runner_ref)}|strategy\.job-index|runner\.arch|matrix\.[\w.-]*target", name):
                problems.append(f"the artifact name `{name or 'artifact'}` would be the same for both Windows jobs, "
                                "and actions/upload-artifact v4+ refuses a second upload with the same name")  # fmt: skip
    return problems, notes


def insert_list_item(workflow: Workflow, job: Job, key: str, after: int, value: str) -> str:
    """The workflow text with `value` inserted after item `after` of the literal list jobs.<id>.strategy.matrix.<key>,
    in the list's own style. Raises Manual if that isn't a clean one-line insertion."""
    import yaml

    seq = child(child(child(child(child(workflow.node, "jobs"), job.id), "strategy"), "matrix"), key)
    if not isinstance(seq, yaml.SequenceNode) or not all(isinstance(n, yaml.ScalarNode) for n in seq.value):
        raise Manual("the runner list isn't a literal list")
    item = seq.value[after]
    if item.start_mark.line != item.end_mark.line:
        raise Manual("the runner list's entry spans lines")
    quote = item.style if item.style in ("'", '"') else ""
    new_value = f"{quote}{value}{quote}"
    lines = workflow.lines[:]
    line = lines[item.start_mark.line]
    if seq.flow_style:
        col = item.end_mark.column
        lines[item.start_mark.line] = line[:col] + f", {new_value}" + line[col:]
    else:
        prefix = line[: item.start_mark.column]
        if not re.fullmatch(r"\s*-\s+", prefix):
            raise Manual("the runner list's entries aren't one per line")
        rest = line[item.end_mark.column :]
        if rest.strip() and not rest.strip().startswith("#"):
            raise Manual("the runner list's entry shares its line")
        lines.insert(item.start_mark.line + 1, prefix + new_value + ("\r" if line.endswith("\r") else ""))
    return "\n".join(lines)


def insert_entry(workflow: Workflow, job: Job, list_path: list[str], after: int, replace: dict[str, str]) -> str:
    """The workflow text with a copy of entry `after` of a literal list of matrix entries inserted after it, with
    the values of the keys in `replace` replaced. Raises Manual unless every value is a one-line scalar."""
    import yaml

    node = child(child(child(workflow.node, "jobs"), job.id), "strategy")
    for part in ["matrix", *list_path]:
        node = child(node, part)
    if not isinstance(node, yaml.SequenceNode) or node.flow_style:
        raise Manual("the matrix entries aren't a block list")
    entry = node.value[after]
    if not isinstance(entry, yaml.MappingNode):
        raise Manual("the matrix entry isn't a mapping")
    first = entry.start_mark.line
    last = last_line(entry)
    if after + 1 < len(node.value) and node.value[after + 1].start_mark.line <= last:
        raise Manual("matrix entries share lines")
    lines = workflow.lines[:]
    block = lines[first : last + 1]
    prefix = block[0][: entry.start_mark.column]
    if not re.fullmatch(r"\s*-\s+", prefix):
        raise Manual("the matrix entry doesn't start its own line")
    edits: dict[int, list[tuple[int, int, str]]] = {}
    for k, v in entry.value:
        if not isinstance(v, yaml.ScalarNode) or v.start_mark.line != v.end_mark.line or v.style in ("|", ">"):
            raise Manual("a matrix entry's value isn't a one-line scalar")
        if k.value in replace:
            quote = v.style if v.style in ("'", '"') else ""
            edits.setdefault(v.start_mark.line - first, []).append(
                (v.start_mark.column, v.end_mark.column, f"{quote}{replace[k.value]}{quote}")
            )
    for offset, spans in edits.items():
        text = block[offset]
        for start, end, new in sorted(spans, reverse=True):
            text = text[:start] + new + text[end:]
        block[offset] = text
    if any("#" in line for line in block):
        raise Manual("the matrix entry has comments, which a copy would repeat")
    return "\n".join(lines[: last + 1] + block + lines[last + 1 :])


def verify(old_text: str, new_text: str, expected_change) -> None:
    """The edited text must load to the original with exactly the expected change applied."""
    import yaml

    old = yaml.safe_load(old_text)
    want = copy.deepcopy(old)
    expected_change(want)
    try:
        got, _ = load_yaml(new_text)
    except ValueError as error:
        raise Manual(f"the edited file doesn't parse ({error})") from error
    if got != want:
        raise Manual("the edited file doesn't load to the original plus the new item")


def unified(path: str, old: str, new: str) -> str:
    diff = difflib.unified_diff(old.split("\n"), new.split("\n"), f"a/{path}", f"b/{path}", lineterm="", n=3)
    return "\n".join(diff) + "\n"


def cibw_uses_line(job: Job) -> int | None:
    """The 0-based line of the job's `pypa/cibuildwheel@` reference, or None."""
    first, last = job.workflow.job_lines(job.id)
    for i, line in enumerate(job.workflow.lines):
        if "pypa/cibuildwheel@" in line.lower() and first <= i <= last:
            return i
    return None


def job_cibw_version(job: Job) -> str | None:
    """The cibuildwheel version a job's build step names: the action's ref or its `# vX.Y.Z` comment, or a pin in a
    run step (`pip install cibuildwheel==X`, in that step or another of the job)."""
    step = job.cibw_step or {}
    version = None
    if isinstance(step.get("uses"), str):
        at = cibw_uses_line(job)
        version = cibw_version(job.workflow.lines[at] if at is not None else step["uses"])
    elif isinstance(step.get("run"), str):
        version = cibw_version("", step["run"])
        if version is None:
            # Installed in another step of the job: pip install cibuildwheel==X.
            for other in job.steps:
                if isinstance(other.get("run"), str) and CIBW_PIN.search(other["run"]):
                    version = cibw_version("", other["run"])
    return version


def cibw_change(job: Job, files: dict[str, str], scan: dict[str, dict] | None = None) -> dict:
    """The diff (or Manual) for a cibuildwheel job."""
    workflow = job.workflow
    runs_on = job.runs_on if isinstance(job.runs_on, str) else ""
    match = MATRIX_REF.fullmatch(runs_on.strip())
    if not match and EXPR.search(runs_on):
        raise Manual(f"runs-on in {job.where} is an expression (`{runs_on[:80]}`): add windows-11-arm where it "
                     "picks the Windows runner")  # fmt: skip
    if not match or match.group(2):
        if any(is_windows(r) for r in job.runners()):
            raise Manual(f"the Windows build is its own job ({job.where}, runs-on: {str(job.runs_on)[:60]}): "
                         "copy that job with runs-on: windows-11-arm")  # fmt: skip
        raise Manual(f"{job.where} doesn't take its runner from a matrix list")
    key = match.group(1)
    matrix = job.matrix if isinstance(job.matrix, dict) else {}
    values = matrix.get(key)
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        if any("windows" in s.lower() for s in strings(matrix.get("include"))):
            raise Manual(f"the Windows build comes from a matrix include entry in {job.where}: add an entry like it "
                         "with windows-11-arm as the runner, and ARM64 (or auto) wherever the entry sets the archs")  # fmt: skip
        raise Manual(f"the runner list matrix.{key} in {job.where} isn't a literal list")
    for part in ("include", "exclude"):
        if any("windows" in s.lower() for s in strings(matrix.get(part))):
            raise Manual(f"matrix.{part} in {job.where} has Windows entries: add matching ones for windows-11-arm")
    windows = [i for i, v in enumerate(values) if is_windows(v)]
    usable = [i for i in windows if values[i] in WINDOWS_X64]
    if not usable:
        raise Manual(hosted_only(job, [values[i] for i in windows]))
    others = {k: v for k, v in matrix.items() if k not in (key, "include", "exclude")}
    hit = next((s for s in strings(others) if X64.search(s)), None)
    if hit is not None:
        raise Manual(
            f"the matrix in {job.where} has an x64 value (`{hit[:60]}`): add the ARM64 values for windows-11-arm"
        )
    env, tool, notes, project = cibw_options(files, job)
    problems = [p for p in (archs_change(env, tool), selector_change(env, tool), arm_override(tool)) if p]
    missing = test_deps_without_wheels(env, tool, project, scan or {})
    if missing:
        problems.append(f"cibuildwheel runs the tests on windows-11-arm, and their dependencies {', '.join(missing)} don't "
                        "install from wheels there (wheelgap's scan): add windows-11-arm and skip the tests there "
                        "(test-skip `*-win_arm64`), or check they build")  # fmt: skip
    build_missing = deps_without_wheels(
        requirement_names((project.get("build-system") or {}).get("requires")), scan or {}
    )
    if build_missing:
        notes.append(f"the build dependencies {', '.join(build_missing)} don't install from wheels on win_arm64 "
                     "(wheelgap's scan), so they're built from source on windows-11-arm")  # fmt: skip
    problems += [
        f"cibuildwheel setting {s} names x64, so it may need an ARM64 variant" for s in x64_settings(env, tool)
    ]
    step_problems, step_notes = step_checks(job, [values[i] for i in windows], f"matrix.{key}")
    problems += step_problems
    if problems:
        raise Manual("; ".join(problems))
    after = usable[-1]
    new_text = insert_list_item(workflow, job, key, after, ARM_RUNNER)
    verify(
        workflow.text, new_text, lambda d: d["jobs"][job.id]["strategy"]["matrix"][key].insert(after + 1, ARM_RUNNER)
    )
    version = job_cibw_version(job)
    summary = f"add {ARM_RUNNER} to matrix.{key} of job `{job.id}`"
    needs = None
    parsed = version_tuple(version) if version else None
    if parsed is not None and parsed < CIBW_MIN:
        # The diff alone isn't the whole change: no diff, and the words say both parts.
        needs = ".".join(map(str, CIBW_MIN))
        raise Manual(f"{summary}, and update cibuildwheel from {version} to {needs} or later, the first release "
                     "documented with windows-11-arm")  # fmt: skip
    if version is None:
        notes.append("the cibuildwheel version couldn't be read: windows-11-arm needs cibuildwheel ≥ "
                     + ".".join(map(str, CIBW_MIN)))  # fmt: skip
    return {
        "diff": unified(workflow.path, workflow.text, new_text),
        "summary": summary,
        "notes": notes + step_notes,
        "builder_version": version,
        "needs_builder": needs,
    }


# Keys of a maturin matrix entry that can be copied to the ARM64 one as they are (manylinux is ignored on Windows).
MATURIN_COPY = {"manylinux"}
MATURIN_TARGETS = {"x64": "aarch64", "x86_64": "aarch64", "x86_64-pc-windows-msvc": "aarch64-pc-windows-msvc"}


def maturin_change(job: Job) -> dict:
    workflow = job.workflow
    runs_on = job.runs_on if isinstance(job.runs_on, str) else ""
    match = MATRIX_REF.fullmatch(runs_on.strip())
    if not match and EXPR.search(runs_on):
        raise Manual(f"runs-on in {job.where} is an expression (`{runs_on[:80]}`): add a matrix entry with "
                     f"runner: {ARM_RUNNER} and target: aarch64 where it picks the Windows runner")  # fmt: skip
    if not match:
        if any(is_windows(r) for r in job.runners()):
            raise Manual(f"the Windows build runs on a fixed runner ({job.where}, runs-on: {str(job.runs_on)[:60]}): "
                         f"add a matrix entry with runner: {ARM_RUNNER} and target: aarch64")  # fmt: skip
        raise Manual(f"{job.where} doesn't take its runner from the matrix")
    list_key, runner_key = match.groups()
    matrix = job.matrix if isinstance(job.matrix, dict) else {}
    if runner_key is None:  # runs-on: ${{ matrix.os }} with include entries {os, target}
        list_path, runner_key = ["include"], list_key
        if isinstance(matrix.get(list_key), list):
            raise Manual(f"matrix.{list_key} in {job.where} is crossed with the other matrix values")
    else:
        list_path = [list_key]
    entries = matrix.get(list_path[0])
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise Manual(f"the matrix entries in {job.where} aren't a literal list")
    inputs = (job.cibw_step or {}).get("with") if isinstance((job.cibw_step or {}).get("with"), dict) else {}
    target_ref = str(inputs.get("target") or "")
    tm = MATRIX_REF.fullmatch(target_ref.strip())
    if not tm or (tm.group(2) and tm.group(1) != list_key) or (not tm.group(2) and list_path != ["include"]):
        raise Manual(f"maturin-action's target in {job.where} doesn't come from the same matrix entry as the runner")
    target_key = tm.group(2) or tm.group(1)
    x64 = [
        i for i, e in enumerate(entries) if e.get(runner_key) in WINDOWS_X64 and e.get(target_key) in MATURIN_TARGETS
    ]
    if not x64:
        raise Manual(hosted_only(job, [str(e.get(runner_key)) for e in entries if is_windows(e.get(runner_key))]))
    if "exclude" in matrix and any("windows" in s.lower() for s in strings(matrix["exclude"])):
        raise Manual(f"matrix.exclude in {job.where} has Windows entries")
    source = entries[x64[0]]
    replace = {runner_key: ARM_RUNNER, target_key: MATURIN_TARGETS[source[target_key]]}
    python_arch = None
    for step in job.steps:
        if isinstance(step.get("uses"), str) and step["uses"].lower().startswith("actions/setup-python@"):
            arch = str((step.get("with") or {}).get("architecture") or "") if isinstance(step.get("with"), dict) else ""
            am = MATRIX_REF.fullmatch(arch.strip())
            if am and (am.group(2) or am.group(1)) == target_key:
                raise Manual(f"setup-python's architecture in {job.where} comes from the maturin target, and aarch64 "
                             "isn't a setup-python architecture: give the entries a python_arch (x64, x86, arm64), "
                             "as maturin generate-ci does, and add the windows-11-arm entry")  # fmt: skip
            if am:
                python_arch = am.group(2) or am.group(1)
    copied, unknown = [], []
    for k, v in source.items():
        if k in replace:
            continue
        if k == python_arch and v == "x64":
            replace[k] = "arm64"
            continue
        if isinstance(v, str) and v in MATURIN_TARGETS:  # a second spelling of the target (target-triple)
            replace[k] = MATURIN_TARGETS[v]
            continue
        if any(X64.search(s) for s in strings(v)):
            raise Manual(f"the x64 matrix entry's `{k}` is `{str(v)[:60]}`: its ARM64 value isn't known")
        if k not in MATURIN_COPY:
            unknown.append(f"`{k}: {str(v)[:60]}`")
        copied.append(f"{k}: {str(v)[:60]}")
    if unknown:
        raise Manual(f"add a matrix entry like the x64 one in {job.where} with runner: {ARM_RUNNER} and target: "
                     f"{replace[target_key]}, and decide what its {', '.join(unknown)} should be on ARM64")  # fmt: skip
    problems, notes = step_checks(
        job, [], f"matrix.{list_key}.{runner_key}" if list_path != ["include"] else f"matrix.{list_key}"
    )
    if problems:
        raise Manual("; ".join(problems))
    new_entry = {**source, **replace}
    new_text = insert_entry(workflow, job, list_path, x64[0], replace)  # the copy goes right after the x64 entry
    verify(
        workflow.text,
        new_text,
        lambda d: d["jobs"][job.id]["strategy"]["matrix"][list_path[0]].insert(x64[0] + 1, new_entry),
    )
    if copied:
        notes.append("copied from the x64 entry unchanged: " + ", ".join(copied))
    uses = str((job.cibw_step or {}).get("uses") or "")
    version = MATURIN_USES.match(uses).group(1) if MATURIN_USES.match(uses) else None
    return {
        "diff": unified(workflow.path, workflow.text, new_text),
        "summary": f"add a matrix entry with runner: {ARM_RUNNER} and target: {replace[target_key]} to job `{job.id}`",
        "notes": notes,
        "builder_version": version,
        "needs_builder": None,
    }


# What a README's opening says about the project itself (not about an alternative it lists further down).
STATE = r"(unmaintained|no longer (?:actively )?maintained|not (?:actively )?maintained|deprecated|obsolete)"
README_HEAD = 1500  # characters: the title, badges and first paragraphs


def unmaintained_line(head: str, name: str) -> str | None:
    """The sentence near the top of a README that says this project is unmaintained or deprecated, or None."""
    subjects = r"(?:this|the) (?:library|project|package|repo|repository|module|software|code)"
    names = "|".join(re.escape(n) for n in {name, canonical(name), canonical(name).replace("-", "_")})
    pattern = re.compile(
        rf"(?i)(?:\b(?:{subjects})|(?<![\w-])(?:{names})(?![\w-]))[^.\n]{{0,60}}\b(?:is|has been|was)\b[^.\n]{{0,25}}"
        rf"\b{STATE}\b|^\W*(?:\*\*|#+\s*|>\s*)?(?:{STATE})\b"
    )
    for sentence in re.split(r"(?<=[.!?])\s+|\n", head):
        sentence = sentence.strip()
        if pattern.search(sentence):
            return re.split(r"[,;:(]", sentence)[0].strip()  # the clause that says it, without what follows
    return None


STALE_DAYS = 548  # 18 months without a push


def one_line(text: str, limit: int = 600) -> str:
    """Text on one line: whitespace (newlines from upstream files included) collapsed, and cut at `limit`."""
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def unmaintained(bundle: dict) -> str | None:
    """Why the repo looks unmaintained: its README's opening says so, or nothing was pushed for 18 months."""
    line = unmaintained_line((bundle.get("readme") or "")[:README_HEAD], bundle["name"])
    if line:
        return f"its README says \u201c{one_line(line.strip(' #*>'), 160)}\u201d"
    pushed = ((bundle.get("repo") or {}).get("pushed_at") or "")[:10]
    fetched = str(bundle.get("fetched") or "")[:10]
    try:
        days = (dt.date.fromisoformat(fetched) - dt.date.fromisoformat(pushed)).days
    except ValueError:
        return None
    if days <= STALE_DAYS:
        return None
    # No pushes alone isn't enough: not with an open pull request about it, or a maintainer still answering.
    if bundle.get("maintainer_activity") or any(
        r.get("kind") == "pull request" and r.get("state") == "open" for r in bundle.get("related") or []
    ):
        return None
    return f"nothing has been pushed to the repo since {pushed}, and no maintainer has commented in a year"


def release_key(version: str) -> tuple[int, ...]:
    match = re.match(r"\d+(?:\.\d+)*", version)
    return tuple(int(p) for p in match.group(0).split(".")) if match else ()


def released_elsewhere(bundle: dict, target: str = "win_arm64") -> dict | None:
    """The newest wheel for the target (win_arm64, or cp314t) on download.pytorch.org from the latest release's series
    (same major.minor, not newer), as {url, version, file}, or None."""
    index = bundle.get("pytorch") or {}
    latest = release_key(bundle["version"])
    if len(latest) < 2 or not isinstance(index.get("url"), str) or not SAFE_LINK.fullmatch(index["url"]):
        return None
    best = None
    for name in index.get("files") or []:
        match = ELSEWHERE_WHEEL[target].fullmatch(name)
        if not match or canonical(match.group(1)) != canonical(bundle["name"]):
            continue
        key = release_key(match.group(2))
        if key[:2] == latest[:2] and key <= latest and (best is None or key > best[0]):
            best = (key, match.group(2), name)
    return {"url": index["url"], "version": best[1], "file": best[2]} if best else None


def mentions_package(text: str, subdir: str, name: str) -> bool:
    names = {subdir, canonical(name), canonical(name).replace("-", "_")}
    return any(n and n in text for n in names)


def analyze_bundle(bundle: dict, scan: dict[str, dict] | None = None, target: str = "win_arm64") -> dict:
    """One package's record (without lab evidence and status, which analyze() adds). `scan` is {canonical name:
    {result, compiled, blockers} on 3.14 win-arm64} from the scan (scan_results()), for Windows on ARM only."""
    noun = TARGET_NOUN[target]
    record = {
        "rank": bundle["rank"],
        "name": bundle["name"],
        "version": bundle["version"],
        "repo": None,
        "repo_url": None,
        "sha": None,
        "default_branch": None,
        "archived": False,
        "pushed_at": None,
        "subdir": ".",
        "builder": None,
        "builder_version": None,
        "needs_builder": None,
        "workflow": None,
        "workflow_url": None,
        "job": None,
        "change": None,
        "summary": "",
        "notes": [],
        "diff": None,
        "evidence": [],
        "related": [r for r in bundle.get("related") or [] if isinstance(r, dict)],
    }
    if bundle.get("error"):
        return {**record, "change": "not-checked", "summary": one_line(str(bundle["error"]))}
    elsewhere = released_elsewhere(bundle, target)
    if elsewhere:
        return {**record, "change": "released-elsewhere",
                "evidence": [{"text": elsewhere["file"], "url": elsewhere["url"], "path": elsewhere["url"], "line": None}],
                "summary": f"{TARGET_WHEEL[target]} wheels for {elsewhere['version']} are on download.pytorch.org "
                           f"({elsewhere['url']}), not on PyPI"
                           + ("" if release_key(elsewhere["version"]) == release_key(bundle["version"])
                              else f" (PyPI's latest is {bundle['version']})")}  # fmt: skip
    why = vendor_block(bundle.get("pypi") or {}, target)
    if why:  # a closed-source or CUDA 12 build, whatever repo PyPI links (NVIDIA/cutlass's DSL libraries)
        return {**record, "change": "blocked", "summary": f"blocked: {why}"}
    repo = bundle.get("repo")
    moved = bundle.get("moved")
    if not repo:
        if moved:
            return {**record, "change": "not-checked",
                    "summary": f"{moved['from']} is archived and says it moved to {moved['to']}: not analysed there"}  # fmt: skip
        seen = bundle.get("repos_seen") or []
        gone = bundle.get("repo_404")
        if isinstance(gone, str) and FULL_NAME.fullmatch(gone):
            return {**record, "change": "not-checked",
                    "summary": f"PyPI's project URLs link the GitHub repo {gone}, which isn't public (GitHub answers "
                               "404), so none was read"}  # fmt: skip
        summary = "PyPI's project URLs don't link a GitHub repo for it"
        if len(seen) > 1:
            summary = f"PyPI's project URLs name {len(seen)} different GitHub repos, so none is taken"
        return {**record, "change": "not-linked", "summary": summary}
    record.update({
        "repo": repo["full_name"],
        "repo_url": f"https://github.com/{repo['full_name']}",
        "sha": repo["sha"],
        "default_branch": repo["default_branch"],
        "archived": bool(repo.get("archived")),
        "pushed_at": repo.get("pushed_at") if isinstance(repo.get("pushed_at"), str) else None,
        "subdir": repo.get("subdir") or ".",
    })  # fmt: skip
    if moved:
        record["notes"].append(f"{moved['from']} is archived and says it moved to {moved['to']}: read there")
    if repo.get("override"):
        record["notes"].append("PyPI doesn't link this repo; it's from the tracker's hand-checked list")
    if record["archived"]:
        return {**record, "change": "blocked", "summary": "blocked: the repo is archived and names no new home"}
    for r in record["related"]:
        if r.get("kind") == "pull request" and r.get("state") == "closed":
            record["notes"].append(f"a pull request about {noun} was closed without merging (#{r.get('number')}): "
                                   "find out why before proposing another")  # fmt: skip
        elif r.get("kind") == "pull request" and r.get("state") == "merged":
            record["notes"].append(f"a pull request about {noun} was merged (#{r.get('number')}): check what "
                                   "it changed")  # fmt: skip
    if target == "freethreaded":
        record = _analyze_repo_ft(bundle, record, repo)
    else:
        record = _analyze_repo(bundle, record, repo, scan)
    # After the analysis, which finds the files the wheel build uses.
    pr_relevance(record, record.pop("_wheel_files", set()), target)
    record["summary"] = one_line(record["summary"])
    record["notes"] = [one_line(n) for n in record["notes"]]
    reason = unmaintained(bundle)
    if reason and record["change"] in ("diff", "manual", "custom", "done-upstream"):
        record["notes"].append(one_line(f"before the unmaintained check: {record['summary']}"))
        record.update({"change": "unmaintained", "diff": None, "needs_builder": None,
                       "summary": f"unmaintained: {reason}, so no change is suggested"})  # fmt: skip
    return record


def _analyze_repo(bundle: dict, record: dict, repo: dict, scan: dict[str, dict] | None) -> dict:
    """analyze_bundle() for a readable, unarchived repo: what its workflows say."""
    files: dict[str, str] = bundle.get("files") or {}
    subdir = repo.get("subdir") or "."
    workflows = []
    for path in sorted(files):
        if not path.startswith(".github/workflows/"):
            continue
        if subdir != "." and not mentions_package(files[path], subdir, bundle["name"]):
            continue  # a monorepo: only workflows that name this package's directory or name
        try:
            workflows.append(Workflow(path, files[path]))
        except ValueError as error:
            record["notes"].append(f"{path} couldn't be read: {error}")
    jobs = find_jobs(workflows)
    windows_jobs = [j for j in jobs if j.builds_windows() and j.builder]
    builders = [j for j in jobs if j.builder]
    wheel_jobs = [j for j in jobs if wheel_like(j)]
    record["_wheel_files"] = wheel_build_files(jobs, builders, workflows, files, subdir)
    # Evidence first: in a job that builds wheels (cibuildwheel, maturin or custom), or the cibuildwheel config.
    ranges: dict[str, list[tuple[int, int]]] = {}
    config_ranges: dict[str, list[tuple[int, int]]] = {}
    for job in wheel_jobs:
        ranges.setdefault(job.workflow.path, []).append(job.workflow.job_lines(job.id))
        config_ranges.setdefault(job.workflow.path, []).extend(job.workflow.config_lines(job))
    config = {p: t for p, t in files.items() if p.endswith(".toml")}
    # Evidence only from build configuration: runners, matrices, builder inputs and env, not scripts or step names.
    evidence = arm_evidence({**{w.path: w.text for w in workflows if w.path in config_ranges}, **config}, repo,
                            config_ranges)  # fmt: skip
    for job in builders:  # maturin: an x64 runner cross-compiling an aarch64 Windows target
        if job.builder != "maturin" or not isinstance(job.matrix, dict):
            continue
        for entry in [e for v in job.matrix.values() if isinstance(v, list) for e in v if isinstance(e, dict)]:
            if any(is_windows(v) for v in entry.values()) and "aarch64" in strings(entry):
                evidence.append({"text": f"matrix entry {json.dumps(entry)[:150]}", "path": job.workflow.path,
                                 "line": job.workflow.job_lines(job.id)[0] + 1,
                                 "url": blob_url(repo, job.workflow.path, job.workflow.job_lines(job.id)[0] + 1)})  # fmt: skip
    commented = commented_arm({w.path: w.text for w in workflows if w.path in ranges}, repo, ranges)
    if evidence:
        first = evidence[0]
        return {**record, "change": "done-upstream", "evidence": evidence[:10],
                "builder": (windows_jobs or builders)[0].builder if (windows_jobs or builders) else "custom",
                "job": next((j.id for j in wheel_jobs if j.workflow.path == first["path"]
                             and j.workflow.job_lines(j.id)[0] <= first["line"] - 1 <= j.workflow.job_lines(j.id)[1]), None),
                "workflow": first["path"], "workflow_url": blob_url(repo, first["path"]),
                "summary": f"already on {repo['default_branch']} ({first['path']} line {first['line']}), but the latest "
                           "PyPI release doesn't have a win_arm64 wheel"}  # fmt: skip
    if commented:
        first = commented[0]
        return {**record, "change": "manual", "evidence": commented,
                "builder": (windows_jobs or builders)[0].builder if (windows_jobs or builders) else "custom",
                "workflow": first["path"], "workflow_url": blob_url(repo, first["path"]),
                "summary": f"Windows on ARM is commented out in {first['path']} line {first['line']} "
                           f"(`{first['text'][:120]}`): the maintainers have tried it, so find out why first"}  # fmt: skip
    if subdir != "." and not workflows:
        return {**record, "change": "custom", "builder": "custom",
                "summary": f"custom build: no workflow in {repo['full_name']} names {subdir}, so its wheels are built "
                           "by scripts or CI outside GitHub Actions"}  # fmt: skip
    if not windows_jobs:
        custom = [j for j in wheel_jobs if not j.builder and j.builds_windows()]
        custom = [j for j in custom if j.workflow.publishes] or custom
        if builders and not custom:
            names = ", ".join(sorted({j.builder for j in builders}))
            record["builder"] = builders[0].builder
            summary = unread_runners(builders) or (
                f"uses {names}, but none of its jobs runs on Windows in these workflows: the Windows wheels are built "
                "somewhere this check doesn't read, so it gives no instruction"
            )
            return {**record, "change": "manual", "summary": summary}
        record["builder"] = "custom"
        if custom:
            job = custom[0]
            summary = (f"custom build: the Windows wheels seem to come from {job.where}, which doesn't use "
                       "cibuildwheel or maturin-action")  # fmt: skip
            record.update(
                {"workflow": job.workflow.path, "workflow_url": blob_url(repo, job.workflow.path), "job": job.id}
            )
        elif not workflows:
            summary = "custom build: no GitHub Actions workflows, so the wheels are built elsewhere"
        else:
            summary = "custom build: no GitHub Actions job builds Windows wheels with cibuildwheel or maturin-action"
        return {**record, "change": "custom", "summary": summary}
    # The release build: prefer jobs in workflows that publish to PyPI.
    publishing = [j for j in windows_jobs if j.workflow.publishes] or windows_jobs
    builder_names = {j.builder for j in publishing}
    record["builder"] = "cibuildwheel" if "cibuildwheel" in builder_names else "maturin"
    if len(publishing) > 1:
        # One main build and others for PyPy, pre-releases, 32-bit and the like: the main one, with a note.
        main = [j for j in publishing if not SECONDARY.search(f"{j.id} {j.workflow.path}")]
        if len(main) != 1:
            where = "; ".join(j.where for j in publishing[:4])
            return {**record, "change": "manual",
                    "summary": f"several jobs build Windows wheels ({where}): add windows-11-arm to the one that releases"}  # fmt: skip
        record["notes"].append("other jobs build Windows wheels too, unchanged here: "
                               + "; ".join(j.where for j in publishing if j is not main[0]))  # fmt: skip
        publishing = main
    job = publishing[0]
    record.update({"workflow": job.workflow.path, "workflow_url": blob_url(repo, job.workflow.path), "job": job.id})
    if BAD_BREAKS.search(job.workflow.text):
        return {**record, "change": "manual", "summary": f"{job.workflow.path} has unusual line breaks, so no diff"}
    try:
        result = cibw_change(job, files, scan) if job.builder == "cibuildwheel" else maturin_change(job)
    except Manual as manual:
        return {**record, "change": "manual", "summary": str(manual)[:1000]}
    if len(result["diff"].encode()) > MAX_DIFF_BYTES:
        return {
            **record,
            "change": "manual",
            "summary": "the diff came out too large to be the small change it should be",
        }
    record["notes"] += result.pop("notes")
    return {**record, **result, "change": "diff"}


def add_lab(record: dict, lab: dict[str, dict[str, dict]], target: str = "win_arm64") -> dict:
    found = lab.get(canonical(record["name"]), {})
    targets, main = TARGET_LAB[target]
    record["lab"] = {t: lab_summary(found.get(t)) for t in targets}
    record["status"] = final_status(record["change"], record["lab"][main], record.get("related"), target)
    return record


def counts(records: list[dict], target: str = "win_arm64") -> dict[str, int]:
    out = dict.fromkeys(TARGET_STATUSES[target], 0)
    for record in records:
        out[record["status"]] += 1
    return out


def scan_results(coverage: object) -> dict[str, dict]:
    """{canonical name: {result, compiled, blockers}} on SCAN_TARGET for the scan's packages: `compiled` when it has a
    platform wheel somewhere (an sdist-only package is usually pure Python, and builds anywhere), `blockers` the
    packages the whole-tree check found without a wheel there (top 500 only, else [])."""
    if not isinstance(coverage, dict):
        return {}
    labels = [t.get("label") for t in coverage.get("targets") or [] if isinstance(t, dict)]
    if SCAN_TARGET not in labels:
        return {}
    at = labels.index(SCAN_TARGET)
    out = {}
    for package in coverage.get("packages") or []:
        results = package.get("results") if isinstance(package, dict) else None
        if not isinstance(package.get("name"), str) or not isinstance(results, list) or len(results) <= at:
            continue
        install = (package.get("install") or {}).get(SCAN_TARGET) if isinstance(package.get("install"), dict) else None
        blockers = [canonical(b["name"]) for b in (install or {}).get("blockers") or []
                    if isinstance(b, dict) and isinstance(b.get("name"), str)]  # fmt: skip
        out[canonical(package["name"])] = {
            "result": results[at],
            "compiled": not package.get("pure") and "wheel" in results,
            "blockers": blockers,
        }
    return out


def analyze(
    timeline_path: Path, builds_path: Path, coverage_path: Path, cache: Path, out: Path, top: int = TOP,
    target: str = "win_arm64",
) -> dict:
    timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
    scan = scan_results(json.loads(coverage_path.read_text(encoding="utf-8"))) if target == "win_arm64" else {}
    # Final releases that shipped win_arm64 before the latest (the timeline's dropped.win_arm64).
    last_arm = {
        canonical(r["name"]): r["last_version"]
        for r in (timeline.get("dropped") or {}).get("win_arm64") or []
        if isinstance(r, dict) and isinstance(r.get("name"), str) and isinstance(r.get("last_version"), str)
    }
    rows = candidates(timeline, top, target)
    builds = json.loads(builds_path.read_text(encoding="utf-8")) if builds_path.is_file() else None
    lab = lab_results(builds, TARGET_LAB[target][0])
    records = []
    for row in rows:
        path = cache / "bundles" / f"{row['name']}.json"
        if path.is_file():
            bundle = json.loads(path.read_text(encoding="utf-8"))
        else:
            bundle = {**row, "error": "not fetched"}
        bundle.update({"rank": row["rank"], "version": row["version"]})
        record = analyze_bundle(bundle, scan, target)
        earlier = last_arm.get(canonical(record["name"])) if target == "win_arm64" else None
        if record["change"] == "done-upstream" and earlier:
            record["summary"] += f" (earlier releases did, up to {earlier})"
        records.append(add_lab(record, lab, target))
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    fetched = sorted(
        json.loads(p.read_text(encoding="utf-8")).get("fetched") or "" for p in (cache / "bundles").glob("*.json")
    )
    data = {
        "schema": SCHEMA,
        **({"target": target} if target != "win_arm64" else {}),  # the Windows on ARM file predates targets
        "generated": now.isoformat(timespec="seconds"),
        "fetched": fetched[0] if fetched else None,
        "timeline_generated": timeline.get("generated"),
        "builds_updated": builds.get("updated") if isinstance(builds, dict) else None,
        "top": top,
        "candidates": len((timeline.get("one_config_away") or {}).get(target) or []),
        "method": (METHOD if target == "win_arm64" else FT_METHOD).format(top=top),
        "sources": SOURCES if target == "win_arm64" else FT_SOURCES,
        "statuses": TARGET_STATUSES[target],
        "counts": counts(records, target),
        "packages": records,
    }
    problems = check(data)
    if problems:
        sys.exit("build_upstream_fixes: " + "; ".join(problems[:10]))
    write_atomic(out, json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    return data


# -- free-threaded CPython 3.14 (needs PyYAML) ---------------------------------------------------------------------
#
# The same repo, workflow and pull request reading as Windows on ARM; what differs is what the build config must say.
# cibuildwheel (its changelog, and `--print-build-identifiers` of each release): 3.0.0 added CPython 3.14, behind
# `enable = ["cpython-prerelease"]`; from 3.1.0, 3.14 and its free-threaded build (cp314t) are built by default; 4.0.0
# removed the `cpython-freethreading` enable group (4.3.5 refuses it). So a pin of 3.1.0 or later builds cp314t
# unless the build or skip selection leaves it out. maturin-action builds the interpreters its args name (-i), or
# with --find-interpreter every one it finds, which on Linux includes 3.14t (its README); PyO3 builds free-threaded
# extensions from 0.23.

FT_LAB_TARGETS = ("3.14t linux-x86_64", "3.14t win-arm64")
FT_LAB_MAIN = "3.14t linux-x86_64"
FT_STATUSES = {
    "ready": "ready",
    "ready-untested": "ready, untested",
    "gil-on": "ready, GIL turns on",
    "lab-failed": "lab build failed",
    **{k: v for k, v in STATUSES.items() if k not in ("ready", "ready-untested", "lab-failed")},
}
TARGET_STATUSES = {"win_arm64": STATUSES, "freethreaded": FT_STATUSES}
TARGET_LAB = {"win_arm64": (LAB_TARGETS, LAB_MAIN), "freethreaded": (FT_LAB_TARGETS, FT_LAB_MAIN)}
CIBW_314 = (3, 0, 0)  # the first cibuildwheel with CPython 3.14 (as a pre-release)
CIBW_FT_DEFAULT = (3, 1, 0)  # the first that builds 3.14t by default
CIBW_NO_FT_ENABLE = (4, 0, 0)  # removed the cpython-freethreading enable group
PYO3_FT = (0, 23)  # the first PyO3 that builds for free-threaded Python
PYO3_314 = (0, 25)  # the first PyO3 that supports Python 3.14 (0.25.0: "Support Python 3.14.0b1")
PYO3_SAFE_DEFAULT = (0, 28)  # from here a #[pymodule] declares it doesn't need the GIL unless it says gil_used = true
NEWEST = (999, 999, 999)
FT_PLATFORMS = ("manylinux_x86_64", "manylinux_aarch64", "musllinux_x86_64", "macosx_arm64", "macosx_x86_64",
                "win_amd64", "win_arm64")  # fmt: skip
FT_IDS = [f"cp314t-{p}" for p in FT_PLATFORMS]
PY314_IDS = [f"cp314-{p}" for p in FT_PLATFORMS]
FT_SOURCES = {
    "cibuildwheel_enable": "https://cibuildwheel.pypa.io/en/stable/options/#enable",
    "cibuildwheel_build_skip": "https://cibuildwheel.pypa.io/en/stable/options/#build-skip",
    "cibuildwheel_changelog": "https://cibuildwheel.pypa.io/en/stable/changelog/",
    "cpython_extensions": "https://docs.python.org/3/howto/free-threading-extensions.html",
    "cpython_python": "https://docs.python.org/3/howto/free-threading-python.html",
    "pyo3_free_threading": "https://pyo3.rs/main/free-threading.html",
    "maturin_action": "https://github.com/PyO3/maturin-action#readme",
    "free_threading_ci": "https://py-free-threading.github.io/ci/",
}
FT_METHOD = (
    "The candidates are the compiled packages in PyPI's top 5,000 whose latest release has a CPython 3.14 wheel "
    "(cp314, or abi3 from a CPython tag up to cp314) and neither a cp314t nor an abi3t wheel (one_config_away."
    "freethreaded in data/timeline.json), the top {top} by rank. The repo, its files at the default branch's HEAD "
    "commit, and the archived, moved and unmaintained rules are the Windows on ARM page's. Blocked: a closed-source "
    "vendor build (a proprietary licence and no source repo), or an archived repo with no new home. The builder is "
    "cibuildwheel or maturin (PyO3/maturin-action) in a job of a workflow that publishes (or, if none publishes, any "
    "job that runs them), otherwise custom. cibuildwheel: 3.1.0 and later build CPython 3.14t by default, 3.0 needed "
    "pre-release flags, older releases have no 3.14; so the change is done upstream when the pinned version is 3.1.0 "
    "or later and its build and skip selection (environment CIBW_BUILD and CIBW_SKIP, or [tool.cibuildwheel] in "
    "pyproject.toml or its config file) leaves cp314t in. A diff is given only for a clean literal edit of that "
    "selection: removing the skip patterns that leave out cp314t (such as *t-* or cp3??t-*), or adding cp314t-* next "
    "to cp314-* in a build list, and only if the edited file still parses and loads to the original with exactly "
    "that change. A build that declares the limited API (Py_LIMITED_API, py_limited_api, meson-python's "
    "limited-api, scikit-build-core's wheel.py-api) in setup.py, setup.cfg or pyproject.toml without a "
    "Py_GIL_DISABLED check in that file gets words, not a diff or done upstream: the free-threaded build doesn't "
    "support the limited API. maturin-action: done upstream when its args name a 3.14t interpreter, or --find-interpreter on a "
    "Linux runner (where maturin-action finds 3.14t without setup), with PyO3 0.25 or later (0.23 added "
    "free-threading, 0.25 Python 3.14); a diff only adds "
    "python3.14t next to python3.14 in a literal -i list on Linux runners. Anything else is described in words. A "
    "build isn't the whole change: each extension module must declare it doesn't need the GIL (Py_mod_gil with "
    "Py_MOD_GIL_NOT_USED, or PyO3's gil_used = false, the default from PyO3 0.28), or importing it turns the GIL back "
    "on. Lab evidence is the wheelgap build lab's sdist build and import on free-threaded 3.14t (Linux x86-64, and "
    "windows-11-arm), with whether the import kept the GIL off (data/builds.json), not a run of the project's own "
    "workflow. Pull requests are searched for free-threading in their title or body (free-threaded, nogil, 3.13t, "
    "3.14t, cp313t, cp314t, Py_GIL_DISABLED and the like); a repo with an open one that isn't a draft or a bot's, "
    "whose title is about it without naming only another version (3.13 or 3.15), and that changes a file the wheel "
    "build uses (a wheel job's workflow or a script it runs, the package's build configuration, or a file in "
    ".github/, ci/, tools/, scripts/ or packaging/ whose path names wheels, free-thread, ft, 314t or nogil; not "
    "only tests or other CI) has status proposed "
    "when the finding is a diff, a manual change or a custom build; an already-done, released-elsewhere, blocked or "
    "unmaintained finding keeps its own status. Closed and merged ones are listed only when their title is about it."
)
# Job and workflow names of builds that aren't the main release; a free-threaded job is one of ours here.
FT_SECONDARY = re.compile(r"(?i)pypy|pre-?release|rocm|cuda|win32|\b32\b|test|svn|\bdev\b|-rc\b|_rc\b|nightly|debug")
LINUX_RUNNER = re.compile(r"(?i)ubuntu|linux")
FT_INTERPRETER = re.compile(r"(?<![\w.])(?:python)?3\.14t(?![\w.])")
PY314_INTERPRETER = re.compile(r"(?<![\w.])(python)?3\.14(?![\w.t])")


def cibw_floor(job: Job) -> tuple[tuple[int, ...] | None, str | None]:
    """(the oldest cibuildwheel version a job can run, as a tuple, or None if it can't be read; how it's named).
    An exact pin or the action's ref is that version (a floating tag, v3, means its newest); `>=` or an unpinned
    install (pip, pipx run, uvx) gets the newest release."""
    step = job.cibw_step or {}
    if isinstance(step.get("uses"), str):
        version = job_cibw_version(job)
        return (version_tuple(version) if version else None), version
    runs = "\n".join(str(s.get("run")) for s in job.steps if isinstance(s.get("run"), str))
    match = re.search(r"cibuildwheel\s*(==|~=|>=)\s*v?(\d+(?:\.\d+){0,2})(?![\d.])", runs)
    if match:
        op, version = match.groups()
        parts = version_tuple(version)
        if op == "==":
            return parts, version
        if op == "~=":
            kept = len(version.split(".")) - 1
            return tuple(list(parts)[:kept] + [999] * (3 - kept)), f"~={version}"
        return NEWEST, f">={version}"
    if re.search(r"(?m)\b(pip3?\s+install|pipx\s+(run|install)|uvx|uv\s+tool\s+(run|install))\b[^\n#]*(?<![\w-])"
                 r"cibuildwheel(?![\w.=<>~!-])", runs):  # fmt: skip
        return NEWEST, "unpinned"
    return None, None


def selection(env: dict, tool: dict, job: Job | None = None) -> tuple[list[str], list[str], str, str]:
    """(build, skip, where build is set, where skip is set) as cibuildwheel reads them: the environment replaces
    [tool.cibuildwheel]. CIBW_BUILD set to exactly ${{ matrix.KEY }}, with KEY a literal list of strings in the job's
    matrix, is every value of that list (one per matrix job; where = "matrix"). Raises Manual for any other
    expression, or a platform table that sets them."""
    env = dict(env)
    matrix_build = None
    ref = MATRIX_REF.fullmatch(str(env.get("CIBW_BUILD") or "").strip())
    if job is not None and ref and not ref.group(2):
        values = job._matrix_values(ref.group(1), None)
        if values and all(isinstance(v, str) and not EXPR.search(v) for v in values):
            matrix_build = [w for v in values for w in words(v)]
            env.pop("CIBW_BUILD")
    for key in ("CIBW_BUILD", "CIBW_SKIP", "CIBW_ENABLE"):
        if isinstance(env.get(key), str) and EXPR.search(env[key]):
            raise Manual(f"{key} is set from a workflow expression (`{one_line(env[key], 80)}`), so this check can't "
                         "read which builds it selects")  # fmt: skip
    for platform in ("linux", "macos", "windows"):
        table = tool.get(platform) if isinstance(tool.get(platform), dict) else {}
        if "build" in table or "skip" in table:
            raise Manual(f"[tool.cibuildwheel.{platform}] sets its own build or skip, which this check doesn't read")
    build_where = "CIBW_BUILD" if "CIBW_BUILD" in env else ("build" if "build" in tool else "")
    skip_where = "CIBW_SKIP" if "CIBW_SKIP" in env else ("skip" if "skip" in tool else "")
    build = words(env["CIBW_BUILD"]) if build_where == "CIBW_BUILD" else words(tool.get("build"))
    skip = words(env["CIBW_SKIP"]) if skip_where == "CIBW_SKIP" else words(tool.get("skip"))
    if matrix_build is not None:
        build, build_where = matrix_build, "matrix"
    return build, skip, build_where, skip_where


LIMITED_API = re.compile(
    r"(?<![A-Za-z0-9_])Py_LIMITED_API(?![A-Za-z0-9_])|"  # the macro itself, not USE_PY_LIMITED_API = "0"
    r"(?i:py_limited_api['\"]?\s*[=:]\s*(True|['\"]?cp3)|limited-api\s*=\s*true|py-api\s*=\s*['\"]cp3)"
)


def limited_api(files: dict[str, str], folder: str) -> dict | None:
    """Where the package's build declares the limited API (abi3) with no Py_GIL_DISABLED check in that file:
    setup.py (Py_LIMITED_API, py_limited_api), setup.cfg ([bdist_wheel] py_limited_api) or pyproject.toml
    (meson-python's limited-api, scikit-build-core's wheel.py-api). CPython's free-threaded build doesn't support the
    limited API, so such a build needs it turned off for free-threaded Python first. {path, line, text} or None."""
    prefix = "" if folder == "." else f"{folder}/"
    for name in ("setup.py", "setup.cfg", "pyproject.toml"):
        path = prefix + name
        text = files.get(path)
        if not text or "Py_GIL_DISABLED" in text:
            continue
        for i, line in enumerate(text.split("\n")):
            code = code_part(line)
            if LIMITED_API.search(code):
                return {"path": path, "line": i + 1, "text": one_line(line.strip(), 120)}
    return None


def chosen(build: list[str], skip: list[str], identifier: str) -> bool:
    return (not build or selects(build, identifier)) and not selects(skip, identifier)


def ft_skips(skip: list[str]) -> list[str]:
    """The skip patterns that leave out a cp314t build and no cp314 one."""
    return [p for p in skip if any(selects([p], i) for i in FT_IDS) and not any(selects([p], i) for i in PY314_IDS)]


def edit_words(text: str, remove: list[str], add_after: str | None, new: str | None) -> str:
    """Space-separated words in `text` with `remove` taken out (each with one separator), or `new` added after
    `add_after`, keeping the rest of the spacing. Raises Manual if `add_after` isn't one of the words."""
    parts = re.split(r"(\s+)", text)
    if add_after is not None:
        if add_after not in parts:
            raise Manual(f"`{add_after}` isn't a word of its own there")
        at = parts.index(add_after)
        return "".join(parts[: at + 1] + [" ", new] + parts[at + 1 :])
    out: list[str] = []
    drop_space = False
    for part in parts:
        if part in remove:
            if out and out[-1].isspace():
                out.pop()
            elif not out or not "".join(out).strip():
                drop_space = True  # at the start: drop the separator after it instead
            continue
        if drop_space and part.isspace():
            drop_space = False
            continue
        drop_space = drop_space and not part
        out.append(part)
    return "".join(out)


def drop_line(lines: list[str], at: int) -> None:
    """Delete line `at`, and the comment lines directly above it (up to three, nothing else between) when they're
    about free-threading: they explain the setting the line held."""
    above = at
    while above > 0 and lines[above - 1].strip().startswith("#") and at - above < 3:
        above -= 1
    block = lines[above:at]
    if block and not (above > 0 and lines[above - 1].strip().startswith("#")) and any(FT_COMMENT.search(c) for c in block):
        del lines[above : at + 1]
    else:
        del lines[at]


def toml_selection_edit(
    path: str, text: str, key: str, remove: list[str], add_after: str | None, new: str | None
) -> tuple[str, int]:
    """(the TOML text with [tool.cibuildwheel] `key` edited, 0-based line of the edit). Literal values only: a string
    of space-separated words, or an array of strings (one line, or one item per line). Raises Manual otherwise, or
    if the result doesn't load to the original with exactly that change."""
    lines = text.split("\n")
    table, found = None, None
    for i, line in enumerate(lines):
        header = re.fullmatch(r"\s*\[\s*([A-Za-z0-9_.\"' -]+?)\s*\]\s*(#.*)?", line)
        if header:
            table = header.group(1).replace('"', "").replace("'", "").replace(" ", "")
            continue
        if table == "tool.cibuildwheel" and re.match(rf"\s*{key}\s*=", line):
            found = i
            break
    if found is None:
        raise Manual(f"the {key} setting in {path} isn't a plain `{key} = ...` line under [tool.cibuildwheel]")
    old_value = tomllib.loads(text)["tool"]["cibuildwheel"][key]
    line = lines[found]
    code = code_part(line)
    value = code.split("=", 1)[1].strip()
    if isinstance(old_value, str):
        quote = value[:1]
        if quote not in ("'", '"') or value[-1:] != quote or "\\" in value or value.count(quote) != 2:
            raise Manual(f"the {key} setting in {path} isn't a simple string")
        inner = edit_words(value[1:-1], remove, add_after, new)
        expected = inner
        if not inner.strip():
            drop_line(lines, found)
            expected = None
        else:
            start = line.index(value)
            lines[found] = line[:start] + quote + inner + quote + line[start + len(value) :]
    elif isinstance(old_value, list):
        items = [w for w in old_value if isinstance(w, str)]
        if len(items) != len(old_value) or any(" " in w for w in items):
            raise Manual(f"the {key} list in {path} has items that aren't single patterns")
        if add_after is not None:
            expected = items[: items.index(add_after) + 1] + [new] + items[items.index(add_after) + 1 :]
        else:
            expected = [w for w in items if w not in remove]
        if value.startswith("[") and value.endswith("]"):  # one line
            if not expected:
                drop_line(lines, found)
                expected = None
            else:
                quote = '"' if '"' in value else "'"
                body = ", ".join(f"{quote}{w}{quote}" for w in expected)
                start = line.index(value)
                lines[found] = line[:start] + "[" + body + "]" + line[start + len(value) :]
        elif value == "[":
            end = next((j for j in range(found + 1, min(len(lines), found + 200))
                        if code_part(lines[j]).strip().startswith("]")), None)  # fmt: skip
            if end is None or not expected:
                raise Manual(f"the {key} list in {path} couldn't be edited cleanly")
            if add_after is not None:
                at = next((j for j in range(found + 1, end)
                           if re.fullmatch(rf"\s*['\"]{re.escape(add_after)}['\"]\s*,?\s*", code_part(lines[j]))), None)  # fmt: skip
                if at is None:
                    raise Manual(f"`{add_after}` in {path} doesn't have a line of its own")
                lines.insert(at + 1, lines[at].replace(add_after, new, 1))
            else:
                keep = []
                for j in range(found + 1, end):
                    item = re.fullmatch(r"\s*['\"]([^'\"]+)['\"]\s*,?\s*", code_part(lines[j]))
                    if item and item.group(1) in remove:
                        continue
                    if not item and code_part(lines[j]).strip() and not code_part(lines[j]).strip().startswith("#"):
                        raise Manual(f"the {key} list in {path} doesn't have one pattern per line")
                    keep.append(lines[j])
                lines[found + 1 : end] = keep
        else:
            raise Manual(f"the {key} list in {path} couldn't be edited cleanly")
    else:
        raise Manual(f"the {key} setting in {path} isn't a string or a list")
    new_text = "\n".join(lines)
    want = copy.deepcopy(tomllib.loads(text))
    if expected is None:
        del want["tool"]["cibuildwheel"][key]
    else:
        want["tool"]["cibuildwheel"][key] = expected
    try:
        got = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as error:
        raise Manual(f"the edited {path} doesn't parse") from error
    if got != want:
        raise Manual(f"the edited {path} doesn't load to the original with only that change")
    return new_text, found


def env_scope(job: Job, key: str) -> list[str] | None:
    """The YAML path of the env mapping that sets `key` last (step, then job, then workflow), or None."""
    steps = job.data.get("steps") if isinstance(job.data.get("steps"), list) else []
    at = next((i for i, step in enumerate(steps) if step is job.cibw_step), None)
    if at is not None and isinstance((job.cibw_step or {}).get("env"), dict) and key in job.cibw_step["env"]:
        return ["jobs", job.id, "steps", at, "env"]
    if isinstance(job.data.get("env"), dict) and key in job.data["env"]:
        return ["jobs", job.id, "env"]
    if isinstance(job.workflow.data.get("env"), dict) and key in job.workflow.data["env"]:
        return ["env"]
    return None


def yaml_node(node, path: list):
    import yaml

    for part in path:
        if isinstance(part, int):
            node = node.value[part] if isinstance(node, yaml.SequenceNode) and part < len(node.value) else None
        else:
            node = child(node, part)
        if node is None:
            return None
    return node


def yaml_selection_edit(
    workflow: Workflow, path: list, key: str, remove: list[str], add_after: str | None, new: str | None
) -> tuple[str, int]:
    """(the workflow text with env `key` at `path` edited, its 0-based line). A one-line scalar only, and the edited
    file must load to the original with exactly that value changed."""
    import yaml

    node = yaml_node(workflow.node, [*path, key])
    if not isinstance(node, yaml.ScalarNode) or node.start_mark.line != node.end_mark.line or node.style in ("|", ">"):
        raise Manual(f"{key} in {workflow.path} isn't a one-line value")
    line = workflow.lines[node.start_mark.line]
    raw = line[node.start_mark.column : node.end_mark.column]
    quote = node.style if node.style in ("'", '"') else ""
    inner = raw[1:-1] if quote else raw
    if "\\" in inner or (quote == "'" and "''" in inner) or inner != node.value:
        raise Manual(f"{key} in {workflow.path} has escapes, so it isn't edited here")
    edited = edit_words(inner, remove, add_after, new)
    lines = workflow.lines[:]
    if not edited.strip():  # nothing left: remove the setting's line
        if not re.fullmatch(rf"\s*{re.escape(key)}\s*:\s*{re.escape(raw)}\s*(#.*)?\r?", line):
            raise Manual(f"{key} in {workflow.path} would be left empty, and it doesn't have a line of its own")
        drop_line(lines, node.start_mark.line)
    else:
        lines[node.start_mark.line] = (line[: node.start_mark.column] + quote + edited + quote
                                       + line[node.end_mark.column :])  # fmt: skip
    new_text = "\n".join(lines)

    def change(data):
        target = data
        for part in path:
            target = target[part]
        if edited.strip():
            target[key] = edited
        else:
            del target[key]

    verify(workflow.text, new_text, change)
    return new_text, node.start_mark.line


FT_COMMENT = re.compile(r"(?i)free[- ]?thread|\bnogil\b|\bGIL\b|3\.1[345]t|cp3\S*t\b|t-\*|thread")


def nearby_comments(text: str, line: int) -> list[str]:
    """Comments on a line and the comment lines just above it that are about free-threading: often why a build is
    skipped."""
    lines = text.split("\n")
    out = []
    comment = lines[line][len(code_part(lines[line])) :].strip()
    if comment:
        out.append(comment)
    j = line - 1
    while j >= 0 and lines[j].strip().startswith("#") and len(out) < 4:
        out.insert(0, lines[j].strip())
        j -= 1
    return [one_line(c, 200) for c in out if FT_COMMENT.search(c)]


class FtFinding:
    """One build job's free-threaded finding: done, a diff, or Manual words."""

    def __init__(self, job: Job, kind: str, summary: str, **extra):
        self.job, self.kind, self.summary, self.extra = job, kind, summary, extra


def cibw_ft(job: Job, files: dict[str, str], repo: dict) -> FtFinding:
    """What one cibuildwheel job needs to build cp314t. Raises Manual for words."""
    where = job.where
    step = job.cibw_step or {}
    run = step.get("run") if isinstance(step.get("run"), str) else ""
    inputs = step.get("with") if isinstance(step.get("with"), dict) else {}
    if inputs.get("only") or re.search(r"--only\b", run):
        raise Manual(f"{where} builds a single identifier (`only`), which this check doesn't change")
    floor, named = cibw_floor(job)
    env, tool, notes, _ = cibw_options(files, job)
    build, skip, build_where, skip_where = selection(env, tool, job)
    enable = [w for w in words(env.get("CIBW_ENABLE")) + words(tool.get("enable"))]
    builds_314 = any(chosen(build, skip, i) for i in PY314_IDS)
    builds_ft = any(chosen(build, skip, i) for i in FT_IDS)
    package_dir = str(inputs.get("package-dir") or ".").strip("/").removeprefix("./") or "."
    limited = limited_api(files, package_dir)
    limited_words = (f"{limited['path']} line {limited['line']} declares the limited API (`{limited['text']}`) with no "
                     "Py_GIL_DISABLED check" if limited else "")  # fmt: skip
    version = f"cibuildwheel {named}" if named and named not in ("unpinned",) else "an unpinned cibuildwheel"
    if not named:
        version = "cibuildwheel (its version couldn't be read)"
    if not builds_314:
        raise Manual(f"by its build and skip settings, {where} doesn't build CPython 3.14 (build "
                     f"`{' '.join(build) or '*'}`, skip `{' '.join(skip) or '-'}`), so the 3.14 wheels come from "
                     "somewhere this check doesn't read")  # fmt: skip
    if builds_ft:
        if floor is None:
            raise Manual(f"nothing in the build or skip settings of {where} leaves cp314t out, but the cibuildwheel "
                         "version couldn't be read: 3.1.0 and later build 3.14t by default")  # fmt: skip
        if floor >= CIBW_NO_FT_ENABLE and "cpython-freethreading" in enable:
            raise Manual(f"{where} runs {version} with `cpython-freethreading` in enable, a group cibuildwheel 4.0.0 "
                         "removed (3.14t is built by default): remove it from enable")  # fmt: skip
        if floor >= CIBW_FT_DEFAULT or (floor >= CIBW_314 and {"cpython-prerelease", "cpython-freethreading"} <= set(enable)):
            if limited:
                raise Manual(f"{where} runs {version}, which builds 3.14t by default, but {limited_words} (the "
                             "free-threaded build doesn't support the limited API): turn it off for free-threaded "
                             "builds (a Py_GIL_DISABLED check), as PyO3 does for abi3")  # fmt: skip
            at = cibw_uses_line(job)
            evidence = []
            if at is not None:
                evidence.append({"text": job.workflow.lines[at].strip()[:200], "url": blob_url(repo, job.workflow.path, at + 1),
                                 "path": job.workflow.path, "line": at + 1})  # fmt: skip
            return FtFinding(job, "done", f"already on {repo['default_branch']}: {where} runs {version}, which builds "
                             "3.14t by default, and its build and skip settings leave cp314t in; the latest PyPI "
                             "release doesn't have a cp314t wheel", evidence=evidence, version=named, notes=notes)  # fmt: skip
        if floor >= CIBW_314:
            raise Manual(f"{where} runs {version}, which builds 3.14t only with `enable = [\"cpython-prerelease\", "
                         "\"cpython-freethreading\"]`: update it to 3.1.0 or later, the first release that builds "
                         "3.14t by default")  # fmt: skip
        raise Manual(f"{where} runs {version}, older than 3.0.0, the first release with CPython 3.14: update it to "
                     "3.1.0 or later, the first that builds 3.14t by default (the 3.14 wheels on PyPI must come "
                     "from somewhere else)")  # fmt: skip
    # cp314 is built and cp314t isn't: the selection leaves it out.
    patterns = ft_skips(skip)
    add_after = new = None
    if patterns and not (build and not any(selects(build, i) for i in FT_IDS)):
        what, words_needed = skip_where, f"remove `{' '.join(patterns)}` from the cibuildwheel skip setting"
    elif build and "cp314-*" in build and not patterns and build_where != "matrix":
        what, add_after, new = build_where, "cp314-*", "cp314t-*"
        words_needed = "add `cp314t-*` next to `cp314-*` in the cibuildwheel build setting"
    else:
        raise Manual(f"the build selection of {where} (build `{' '.join(build) or '*'}`, skip "
                     f"`{' '.join(skip) or '-'}`) leaves out every cp314t build: it must allow `cp314t-*`")  # fmt: skip
    if limited:
        raise Manual(f"{limited_words}, and the free-threaded build doesn't support the limited API: turn it off for "
                     f"free-threaded builds (a Py_GIL_DISABLED check), as PyO3 does for abi3, then {words_needed}")  # fmt: skip
    if floor is not None and floor < CIBW_FT_DEFAULT:
        raise Manual(f"{words_needed}, and update cibuildwheel from {named} to 3.1.0 or later, the first release that "
                     "builds 3.14t by default")  # fmt: skip
    if floor is None:
        notes.append("the cibuildwheel version couldn't be read: 3.1.0 and later build 3.14t by default")
    if what.startswith("CIBW_"):
        scope = env_scope(job, what)
        if scope is None:
            raise Manual(f"{words_needed} (in {where})")
        path, old_text = job.workflow.path, job.workflow.text
        try:
            new_text, line = yaml_selection_edit(job.workflow, scope, what, patterns, add_after, new)
        except Manual as why:
            raise Manual(f"{words_needed} ({path}; no diff: {why})") from why
    else:
        inputs_dir = str(inputs.get("package-dir") or ".").strip("/").removeprefix("./") or "."
        config_file = inputs.get("config-file") or env.get("CIBW_CONFIG_FILE")
        sources = []
        if isinstance(config_file, str) and config_file.strip():
            sources.append(config_file.replace("{package}", inputs_dir).strip("/").removeprefix("./"))
        sources.append("pyproject.toml" if inputs_dir == "." else f"{inputs_dir}/pyproject.toml")
        path = next((s for s in sources if s in files and what in
                     ((tomllib.loads(files[s]).get("tool") or {}).get("cibuildwheel") or {})), None)  # fmt: skip
        if path is None:
            raise Manual(f"{words_needed} (in {where})")
        old_text = files[path]
        if BAD_BREAKS.search(old_text):
            raise Manual(f"{words_needed} ({path} has unusual line breaks, so no diff)")
        try:
            new_text, line = toml_selection_edit(path, old_text, what, patterns, add_after, new)
        except Manual as why:
            raise Manual(f"{words_needed} ({path}; no diff: {why})") from why
    for comment in nearby_comments(old_text, line):
        notes.append(f"a comment there says `{comment}`: check why first")
    diff = unified(path, old_text, new_text)
    if len(diff.encode()) > MAX_DIFF_BYTES:
        raise Manual("the diff came out too large to be the small change it should be")
    return FtFinding(job, "diff", f"{words_needed} ({path}); {version} then builds 3.14t by default"
                     if floor is not None else f"{words_needed} ({path})", diff=diff, path=path,
                     notes=notes, version=named)  # fmt: skip


def pyo3_dependency(files: dict[str, str], subdir: str) -> tuple[tuple[int, int] | None, str, str, list[str]]:
    """(PyO3's minor version, as written, the Cargo.toml it's in, its abi3 features) from the Cargo.toml files read:
    the package's directory first, then any a workflow or pyproject names, then the root (for workspace = true)."""
    paths = [p for p in files if p == "Cargo.toml" or p.endswith("/Cargo.toml")]
    order = sorted(paths, key=lambda p: (p != f"{subdir}/Cargo.toml", p == "Cargo.toml", p))
    root = {}
    if "Cargo.toml" in files:
        try:
            root = tomllib.loads(files["Cargo.toml"])
        except tomllib.TOMLDecodeError:
            root = {}
    for path in order:
        try:
            data = tomllib.loads(files[path])
        except tomllib.TOMLDecodeError:
            continue
        dep = (data.get("dependencies") or {}).get("pyo3")
        if dep is None:
            continue
        features = []
        if isinstance(dep, dict) and dep.get("workspace") is True:
            features += [f for f in dep.get("features") or [] if isinstance(f, str)]
            dep = ((root.get("workspace") or {}).get("dependencies") or {}).get("pyo3")
        if isinstance(dep, dict):
            features += [f for f in dep.get("features") or [] if isinstance(f, str)]
            dep = dep.get("version")
        if not isinstance(dep, str):
            return None, "", path, []
        match = re.search(r"(\d+)\.(\d+)", dep)
        return ((int(match.group(1)), int(match.group(2))) if match else None), dep.strip()[:40], path, \
            [f for f in features if f.startswith("abi3")]
    return None, "", "", []


def is_linux_job(job: Job) -> bool:
    runners = job.runners()
    return bool(runners) and all(LINUX_RUNNER.search(str(r)) for r in runners)


def maturin_ft(job: Job, files: dict[str, str], repo: dict, subdir: str) -> FtFinding:
    """What one maturin-action job needs to build cp314t. Raises Manual for words."""
    where = job.where
    minor, written, cargo, abi3 = pyo3_dependency(files, subdir)
    inputs = (job.cibw_step or {}).get("with") if isinstance((job.cibw_step or {}).get("with"), dict) else {}
    args = inputs.get("args") if isinstance(inputs.get("args"), str) else ""
    notes = []
    if not cargo:
        raise Manual(f"{where} builds with maturin, but no pyo3 dependency was found in the Cargo.toml files read, so "
                     "this check gives no instruction")  # fmt: skip
    if minor is None:
        raise Manual(f"PyO3's version in {cargo} couldn't be read")
    if minor < PYO3_314:
        why = "free-threaded builds need PyO3 0.23 or later, and Python 3.14 needs 0.25 or later"
        raise Manual(f"PyO3 is {written} ({cargo}): {why}, so update it to 0.25 or later first, then add a 3.14t "
                     "interpreter to the maturin build")  # fmt: skip
    if abi3:
        raise Manual(f"PyO3's `{abi3[0]}` feature ({cargo}) builds one abi3 wheel, which free-threaded Python can't "
                     "use; PyO3 ignores the abi3 setting (with a warning) when it builds for a free-threaded "
                     "interpreter, so a separate 3.14t build gives a cp314t wheel next to it")  # fmt: skip
    if minor < PYO3_SAFE_DEFAULT:
        notes.append(f"PyO3 {written} assumes a module needs the GIL unless it says `#[pymodule(gil_used = false)]` "
                     "(the default changed in 0.28): without that, importing it turns the GIL back on")  # fmt: skip
    if EXPR.search(args):
        raise Manual(f"maturin-action's args in {where} use a workflow expression (`{one_line(args, 80)}`), so "
                     "this check can't read which interpreters it builds for")  # fmt: skip
    linux = is_linux_job(job)
    if FT_INTERPRETER.search(args) or (linux and "--find-interpreter" in args):
        why = ("its args name 3.14t" if FT_INTERPRETER.search(args)
               else "it passes --find-interpreter on Linux, where maturin-action finds 3.14t")  # fmt: skip
        return FtFinding(job, "done", f"already on {repo['default_branch']}: {where} builds with maturin-action, "
                         f"{why}, and PyO3 is {written}; the latest PyPI release doesn't have a cp314t wheel",
                         evidence=[], notes=notes, version=None)  # fmt: skip
    if "--find-interpreter" in args:
        raise Manual(f"{where} passes --find-interpreter off Linux, where maturin-action finds only the interpreters "
                     "installed: install 3.14t with actions/setup-python there (maturin-action's README)")  # fmt: skip
    interpreters = re.search(r"(?:^|\s)(?:-i|--interpreter)[ =]((?:[\w./]+(?:\s+|$))+)", args)
    listed = interpreters.group(1).split() if interpreters else []
    if not listed:
        raise Manual(f"{where} names no interpreters (-i) and no --find-interpreter, so it builds for the one Python "
                     "on its runner: add `-i python3.14t` to maturin-action's args, or --find-interpreter")  # fmt: skip
    near = next((w for w in listed if PY314_INTERPRETER.fullmatch(w)), None)
    if not linux or near is None or near not in args.split():
        raise Manual(f"add 3.14t to the interpreters maturin-action builds in {where} (`-i {' '.join(listed)}`)"
                     + ("" if linux else ", and install it with actions/setup-python on non-Linux runners"))
    new = near + "t"
    step_index = next(i for i, s in enumerate(job.data["steps"]) if s is job.cibw_step)
    new_text, line = yaml_selection_edit(job.workflow, ["jobs", job.id, "steps", step_index, "with"], "args", [],
                                         near, new)  # fmt: skip
    notes.append("maturin-action finds the 3.14t interpreter itself on Linux (manylinux images include it)")
    return FtFinding(job, "diff", f"add `{new}` after `{near}` in maturin-action's args in {where}",
                     diff=unified(job.workflow.path, job.workflow.text, new_text), path=job.workflow.path,
                     notes=notes, version=None)  # fmt: skip


OTHER_VERSION = re.compile(r"(?<![\w.])(3\.1[35]t?|cp31[35]t?)(?![\w.])", re.IGNORECASE)
V314 = re.compile(r"(?<![\w.])(3\.14t?|cp314t?)(?![\w.])", re.IGNORECASE)
BUILD_NAMES = ("pyproject.toml", "cibuildwheel.toml", "setup.py", "setup.cfg", "Cargo.toml", "CMakeLists.txt",
               "meson.build")  # fmt: skip


def wheel_build_files(jobs: list[Job], builders: list[Job], workflows: list[Workflow], files: dict[str, str],
                      subdir: str) -> set[str]:  # fmt: skip
    """The files the wheel build uses: the workflows of the jobs that build wheels (cibuildwheel, maturin-action, or
    a custom job wheel_like() finds), the scripts those jobs' steps name, the cibuildwheel config
    files the workflows name, and the package's build files (pyproject.toml, setup.py, setup.cfg, cibuildwheel.toml,
    Cargo.toml, CMakeLists.txt, meson.build) at the root, in its directory and in any cibuildwheel package-dir."""
    wheel_jobs = builders + [j for j in jobs if wheel_like(j) and j not in builders]
    out = {j.workflow.path for j in wheel_jobs}
    for job in wheel_jobs:
        runs = " ".join(str(step.get("run")) for step in job.steps if isinstance(step.get("run"), str))
        out |= {path.removeprefix("./") for path in SCRIPT_PATH.findall(runs)}
    folders = {".", subdir, *package_dirs(files)}
    out |= {(name if folder == "." else f"{folder}/{name}") for folder in folders for name in BUILD_NAMES}
    return out | set(extra_paths([w.text for w in workflows]))


# A file a pull request adds or changes also counts when it sits in a workflow, ci, tools, scripts or packaging folder
# and its path names wheels or the platform: Windows and ARM64 together, or free-threading (free-thread, ft, 314t,
# nogil). The new workflow or build script a pull request adds is one this check couldn't read on the default branch.
PATH_PLACES = ("ci", "tools", "scripts", ".github", "packaging")
PATH_NAMES = {
    "win_arm64": re.compile(r"(?i)wheel|(?=.*(arm64|aarch64))(?=.*(?<![a-z])win(dows)?(?=[^a-z]|arm|$))"),
    "freethreaded": re.compile(r"(?i)wheel|free-?thread|(?<![a-z0-9])ft(?![a-z])|314t|nogil"),
}


def names_the_build(path: str, target: str) -> bool:
    """Whether a changed file's path names wheels or the platform, in a workflow or a build script's folder."""
    return path.split("/", 1)[0] in PATH_PLACES and bool(PATH_NAMES[target].search(path))


def pr_relevance(record: dict, wheel_files: set[str], target: str = "win_arm64") -> None:
    """Which open pull requests count for "open PR upstream": not a bot's, not a draft, about the platform (Windows on
    ARM: found by a title search; free-threaded: its title is about free-threading for 3.14), and it changes a file
    the wheel build uses (wheel_build_files()). The others are listed, with a note saying why they don't count."""
    for r in record["related"]:
        files = r.pop("files", None)
        if r.get("kind") == "pull request" and r.get("state") == "open":
            why = None
            if r.get("bot"):
                why = "a bot's sync"
            elif r.get("draft"):
                why = "it's a draft"
            elif target == "freethreaded" and not FT_TEXT.search(str(r.get("title") or "")):
                why = "only its description mentions free-threading"
            elif target == "freethreaded" and OTHER_VERSION.search(str(r.get("title") or "")) and not V314.search(
                str(r.get("title") or "")
            ):
                why = "its title is about another Python version (3.13 or 3.15), not 3.14"
            elif not (isinstance(files, list) and any(f in wheel_files or names_the_build(f, target) for f in files)):
                why = ("it changes none of the files this check found the wheel build using (the workflows of "
                       "the jobs that build wheels, the scripts they run, the build configuration), and no file in "
                       "a workflow, ci, tools, scripts or packaging folder whose path names wheels or the platform")
            r["relevant"] = why is None
            if why:
                record["notes"].append(f"open pull request #{r.get('number')} isn't counted: {why}")
        r.pop("bot", None)


def _analyze_repo_ft(bundle: dict, record: dict, repo: dict) -> dict:
    """analyze_bundle() for free-threaded 3.14, for a readable, unarchived repo."""
    files: dict[str, str] = bundle.get("files") or {}
    subdir = repo.get("subdir") or "."
    workflows = []
    for path in sorted(files):
        if not path.startswith(".github/workflows/"):
            continue
        if subdir != "." and not mentions_package(files[path], subdir, bundle["name"]):
            continue
        try:
            workflows.append(Workflow(path, files[path]))
        except ValueError as error:
            record["notes"].append(f"{path} couldn't be read: {error}")
    jobs = find_jobs(workflows)

    def sdist_only(job: Job) -> bool:
        inputs = (job.cibw_step or {}).get("with") if isinstance((job.cibw_step or {}).get("with"), dict) else {}
        return job.builder == "maturin" and str(inputs.get("command") or "").strip() == "sdist"

    def runs_cibuildwheel(job: Job) -> bool:
        """A run step counts only if a line that isn't a comment runs cibuildwheel (not just installs it)."""
        if job.builder != "cibuildwheel" or not isinstance((job.cibw_step or {}).get("run"), str):
            return True
        lines = [code_part(line) for step in job.steps if isinstance(step.get("run"), str)
                 for line in step["run"].splitlines()]  # fmt: skip
        return any(CIBW_RUN.search(line) and not re.search(r"\b(pip3?|pipx|uv)\b[^\n]*\binstall\b", line)
                   for line in lines)  # fmt: skip

    builders = [j for j in jobs if j.builder and not sdist_only(j) and runs_cibuildwheel(j)]
    record["_wheel_files"] = wheel_build_files(jobs, builders, workflows, files, subdir)
    if subdir != "." and not workflows:
        return {**record, "change": "custom", "builder": "custom",
                "summary": f"custom build: no workflow in {repo['full_name']} names {subdir}, so its wheels are built "
                           "by scripts or CI outside GitHub Actions"}  # fmt: skip
    if not builders:
        record["builder"] = "custom"
        # Named only when the workflow that calls it publishes to PyPI (twine, pypa/gh-action-pypi-publish, uv or
        # maturin publish): otherwise it's a guess.
        reusable = sorted({j.data["uses"] for j in jobs if isinstance(j.data.get("uses"), str) and wheel_like(j)
                           and not j.data["uses"].startswith("./") and j.workflow.publishes})  # fmt: skip
        if not workflows:
            summary = "custom build: no GitHub Actions workflows, so the wheels are built elsewhere"
        elif reusable:
            summary = (f"custom build: no job here runs cibuildwheel or maturin-action itself; the workflow that "
                       f"publishes to PyPI calls the reusable workflow `{one_line(reusable[0], 120)}`, which this check "
                       "doesn't read")  # fmt: skip
        else:
            summary = ("custom build: no job in these GitHub Actions workflows runs cibuildwheel or maturin-action, so "
                       "the wheels are built another way")  # fmt: skip
        return {**record, "change": "custom", "summary": summary}
    release = [j for j in builders if j.workflow.publishes] or builders
    main = [j for j in release if not FT_SECONDARY.search(f"{j.id} {j.workflow.path}")] or release
    record["builder"] = "cibuildwheel" if any(j.builder == "cibuildwheel" for j in main) else "maturin"
    findings, manual = [], []
    for job in main:
        if BAD_BREAKS.search(job.workflow.text):
            manual.append((job, f"{job.workflow.path} has unusual line breaks, so no diff"))
            continue
        try:
            if job.builder == "cibuildwheel":
                findings.append(cibw_ft(job, files, repo))
            else:
                findings.append(maturin_ft(job, files, repo, subdir))
        except Manual as why:
            manual.append((job, str(why)))
    done = [f for f in findings if f.kind == "done"]
    if done:
        first = done[0]
        record.update({"workflow": first.job.workflow.path, "workflow_url": blob_url(repo, first.job.workflow.path),
                       "job": first.job.id, "builder": first.job.builder,
                       "builder_version": first.extra.get("version")})  # fmt: skip
        record["notes"] += first.extra.get("notes") or []
        if manual:
            record["notes"].append("other jobs: " + "; ".join(m for _, m in manual[:3]))
        return {**record, "change": "done-upstream", "summary": first.summary, "evidence": first.extra["evidence"]}
    diffs = {f.extra["diff"]: f for f in findings if f.kind == "diff"}
    if len(diffs) == 1 and not manual:
        first = next(iter(diffs.values()))
        record.update({"workflow": first.extra["path"], "workflow_url": blob_url(repo, first.extra["path"]),
                       "job": first.job.id if len(main) == 1 else None, "builder": first.job.builder,
                       "builder_version": first.extra.get("version")})  # fmt: skip
        record["notes"] += first.extra.get("notes") or []
        if len(main) > 1:
            record["notes"].append("the change applies to every wheel job: " + "; ".join(j.where for j in main[:4]))
        return {**record, "change": "diff", "summary": first.summary, "diff": first.extra["diff"]}
    if len(main) == 1 or (manual and len({m for _, m in manual}) == 1 and not findings):
        job, text = manual[0] if manual else (main[0], "")
        record.update({"workflow": job.workflow.path, "workflow_url": blob_url(repo, job.workflow.path), "job": job.id,
                       "builder": job.builder, "builder_version": job_cibw_version(job) if job.builder == "cibuildwheel" else None})  # fmt: skip
        return {**record, "change": "manual", "summary": text[:1000]}
    parts = [m for _, m in manual] + [f"{f.job.where}: {f.summary}" for f in findings]
    return {**record, "change": "manual",
            "summary": ("several jobs build wheels and need different changes: " + "; ".join(parts[:3]))[:1000]}  # fmt: skip


# -- check (standard library) ------------------------------------------------------------------------------------


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _opt(value: object, kind) -> bool:
    return value is None or isinstance(value, kind)


def check(data: object) -> list[str]:
    """What's wrong with an upstream-fixes file's shape ([] when nothing is)."""
    if not isinstance(data, dict):
        return ["not a JSON object"]
    problems = []
    if data.get("schema") != SCHEMA:
        problems.append(f"schema {data.get('schema')!r}, expected {SCHEMA}")
    target = data.get("target", "win_arm64")
    if target not in TARGET_STATUSES or (target == "win_arm64" and "target" in data):
        problems.append(f"unknown target {str(target)[:40]!r}")
        target = "win_arm64"
    statuses = TARGET_STATUSES[target]
    for field in ("generated", "method"):
        if not isinstance(data.get(field), str):
            problems.append(f"{field} isn't a string")
    if not _is_int(data.get("top")) or not _is_int(data.get("candidates")):
        problems.append("top or candidates isn't a count")
    packages = data.get("packages")
    if not isinstance(packages, list):
        return problems + ["packages isn't a list"]
    names = set()
    for i, p in enumerate(packages):
        where = f"packages[{i}]"
        if not isinstance(p, dict):
            problems.append(f"{where} isn't an object")
            continue
        if not isinstance(p.get("name"), str) or not SAFE_NAME.fullmatch(p["name"]) or p["name"] in names:
            problems.append(f"{where} has a bad or repeated name")
        names.add(p.get("name"))
        if not _is_int(p.get("rank")) or not isinstance(p.get("version"), str):
            problems.append(f"{where} has no rank or version")
        if p.get("change") not in CHANGES or p.get("status") not in statuses:
            problems.append(f"{where} has an unknown change or status")
        if not _opt(p.get("repo"), str) or (p.get("repo") and not FULL_NAME.fullmatch(p["repo"])):
            problems.append(f"{where} has a bad repo")
        if not _opt(p.get("sha"), str) or (p.get("sha") and not SHA.fullmatch(p["sha"])):
            problems.append(f"{where} has a bad sha")
        if p.get("builder") not in (None, *BUILDERS):
            problems.append(f"{where} has an unknown builder")
        if not isinstance(p.get("summary"), str) or len(p["summary"]) > 2000:
            problems.append(f"{where} has no summary")
        diff = p.get("diff")
        if (diff is None) != (p.get("change") != "diff"):
            problems.append(f'{where}: a diff must come with change "diff" and only then')
        if diff is not None and (not isinstance(diff, str) or len(diff.encode()) > MAX_DIFF_BYTES
                                 or not diff.startswith("--- a/")):  # fmt: skip
            problems.append(f"{where} has a bad diff")
        for field in ("repo_url", "workflow_url"):
            if p.get(field) is not None and (not isinstance(p[field], str) or not SAFE_LINK.fullmatch(p[field])):
                problems.append(f"{where}.{field} isn't a GitHub link")
        for field in ("notes", "evidence", "related"):
            if not isinstance(p.get(field), list):
                problems.append(f"{where}.{field} isn't a list")
        for field, text in (("evidence", "text"), ("related", "title")):
            for item in p.get(field) if isinstance(p.get(field), list) else []:
                if not isinstance(item, dict) or not isinstance(item.get("url"), str):
                    problems.append(f"{where}.{field} has an item without a link")
                elif not SAFE_LINK.fullmatch(item["url"]):
                    problems.append(f"{where}.{field} has a link that isn't a GitHub, PyPI or PyTorch index link")
                elif field == "related" and not isinstance(item.get("relevant", False), bool):
                    problems.append(f"{where}.related has an item whose relevant isn't true or false")
                elif not isinstance(item.get(text), str) or len(item[text]) > 500:
                    problems.append(
                        f"{where}.{field} has an item whose {text} isn't a string of at most 500 characters"
                    )
        if isinstance(p.get("summary"), str) and "\n" in p["summary"]:
            problems.append(f"{where}.summary isn't one line")
        if not all(isinstance(n, str) for n in p.get("notes") or []):
            problems.append(f"{where}.notes has an item that isn't a string")
        if not isinstance(p.get("lab"), dict):
            problems.append(f"{where}.lab isn't an object")
    return problems


def check_against(data: dict, committed: object) -> list[str]:
    """Why a new file (which passed check()) is implausible next to the committed one. A committed file that can't be
    read doesn't stop the first commit, but one that reads and has many more checked packages does."""
    problems = []
    packages = data["packages"]
    unchecked = sum(p["change"] == "not-checked" for p in packages)
    if packages and unchecked > MAX_FAILED * len(packages):
        problems.append(f"{unchecked} of {len(packages)} packages weren't checked")
    if isinstance(committed, dict) and not check(committed) and committed.get("target") != data.get("target"):
        problems.append("the committed file is for another target")
    elif isinstance(committed, dict) and not check(committed):
        old = committed["packages"]
        if len(packages) < 0.9 * len(old):
            problems.append(f"{len(packages)} packages, under 90% of the committed {len(old)}")
        old_repos = sum(p["repo"] is not None for p in old)
        new_repos = sum(p["repo"] is not None for p in packages)
        if new_repos < 0.8 * old_repos:
            problems.append(f"{new_repos} packages with a repo, under 80% of the committed {old_repos}")
    return problems


def read_json(path: Path) -> object:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def check_file(path: Path, committed: Path | None = None, target: str = "win_arm64") -> int:
    data = read_json(path)
    if data is None:
        print(f"build_upstream_fixes: {path} isn't a regular JSON file of at most {MAX_BYTES:,} bytes", file=sys.stderr)
        return 1
    problems = check(data)
    if not problems and data.get("target", "win_arm64") != target:
        problems = [f"it's the {data.get('target', 'win_arm64')} file, not the {target} one"]
    if not problems:
        problems = check_against(data, read_json(committed) if committed is not None else None)
    for problem in problems[:30]:
        print(f"build_upstream_fixes: {path}: {problem}", file=sys.stderr)
    return 1 if problems else 0


def main(argv: list[str]) -> int:
    usage = ("usage: build_upstream_fixes.py [--target win_arm64|freethreaded] fetch TIMELINE CACHE | "
             "analyze TIMELINE BUILDS COVERAGE CACHE OUT | check FILE [--against COMMITTED]")  # fmt: skip
    argv = list(argv)
    target = "win_arm64"
    if argv[:1] == ["--target"] and len(argv) >= 2:
        target, argv = argv[1], argv[2:]
    if target not in TARGET_STATUSES:
        print(usage, file=sys.stderr)
        return 2
    if argv[:1] == ["fetch"] and len(argv) == 3:
        return fetch(Path(argv[1]), Path(argv[2]), target=target)
    if argv[:1] == ["analyze"] and len(argv) == 6:
        data = analyze(Path(argv[1]), Path(argv[2]), Path(argv[3]), Path(argv[4]), Path(argv[5]), target=target)
        names = TARGET_STATUSES[target]
        print("build_upstream_fixes: " + ", ".join(f"{names[k]} {v}" for k, v in data["counts"].items() if v))
        return 0
    if argv[:1] == ["check"] and len(argv) == 2:
        return check_file(Path(argv[1]), target=target)
    if argv[:1] == ["check"] and len(argv) == 4 and argv[2] == "--against":
        return check_file(Path(argv[1]), Path(argv[3]), target)
    print(usage, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
