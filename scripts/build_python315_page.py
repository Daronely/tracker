"""Publish the Python 3.15 projects page from data/python-3.15-projects.json: for the most-starred Python projects on
GitHub, whether uv can install each one from prebuilt wheels on Python 3.15, as it can on Python 3.13, and if not,
which package stops it and whether a release with the wheel is already out.

    python3 scripts/build_python315_page.py data/python-3.15-projects.json _site [data/coverage.json]

Writes <site>/python-3.15/index.html, and a page of its own for each project (<site>/python-3.15/p/OWNER/NAME/, its
row's status and blockers, to share), and adds them to <site>/sitemap.xml, so run it after build_pages.py, which writes
the sitemap. With data/coverage.json, each project's card and share text name its most downloaded blockers first.
Plain HTML, no JavaScript, under the site's usual CSP; every value from the file is escaped. The file is
a dated snapshot, checked by hand (see "How this was checked" on the page): nothing here fetches or reruns it. A file
that fails check() stops with an error, so the publish step can warn and leave the page out.
"""

from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path
from urllib.parse import quote, urlencode

if __package__:  # imported as scripts.build_python315_page (the tests)
    from . import build_campaigns, build_pages, build_platform_pages, card_text
else:
    import build_campaigns
    import build_pages
    import build_platform_pages
    import card_text

BASE = build_pages.BASE_URL
URL = f"{BASE}python-3.15/"
ROOT = "../"
TITLE = "Popular Python projects on Python 3.15"
TARGETS = ("linux-x86_64", "macos-arm64", "win-amd64")
REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
SHA = re.compile(r"[0-9a-f]{40}")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}")
VERSION = re.compile(r"[0-9][0-9A-Za-z.+!-]{0,60}")
WHY = {
    "not_wheels_before": "doesn't install from wheels alone on Python 3.13 or 3.14 either",
    "lockfile": "installs from a committed lockfile",
    "not_software": "a list, book, course or data, not software to install",
    "no_input": "no dependency file at the root that this check reads",
}
# The upstream issues behind the waiting packages, data/python-3.15-upstream.json (#314): a package name to
# {upstream, url, state, checked} — where the Python 3.15 wheel work is happening, linked from the page. Empty when
# the file wasn't loaded, so a page builds exactly as before without it (the tests build from small hand-made data).
UPSTREAM: dict[str, dict] = {}
# An entry's upstream (OWNER/NAME#N) and url, which must be that issue or pull request on GitHub and nothing else.
UPSTREAM_NAME = re.compile(rf"({REPO.pattern})#([1-9][0-9]{{0,9}})")
UPSTREAM_URL = re.compile(rf"https://github\.com/({REPO.pattern})/(issues|pull)/([1-9][0-9]{{0,9}})")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")  # fmt: skip
CHECK = build_platform_pages.check_box(ROOT, "py=3.15", "Python 3.15", "uvx wheelgap requirements.txt -p 3.15")
SHORT = {"linux-x86_64": "Linux", "macos-arm64": "macOS", "win-amd64": "Windows"}  # on the cards and in the posts


def safe_repo(repo: object) -> bool:
    """OWNER/NAME as the project pages' folders and links use it: REPO, and neither part "." or ".." (GitHub allows
    neither), so a page can only ever be written inside python-3.15/p/."""
    return isinstance(repo, str) and bool(REPO.fullmatch(repo)) and not {".", ".."} & set(repo.split("/"))


def check(data: object) -> list[str]:
    """What's wrong with the file's shape, or [] if the page can be built from it."""
    problems: list[str] = []
    if not isinstance(data, dict):
        return ["not a JSON object"]
    for key in ("generated", "python_released"):
        if not (isinstance(data.get(key), str) and DATE.fullmatch(data[key])):
            problems.append(f"{key} isn't a YYYY-MM-DD date")
    if not (
        isinstance(data.get("baselines"), list)
        and data["baselines"]
        and all(isinstance(v, str) and VERSION.fullmatch(v) for v in data["baselines"])
    ):
        problems.append("baselines isn't a list of versions")
    for key in ("python", "uv", "wheelgap", "glibc", "macos"):
        if not (isinstance(data.get(key), str) and VERSION.fullmatch(data[key])):
            problems.append(f"{key} isn't a version")
    if data.get("targets") != list(TARGETS):
        problems.append(f"targets isn't {list(TARGETS)}")
    for key in ("candidates", "candidates_python", "candidates_other"):
        if not (isinstance(data.get(key), int) and data[key] >= 0):
            problems.append(f"{key} isn't a count")
    projects = data.get("projects")
    if not (isinstance(projects, list) and projects):
        return problems + ["projects isn't a non-empty list"]
    for i, p in enumerate(projects):
        where = f"projects[{i}]"
        if not isinstance(p, dict):
            problems.append(f"{where} isn't an object")
            continue
        if not safe_repo(p.get("repo")):
            problems.append(f"{where}.repo isn't OWNER/NAME")
        if not (isinstance(p.get("sha"), str) and SHA.fullmatch(p["sha"])):
            problems.append(f"{where}.sha isn't a commit")
        if not (isinstance(p.get("stars"), int) and p["stars"] >= 0):
            problems.append(f"{where}.stars isn't a count")
        if not (isinstance(p.get("name"), str) and 0 < len(p["name"]) <= 100):
            problems.append(f"{where}.name isn't a short string")
        if "downloads_last_month" in p and not (
            isinstance(p["downloads_last_month"], int) and p["downloads_last_month"] >= 0
        ):
            problems.append(f"{where}.downloads_last_month isn't a count")
        if not (isinstance(p.get("install"), str) and 0 < len(p["install"]) <= 200):
            problems.append(f"{where}.install isn't a short string")
        py = p.get("py315")
        # Per target: true (wheels on 3.15), false (wheels on an earlier Python, not on 3.15) or null (no wheels-only
        # install there on the earlier Pythons either, so not counted on that target).
        if not (
            isinstance(py, dict)
            and set(py) == set(TARGETS)
            and all(v is None or isinstance(v, bool) for v in py.values())
            and any(v is not None for v in py.values())
        ):
            problems.append(f"{where}.py315 isn't a true, false or null per target, with at least one counted")
            continue
        gap = p.get("with_gap_wheels")
        if gap is not None and not (isinstance(gap, list) and gap and set(gap) <= {t for t, ok in py.items() if ok is False}):
            problems.append(f"{where}.with_gap_wheels isn't a list of targets that fail")
        if "resolved" in p and not isinstance(p["resolved"], bool):
            problems.append(f"{where}.resolved isn't true or false")
        blockers = p.get("blockers")
        if not isinstance(blockers, list):
            problems.append(f"{where}.blockers isn't a list")
            continue
        if (False in py.values()) != bool(blockers):
            problems.append(f"{where} must have blockers if and only if a target fails")
        failing = {t for t, ok in py.items() if ok is False}
        for j, b in enumerate(blockers):
            at = f"{where}.blockers[{j}]"
            if not isinstance(b, dict):
                problems.append(f"{at} isn't an object")
                continue
            if not (isinstance(b.get("package"), str) and NAME.fullmatch(b["package"])):
                problems.append(f"{at}.package isn't a package name")
            for key in ("version", "fixed_in"):
                value = b.get(key)
                if not (value is None or (isinstance(value, str) and VERSION.fullmatch(value))):
                    problems.append(f"{at}.{key} isn't a version or null")
            if b.get("version") is None:
                problems.append(f"{at}.version is missing")
            if not (b.get("has_sdist") is None or isinstance(b.get("has_sdist"), bool)):
                problems.append(f"{at}.has_sdist isn't true, false or null")
            targets = b.get("targets")
            if not (isinstance(targets, list) and targets and set(targets) <= failing):
                problems.append(f"{at}.targets isn't a list of the targets that fail")
            if "requires_python" in b and not (isinstance(b["requires_python"], str) and 0 < len(b["requires_python"]) <= 100):
                problems.append(f"{at}.requires_python isn't a short string")
            if "note" in b and not (isinstance(b["note"], str) and len(b["note"]) <= 300):
                problems.append(f"{at}.note isn't a short string")
        named = {t for b in blockers if isinstance(b, dict) and isinstance(b.get("targets"), list) for t in b["targets"]}
        if failing - named:
            problems.append(f"{where}: no blocker named for {', '.join(sorted(failing - named))}")
    # GitHub's names ignore case, and so may the disk the project pages are written to.
    if len({str(p.get("repo")).lower() for p in projects if isinstance(p, dict)}) != len(projects):
        problems.append("a project is listed twice")
    left = data.get("not_counted")
    if not isinstance(left, list):
        problems.append("not_counted isn't a list")
    else:
        for i, n in enumerate(left):
            if not (
                isinstance(n, dict)
                and safe_repo(n.get("repo"))
                and isinstance(n.get("stars"), int)
                and n.get("why") in WHY
            ):
                problems.append(f"not_counted[{i}] isn't a repo, stars and a known reason")
    return problems


def load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        sys.exit(f"build_python315_page: {path}: {error}")
    if problems := check(data):
        sys.exit(f"build_python315_page: {path}: " + "; ".join(problems[:5]))
    return data


def check_upstream(data: object) -> list[str]:
    """What's wrong with data/python-3.15-upstream.json's shape, or [] if the page can link its packages."""
    problems: list[str] = []
    if not isinstance(data, dict):
        return ["not a JSON object"]
    if data.get("schema") != 1:
        problems.append("schema isn't 1")
    if not (isinstance(data.get("generated"), str) and DATE.fullmatch(data["generated"])):
        problems.append("generated isn't a YYYY-MM-DD date")
    packages = data.get("packages")
    if not isinstance(packages, dict):
        return problems + ["packages isn't an object"]
    for name, entry in packages.items():
        at = f"packages[{name}]"
        if not NAME.fullmatch(name or ""):
            problems.append(f"{at} isn't a package name")
            continue
        if not isinstance(entry, dict):
            problems.append(f"{at} isn't an object")
            continue
        upstream, url = entry.get("upstream"), entry.get("url")
        if not (isinstance(upstream, str) and (named := UPSTREAM_NAME.fullmatch(upstream)) and safe_repo(named[1])):
            problems.append(f"{at}.upstream isn't an OWNER/NAME#number")
        elif not (isinstance(url, str) and (linked := UPSTREAM_URL.fullmatch(url))):
            problems.append(f"{at}.url isn't https://github.com/OWNER/NAME/issues/N or .../pull/N")
        elif (linked[1].lower(), linked[3]) != (named[1].lower(), named[2]):
            problems.append(f"{at}.url isn't the issue or pull request upstream names")
        if entry.get("state") not in ("open", "closed"):
            problems.append(f"{at}.state isn't open or closed")
        if not (isinstance(entry.get("checked"), str) and DATE.fullmatch(entry["checked"])):
            problems.append(f"{at}.checked isn't a YYYY-MM-DD date")
        if "note" in entry and not (isinstance(entry["note"], str) and len(entry["note"]) <= 200):
            problems.append(f"{at}.note isn't a short string")
    none_found = data.get("none_found")
    if not (isinstance(none_found, list) and all(isinstance(n, str) and NAME.fullmatch(n) for n in none_found)):
        problems.append("none_found isn't a list of package names")
    return problems


def load_upstream(path: Path) -> dict[str, dict]:
    """Fill UPSTREAM from the file; {} when there is no file, so a build without it changes nothing. The links are
    extra: a file that can't be read or fails check_upstream() prints a warning and the page builds without them
    (the tests check the committed file, so a bad one is caught before it gets here).

    The page reads the global rather than taking it as a parameter because the render helpers (_way_out, _blocker,
    _packages_table) are called from many places that all answer the same question: where is this package's 3.15
    wheel work upstream?"""
    global UPSTREAM
    UPSTREAM = {}
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(f"::warning::build_python315_page: {path}: {error}; no upstream links", file=sys.stderr)
        return {}
    if problems := check_upstream(data):
        print(f"::warning::build_python315_page: {path}: {'; '.join(problems[:5])}; no upstream links", file=sys.stderr)
        return {}
    UPSTREAM = data["packages"]
    return UPSTREAM


def _date(when: str) -> str:
    """2026-10-09 as 9 October 2026."""
    year, month, day = (int(x) for x in when.split("-"))
    return f"{day} {MONTHS[month - 1]} {year}"


def _weeks(start: str, end: str) -> int:
    from datetime import date

    return (date.fromisoformat(end) - date.fromisoformat(start)).days // 7


def _words(n: int) -> str:
    """A small count as a word, to start a sentence with."""
    words = ("Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve")
    return words[n] if 0 <= n < len(words) else f"{n:,}"


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _plural(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"


def _refused(b: dict) -> bool:
    """pip can't install this release at all on 3.15: no source to build, or its Requires-Python leaves 3.15 out."""
    return b["has_sdist"] is False or bool(b.get("requires_python"))


def blocked(data: dict) -> list[dict]:
    return [p for p in data["projects"] if False in p["py315"].values()]


def pins_only(p: dict) -> bool:
    """Every package in the way has a release with the wheel, and with those allowed it resolved (resolved: the search
    for every blocker reached a working set; false when a pin conflict stopped it first): only pins keep it out."""
    return p.get("resolved", True) and all(b["fixed_in"] for b in p["blockers"])


def numbers(data: dict) -> dict[str, int]:
    """The page's and the card's counts, worked out once."""
    out = blocked(data)
    return {
        "projects": len(data["projects"]),
        "blocked": len(out),
        "everywhere": sum(all(v is False for v in p["py315"].values()) for p in out),
        "bump": sum(pins_only(p) for p in out),
        "fails": sum(any(_refused(b) for b in p["blockers"]) for p in out),
    }


def top_blocker(data: dict) -> tuple[str, int]:
    """The package that blocks the most projects (ties: the first in name order), and how many; ("", 0) if none."""
    count: dict[str, int] = {}
    for p in blocked(data):
        for name in {b["package"] for b in p["blockers"]}:
            count[name] = count.get(name, 0) + 1
    if not count:
        return "", 0
    name = min(count, key=lambda n: (-count[n], n.lower()))
    return name, count[name]


def best_known(data: dict, most: int = 4) -> list[str]:
    """The blocked projects most installed from PyPI last month (pypistats.org), by name: the ones to name first."""
    known = [p for p in blocked(data) if p.get("downloads_last_month")]
    known.sort(key=lambda p: (-p["downloads_last_month"], p["repo"].lower()))
    return [p["name"] for p in known[:most]]


def _earlier(data: dict) -> str:
    return " or ".join(data["baselines"])


def lede(data: dict) -> str:
    n = numbers(data)
    weeks = _weeks(data["python_released"], data["generated"])
    names = best_known(data)
    return (
        f"Of GitHub's most-starred Python projects, {n['projects']:,} install from prebuilt wheels on Python "
        f"{_earlier(data)}. {_words(weeks)} weeks after Python {data['python']} came out, {n['blocked']:,} of them "
        f"still can't on {data['python']}" + (f", {_join(names)} among them" if names else "") + ": pip has to build "
        f"packages from source first, and for {n['fails']:,} of them pip can't install a package in the way at all (no source to "
        f"build, or a Requires-Python that leaves 3.15 out), so the install fails. For {n['bump']:,} of the {n['blocked']:,}, every package in the way already has a release with the "
        "wheel, and version pins keep it out."
    )


def card(data: dict) -> dict:
    """The page's link preview card (build_platform_pages.share_card()): the lede's numbers."""
    n = numbers(data)
    name, many = top_blocker(data)
    names = best_known(data)
    lines = [
        f"Including {_join(names)}" if names else
        f"{_weeks(data['python_released'], data['generated'])} weeks after Python {data['python']} came out",
        f"{n['bump']:,} just need newer pins · {name} alone blocks {many:,}",
    ]
    return build_platform_pages.share_card(
        URL, f"Python {data['python']}",
        f"{n['blocked']:,} of {n['projects']:,} popular Python projects still can't install from wheels",
        lines, "freethreaded", emphasis=f"{n['blocked']:,} of {n['projects']:,}",
    )  # fmt: skip


def _commit(p: dict) -> str:
    return f"https://github.com/{p['repo']}/tree/{p['sha']}"


def _repo(p: dict) -> str:
    """A project in the tables: its name links its own page, and the short commit the commit checked on GitHub."""
    e = html.escape
    return (
        f'<a href="p/{e(p["repo"], quote=True)}/">{e(p["repo"])}</a> '
        f'<a class="ver" href="{e(_commit(p), quote=True)}" aria-label="{e(p["repo"], quote=True)} on GitHub at the '
        f'commit checked">{e(p["sha"][:7])}</a>'
    )


def _cell(p: dict, target: str) -> str:
    """The site's status pills (style.css's .status): wheels; a build from source; or, when a package blocking it on
    this target has no source release either, a failed install. A dash where it isn't counted: no wheels-only install
    there on the earlier Pythons either."""
    if p["py315"][target] is None:
        return '<td><span class="status s-none" title="Not counted: no wheels-only install here on earlier Pythons">–</span></td>'
    if p["py315"][target]:
        return '<td><span class="status s-wheel">✓ wheels</span></td>'
    if any(_refused(b) and target in b["targets"] for b in p["blockers"]):
        return '<td><span class="status s-missing">✗ fails</span></td>'
    return '<td><span class="status s-source">✗ builds</span></td>'


def _upstream(b: dict) -> str:
    """The ' (upstream: OWNER/NAME#NNN)' link when the waiting package's 3.15 work has a home upstream (#314)."""
    entry = UPSTREAM.get(b["package"])
    if not entry or b.get("fixed_in"):
        return ""  # a link says where to wait; a fixed_in release needs no waiting
    e = html.escape
    return f' (<a href="{e(entry["url"], quote=True)}">upstream: {e(entry["upstream"])}</a>)'


def _way_out(b: dict) -> str:
    e = html.escape
    if b.get("requires_python"):
        if b["fixed_in"]:
            return f"{e(b['package'])} {e(b['fixed_in'])} allows Python 3.15"
        return f"Waiting on {e(b['package'])} to allow Python 3.15{_upstream(b)}"
    if b["fixed_in"]:
        return f"{e(b['package'])} {e(b['fixed_in'])} has the wheel"
    return f"Waiting on {e(b['package'])}: no Python 3.15 wheel yet{_upstream(b)}"


def _blocker(b: dict) -> str:
    e = html.escape
    text = f"<code>{e(b['package'])}</code> {e(b['version'])}"
    if b.get("requires_python"):
        text += f" <small>(Requires-Python {e(b['requires_python'])}: pip won't install it on 3.15)</small>"
    elif b["has_sdist"] is False:
        text += " <small>(no source release)</small>"
    if b.get("note"):
        text += f"<br><small>{e(b['note'])}</small>"
    return text


SHOWN = 4  # blockers listed per project in the table; the data file has them all


def _order(p: dict) -> list[dict]:
    """A project's blockers in the order they're listed: those pip can't install at all first (they decide ✗ fails),
    then those with no release with the wheel yet."""
    return sorted(p["blockers"], key=lambda b: (not _refused(b), b["fixed_in"] is not None))


def _shown(p: dict) -> tuple[list[dict], int]:
    """A project's blockers to list in its row, and how many more."""
    order = _order(p)
    return order[:SHOWN], max(0, len(order) - SHOWN)


def with_gap_wheels(data: dict) -> list[dict]:
    """The blocked projects that install from wheels on some failing targets once wheelgap's gap wheels are added."""
    return [p for p in blocked(data) if p.get("with_gap_wheels")]


def _gap_note(p: dict) -> str:
    where = _join([html.escape(build_pages.PLATFORM_NAMES[t]) for t in p["with_gap_wheels"]])
    return (
        f'<br><strong>Installs today on {where}</strong> with <a href="/wheels/">wheelgap\'s gap wheels</a>: '
        "<code>uvx wheelgap --fix</code> prints the line to add"
    )


def _blocked_table(data: dict) -> str:
    rows = []
    for p in sorted(blocked(data), key=lambda p: -p["stars"]):
        cells = "".join(_cell(p, t) for t in TARGETS)
        shown, more = _shown(p)
        extra = f"<br><small>and {more:,} more</small>" if more else ""
        rows.append(
            f'<tr><th scope="row">{_repo(p)}</th><td>{p["stars"]:,}</td>'
            f"<td>{'<br>'.join(_blocker(b) for b in shown)}{extra}</td>{cells}"
            f"<td>{'<br>'.join(_way_out(b) for b in shown)}{_gap_note(p) if p.get('with_gap_wheels') else ''}</td></tr>"
        )
    heads = "".join(f'<th scope="col">{html.escape(build_pages.PLATFORM_NAMES[t])}</th>' for t in TARGETS)
    return (
        build_campaigns.table_open("Projects that can't install from wheels on Python 3.15", "caption-blocked")
        + '<thead><tr><th scope="col">Project</th><th scope="col">Stars</th><th scope="col">Blocked by</th>'
        + heads
        + '<th scope="col">Way out</th></tr></thead><tbody>'
        + "".join(rows)
        + "</tbody></table></div>"
    )


def _packages_table(data: dict) -> str:
    e = html.escape
    by: dict[str, list[dict]] = {}
    fixed: dict[str, str | None] = {}
    for p in blocked(data):
        for b in p["blockers"]:
            by.setdefault(b["package"], []).append(p)
            if b["fixed_in"] and (b["package"] not in fixed or fixed[b["package"]] is None):
                fixed[b["package"]] = b["fixed_in"]
            fixed.setdefault(b["package"], b["fixed_in"])
    rows = []
    for name in sorted(by, key=lambda n: (-len(by[n]), n.lower())):
        projects = ", ".join(
            f'<a href="p/{e(p["repo"], quote=True)}/">{e(p["repo"])}</a>' for p in sorted(by[name], key=lambda p: -p["stars"])
        )
        entry = UPSTREAM.get(name)
        upstream = (
            f' (<a href="{e(entry["url"], quote=True)}">upstream: {e(entry["upstream"])}</a>)' if entry and not fixed[name] else ""
        )
        status = (
            f"Yes, from {e(fixed[name])}: pins keep these projects on older releases"
            if fixed[name]
            else f"No: waiting on its maintainers{upstream}"
        )
        rows.append(f'<tr><th scope="row"><code>{e(name)}</code></th><td>{len(by[name]):,}</td><td>{projects}</td><td>{status}</td></tr>')
    return (
        build_campaigns.table_open("The packages that block them", "caption-packages")
        + '<thead><tr><th scope="col">Package</th><th scope="col">Projects</th><th scope="col">Which</th>'
        '<th scope="col">Has a Python 3.15 wheel?</th></tr></thead><tbody>'
        + "".join(rows)
        + "</tbody></table></div>"
    )


def _working_table(data: dict) -> str:
    e = html.escape
    rows = [
        f'<tr><th scope="row">{_repo(p)}</th><td>{p["stars"]:,}</td><td><code>{e(p["install"])}</code></td></tr>'
        for p in sorted(data["projects"], key=lambda p: -p["stars"])
        if False not in p["py315"].values()
    ]
    return (
        build_campaigns.table_open("Projects that install from wheels on Python 3.15", "caption-working")
        + '<thead><tr><th scope="col">Project</th><th scope="col">Stars</th><th scope="col">Checked as</th>'
        "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )


def _not_counted(data: dict) -> str:
    e = html.escape
    groups: dict[str, list[dict]] = {}
    for n in data["not_counted"]:
        groups.setdefault(n["why"], []).append(n)
    parts = []
    for why, text in WHY.items():
        if why in groups:
            names = ", ".join(e(n["repo"]) for n in sorted(groups[why], key=lambda n: -n["stars"]))
            parts.append(f"<li><strong>{len(groups[why]):,}</strong> {e(text)}: {names}</li>")
    return (
        f'<details class="fold"><summary><h3>The {len(data["not_counted"]):,} repos not counted</h3></summary>'
        f"<ul>{''.join(parts)}</ul></details>"
    )


def _gap_paragraph(data: dict) -> str:
    fixed = sorted(with_gap_wheels(data), key=lambda p: -p["stars"])
    if not fixed:
        return ""
    each = _join(
        [
            f"<strong>{html.escape(p['name'])}</strong> on "
            + _join([html.escape(build_pages.PLATFORM_NAMES[t]) for t in p["with_gap_wheels"]])
            for p in fixed
        ]
    )
    return (
        f"<p>Some install from wheels today anyway with <a href=\"/wheels/\">wheelgap's gap wheels</a> (unofficial "
        f"wheels of the exact releases in the way, built from their PyPI sdists, where no official one exists): {each}. "
        "<code>uvx wheelgap PACKAGE --deps -p 3.15 --fix</code> (or your requirements file or lockfile in place of "
        "<code>PACKAGE --deps</code>) names them and prints the line to add.</p>"
    )


def _meta(data: dict) -> str:
    e = html.escape
    targets = (
        f"Linux x86_64 with glibc {e(data['glibc'])} or newer (Ubuntu 24.04, Debian 13 and the official "
        f"python:{e(data['python'])} images), "
        f"macOS {e(data['macos'])} on Apple silicon and Windows x86_64"
    )
    return (
        f'<p class="meta">Checked on {e(_date(data["generated"]))} with uv {e(data["uv"])}, on {targets}. A snapshot: '
        "it isn't rerun nightly.</p>"
    )


# What the status pills mean, on the page and on each project's page.
PILLS = (
    "<strong>✗ builds</strong>: pip has to build it from source there, which is slow and needs a compiler and headers. "
    "<strong>✗ fails</strong>: pip can't install it at all, because a package has no source release either, or its "
    "Requires-Python leaves 3.15 out."
)


def page(data: dict, preview: dict | None = None) -> str:
    e = html.escape
    summary = lede(data)
    n = numbers(data)
    name, many = top_blocker(data)
    meta = _meta(data)
    content = (
        f'<section aria-labelledby="blocked"><h2 id="blocked">Still blocked on Python {e(data["python"])}</h2>'
        f"<p>{n['blocked']:,} projects, {n['everywhere']:,} of them on all three platforms. <strong>Blocked by</strong> "
        "lists every package uv found no wheel for, each named in uv's own error and checked again with "
        f"<code>pip download --only-binary=:all:</code>. {PILLS}</p>"
        + _gap_paragraph(data)
        + _blocked_table(data)
        + "</section>"
        + '<section aria-labelledby="packages"><h2 id="packages">The packages behind them</h2>'
        f"<p><code>{e(name)}</code> alone blocks {_plural(many, 'project', 'projects')}. For the packages with a "
        "Python 3.15 wheel already out, the fix is a newer pin, in the project or in one of its dependencies.</p>"
        + _packages_table(data)
        + "</section>"
        + CHECK
        + f'<section aria-labelledby="working"><h2 id="working">Installing from wheels on Python {e(data["python"])}</h2>'
        f"<p>The other {n['projects'] - n['blocked']:,}: every package they need has a wheel for Python "
        f"{e(data['python'])} on each platform where they installed from wheels on Python {e(_earlier(data))}.</p>"
        + _working_table(data)
        + "</section>"
        + '<section aria-labelledby="method"><h2 id="method">How this was checked</h2>'
        f"<p>The {data['candidates_python']:,} most-starred Python repositories on GitHub (not archived, not forks), "
        f"and the {data['candidates_other']:,} repositories in other languages among GitHub's most-starred that publish "
        "their own Python package (such as TensorFlow), each at its default branch's commit on the day, linked in the "
        "tables. A project published on PyPI under the name in "
        "its <code>pyproject.toml</code> (or its repository's name), with a PyPI page that links back to the "
        "repository, was checked as its users install it: <code>pip install NAME==LATEST</code>. Any other was "
        "checked from its <code>requirements.txt</code> (plain requirement lines only) or its "
        "<code>pyproject.toml</code>'s dependencies.</p>"
        f"<p>For each, on each platform, and for Python {e(', '.join(data['baselines']))} and {e(data['python'])}:</p>"
        f"<pre><code>uv pip compile in.txt --no-build --python-version {e(data['python'])} --python-platform "
        f"x86_64-manylinux_2_{e(data['glibc'].split('.')[-1])} --index-url https://pypi.org/simple --no-config</code></pre>"
        "<p>(<code>aarch64-apple-darwin</code> with <code>MACOSX_DEPLOYMENT_TARGET="
        f"{e(data['macos'])}</code>, and <code>x86_64-pc-windows-msvc</code>.) <code>--no-build</code> means wheels "
        "only: uv resolves from the wheels' own metadata, so no project's or package's code runs, and it may step back "
        "to an older release that has a wheel. A project counts as blocked only when no set of releases with wheels "
        "satisfies it. To find every package in the way, not only the first, it was resolved again each time with the "
        "package uv named either allowed from its first release with the wheel or, with none, left out, until it "
        "resolved. A platform counts for a project only if it resolves from wheels there on Python "
        f"{e(_earlier(data))} (a dash in the tables otherwise): a blocked project installs from wheels on an earlier "
        f"Python but not on {e(data['python'])}. A ✓ can mean uv stepped back to an older release with a wheel "
        "(ComfyUI gets an older kornia, since the newest needs kornia-rs, which has no Python 3.15 wheel). Where uv "
        "took a pre-release that pip wouldn't (pip takes a final release when one fits, even if it has to build it), "
        "the final release is what was checked: that's how scikit-image 0.26.0 shows up for EasyOCR. uv also ignores the "
        "upper bound of a release's Requires-Python, which pip doesn't, so every result was checked against each "
        "picked release's Requires-Python and resolved again skipping the ones that leave the Python out, as pip "
        "does (against the newest release of each Python: 3.15.2 on the day), which is how vnpy shows up: it pins "
        "PySide6 6.8.2.1, whose Requires-Python stops below 3.14.</p>"
        "<p>That rule leaves out more than it should, never less: a pure-Python package with no wheel builds without a "
        "compiler, but <code>--no-build</code> refuses it too, so a project that needs one isn't counted. A project "
        "installed from its committed lockfile isn't counted either, since its answer depends on when the lock was "
        f"last refreshed. Each blocking package was then checked with pip itself (<code>pip download --no-deps "
        f"--only-binary=:all:</code> with the platform's tags, <code>--python-version {e(data['python'])}</code>), "
        "for the release the project gets on Python 3.14 (or 3.13) and for the first newer one with the wheel.</p>"
        + "<p>The projects named first are the blocked ones downloaded most from PyPI in the month before the check, "
        'as <a href="https://pypistats.org/">pypistats.org</a> counts them.</p>'
        + _not_counted(data)
        + f'<p>Source data: <a href="{ROOT}data/python-3.15-projects.json">data/python-3.15-projects.json</a>. '
        f"Checked with wheelgap {e(data['wheelgap'])}'s referee commands; wheelgap itself answers the same question "
        "for your own lockfile, with the release that fixes each gap.</p>"
        + "</section>"
        + f'<p><a href="{ROOT}platforms/">Wheel coverage by platform</a> · <a href="{ROOT}">Search packages</a></p>'
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="{e(build_pages.CSP, quote=True)}">
  <title>{e(TITLE)}</title>
  <meta name="description" content="{e(summary, quote=True)}">
{build_campaigns.og_tags(TITLE, summary, URL, preview)}
  <link rel="canonical" href="{e(URL, quote=True)}">
{build_campaigns.stylesheets(ROOT)}
  <link rel="icon" href="{ROOT}favicon.svg" type="image/svg+xml">
</head>
<body>
{build_campaigns.site_header(ROOT)}
  <header class="wrap" id="page_content">
    <h1>Can you install it on Python {e(data["python"])}?</h1>
    <p class="lede">{e(summary)}</p>
    {meta}
  </header>
  <main class="wrap">{content}</main>
{build_campaigns.FOOTER}
</body></html>
"""


# --- A page and a card for each project (python-3.15/p/OWNER/NAME/), from its row's data and wording ---

PROJECT_ROOT = "../../../../"  # from python-3.15/p/OWNER/NAME/ to the site's top
UP = "../../../"  # to python-3.15/


def project_url(p: dict) -> str:
    return f"{URL}p/{p['repo']}/"


def _where(p: dict, value: bool | None) -> list[str]:
    """The targets where the project's Python 3.15 result is value (True, False or None: not counted)."""
    return [t for t in TARGETS if p["py315"][t] is value]


def _count(k: int, n: int) -> str:
    """k of n things, said as "both" or "all n" when it's every one of them."""
    if k == n == 2:
        return "both"
    return f"all {n:,}" if k == n else f"{k:,}"


def _has(k: int) -> str:
    return "has" if k == 1 else "have"


# Projects with a page but no card or share links: what was checked isn't what the name brings to mind. mihomo's default
# branch is, as GitHub describes it, "A simple Python Pydantic model for Honkai: Star Rail parsed data from the Mihomo
# API", and that's what was checked (pip install .), while the name is best known for a Go proxy.
NO_CARD = frozenset({"MetaCubeX/mihomo"})
INSTALLED = re.compile(r"pip install ([A-Za-z0-9][A-Za-z0-9._-]*)==")


def checked_as(p: dict) -> str | None:
    """The PyPI package checked for the project (its install line, pip install NAME==VERSION) when its name isn't the
    project's, such as pyghidra for ghidra; None when they're the same, or the check read the repository's files."""
    m = INSTALLED.match(p["install"])
    if m and build_pages.canonical(m.group(1)) != build_pages.canonical(p["name"]):
        return m.group(1)
    return None


def _own(p: dict) -> str:
    """The canonical name of the project's own package: the one checked, or the project's name."""
    return build_pages.canonical(checked_as(p) or p["name"])


def load_ranks(path: Path | None) -> dict[str, int]:
    """Each package's download rank in the nightly scan (data/coverage.json's packages[].rank, 1 the most downloaded),
    by canonical name. {} with a warning if the file can't be read: the names then keep the row's order within each
    group (card_order()), and nothing stops the publish."""
    if path is None:
        return {}
    try:
        packages = json.loads(path.read_text(encoding="utf-8"))["packages"]
        ranks: dict[str, int] = {}
        for item in packages:
            if isinstance(item.get("name"), str) and isinstance(item.get("rank"), int) and item["rank"] > 0:
                ranks.setdefault(build_pages.canonical(item["name"]), item["rank"])
        return ranks
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        print(f"::warning::build_python315_page: no download ranks from {path} ({error}), so the cards name blockers in the row's order")
        return {}


def _group(b: dict) -> int:
    """0: pip can't install it at all (no source release, or a Requires-Python that leaves 3.15 out) and no release
    fixes that; 1: no release with the wheel yet, so pip builds it; 2: a newer release installs on 3.15."""
    if b["fixed_in"]:
        return 2
    return 0 if _refused(b) else 1


def card_order(p: dict, ranks: dict[str, int] | None = None) -> list[dict]:
    """The order a short list of a project's blockers names them in (its card, its share text, its page's lede): what's
    really in the way first (_group()), and within that the project's own package, then the most downloaded (ranks:
    load_ranks()), then those with no rank; ties in the row's order. The row and the page's table keep _order()."""
    ranks, own = ranks or {}, _own(p)

    def key(b: dict) -> tuple:
        name = build_pages.canonical(b["package"])
        return _group(b), name != own, ranks.get(name, float("inf"))

    return sorted(_order(p), key=key)


def blocked_by(p: dict, ranks: dict[str, int] | None = None, most: int = 3) -> str:
    """The first few packages in the project's way (card_order()) and how many more: "a, b, c and 4 more"."""
    names = [b["package"] for b in card_order(p, ranks)]
    if len(names) > most:
        names = names[:most] + [f"{len(names) - most:,} more"]
    return _join(names)


def project_headline(data: dict, p: dict) -> str:
    """What the project's card and page say first. A blocked project that still installs from wheels on some platform
    names those where it can't; one that installs everywhere it's counted names them if that isn't all three."""
    py = data["python"]
    if False in p["py315"].values():
        if True in p["py315"].values():
            return f"{p['name']} can't install from wheels on {_join([SHORT[t] for t in _where(p, False)])} with Python {py}"
        return f"{p['name']} can't install from wheels on Python {py}"
    works = _where(p, True)
    if len(works) < len(TARGETS):
        return f"{p['name']} installs from wheels on {_join([SHORT[t] for t in works])} with Python {py}"
    return f"{p['name']} installs from wheels on Python {py}"


def _failure(p: dict, py: str) -> str:
    """What pip does about the packages in the way, as the row's pills count them: build from source (✗ builds), or
    fail for want of a source release or for a Requires-Python that leaves the Python out (✗ fails)."""
    order = _order(p)
    n = len(order)
    rp = sum(1 for b in order if b.get("requires_python"))
    nosrc = sum(1 for b in order if not b.get("requires_python") and b["has_sdist"] is False)
    build = n - rp - nosrc
    if n == 1:
        if rp:
            return f"Its Requires-Python leaves Python {py} out, so pip won't install it"
        if nosrc:
            return "It has no source release for pip to build, so the install fails"
        return "pip has to build it from source"
    parts = []
    if build:  # with others that fail, the install never gets as far as building
        parts.append(f"pip {'would have' if rp or nosrc else 'has'} to build {_count(build, n)} from source")
    if nosrc:
        parts.append(f"{_count(nosrc, n)} {_has(nosrc)} no source release")
    if rp:
        parts.append(f"{_count(rp, n)} {'leaves' if rp == 1 else 'leave'} Python {py} out of {'its' if rp == 1 else 'their'} Requires-Python")
    text = "; ".join(parts) + (", so the install fails" if rp or nosrc else "")
    return text if text.startswith("pip") else text[0].upper() + text[1:]


def _newer(fixed: list[dict], py: str) -> tuple[str, str]:
    """What the newer releases of these blockers do, said of one and of many, as the row's way out says it: allow the
    Python (a Requires-Python that left it out), have the wheel, or, a mix of the two, install on it."""
    rp = sum(1 for b in fixed if b.get("requires_python"))
    if rp == len(fixed):
        return f"allows Python {py}", f"allow Python {py}"
    if not rp:
        return f"has a Python {py} wheel", f"have a Python {py} wheel"
    return f"installs on Python {py}", f"install on Python {py}"


def fix_line(data: dict, p: dict) -> str | None:
    """Whether newer releases get it past its blockers, true to the data, or None when there's nothing to say: no
    blocker has a fix yet (with one, that it has none), or, when a pin conflict stopped the search (resolved: false,
    so the list may not be complete), that a version conflict remains."""
    py, blockers = data["python"], p["blockers"]
    if p.get("resolved") is False:
        return "Even with newer releases, a version conflict remains"
    fixed = [b for b in blockers if b["fixed_in"]]
    if not fixed:
        if len(blockers) == 1:
            return f"It doesn't allow Python {py} yet" if blockers[0].get("requires_python") else f"It has no Python {py} wheel yet"
        return None
    one, many = _newer(fixed, py)
    if len(blockers) == 1:
        return f"It {one} in a newer release"
    if len(fixed) == len(blockers):
        return f"{_count(len(blockers), len(blockers)).capitalize()} {many} in a newer release"  # Both, All 7
    return f"{len(fixed):,} of them {one if len(fixed) == 1 else many} in a newer release"


def project_lines(data: dict, p: dict, ranks: dict[str, int] | None = None) -> list[str]:
    """What its page's lede says after where it installs: every kind of failure (the card says less)."""
    if False not in p["py315"].values():
        lines = [f"Every dependency has a wheel on {_join([SHORT[t] for t in _where(p, True)])}"]
        if left := _where(p, None):
            lines.append(
                f"Not counted on {_join([SHORT[t] for t in left])}: no wheels-only install there on Python "
                f"{_earlier(data)} either"
            )
        return lines
    fix = fix_line(data, p)
    return [f"Blocked by {blocked_by(p, ranks)}"] + ([fix] if fix else []) + [_failure(p, data["python"])]


# share_cards.py's room for a line (WIDTH - 2 * MARGIN), and the largest size it draws a headline and a line at.
CARD_ROOM, HEAD_SIZE, LINE_SIZE = 1120, 68, 32


def _lead(p: dict) -> str:
    """What a blocked card's first line starts with: which package was checked, when that isn't the project's name."""
    return f"Checked as {x}: blocked by" if (x := checked_as(p)) else "Blocked by"


def card_names(p: dict, ranks: dict[str, int] | None = None) -> str:
    """The names on a blocked card's first line, after _lead(): as many of its blockers (card_order()) as fit on one line
    at the lines' largest size (3 at most), and how many more; "N packages" when not even one does."""
    names = [b["package"] for b in card_order(p, ranks)]
    n = len(names)
    if n == 1:
        return names[0]
    for k in range(min(3, n), 0, -1):
        text = _join(names[:k] + ([f"{n - k:,} more"] if k < n else []))
        if card_text.fits(f"{_lead(p)} {text}", "regular", LINE_SIZE, CARD_ROOM):
            return text
    return f"{n:,} packages"


def card_blocked_by(p: dict, ranks: dict[str, int] | None = None) -> str:
    """A blocked project card's first line, never wrapped."""
    return f"{_lead(p)} {card_names(p, ranks)}"


def card_lines(data: dict, p: dict, ranks: dict[str, int] | None = None) -> list[str]:
    """At most two lines under the card's headline. Blocked: what blocks it, and fix_line() (or, with nothing to say
    there, where wheelgap's gap wheels get it installing). Ready: where every dependency has a wheel, and where it isn't
    counted; or, checked as a package of another name, that name first. The kinds of failure are on the page."""
    if False not in p["py315"].values():
        works = f"Every dependency has a wheel on {_join([SHORT[t] for t in _where(p, True)])}"
        left = _join([SHORT[t] for t in _where(p, None)])
        if x := checked_as(p):
            return [f"Checked as {x}", works + (f" ({left} not counted)" if left else "")]
        return [works] + ([f"{left} not counted: no wheels-only install on {_earlier(data)} either"] if left else [])
    lines = [card_blocked_by(p, ranks)]
    if fix := fix_line(data, p):
        lines.append(fix)
    elif p.get("with_gap_wheels"):
        gap = f"Installs today on {_join([SHORT[t] for t in p['with_gap_wheels']])} with wheelgap's gap wheels"
        if card_text.fits(gap, "regular", LINE_SIZE, CARD_ROOM):
            lines.append(gap)
    return lines


def card_headline(data: dict, p: dict) -> str:
    """The page's headline, less a ready project's platforms when they'd take the card's headline to a third line (its
    lines name them)."""
    headline = project_headline(data, p)
    if False not in p["py315"].values() and len(card_text.wrap(headline, "bold", HEAD_SIZE, CARD_ROOM)) > 2:
        return f"{p['name']} installs from wheels on Python {data['python']}"
    return headline


def project_card(data: dict, p: dict, ranks: dict[str, int] | None = None) -> dict:
    """The project page's link preview card (build_platform_pages.share_card()); ranks: load_ranks(). Not drawn or
    used for a project in NO_CARD."""
    colour = "freethreaded" if False in p["py315"].values() else "linux_aarch64"
    return build_platform_pages.share_card(
        project_url(p), f"Python {data['python']}", card_headline(data, p), card_lines(data, p, ranks), colour,
        emphasis=p["name"],
    )  # fmt: skip


def post_text(data: dict, p: dict, ranks: dict[str, int] | None = None) -> str:
    """What the page's share links post, before its address: what its card says, the same names in the same order."""
    py = data["python"]
    checked = f" (checked as {x})" if (x := checked_as(p)) else ""
    if False not in p["py315"].values():
        return f"{p['name']} installs from wheels on {_join([SHORT[t] for t in _where(p, True)])} with Python {py}{checked}."
    names, n = card_names(p, ranks), len(p["blockers"])
    head = f"{project_headline(data, p)} yet{checked}"
    if not pins_only(p):
        return f"{head}: blocked by {names}."
    one, many = _newer(p["blockers"], py)
    if n == 1:
        return f"{head}: blocked by a pin on {names} (a newer release {one})."
    return f"{head}: blocked by pins on {names} (newer releases of {_count(n, n)} {many})."


def _project_lede(data: dict, p: dict, ranks: dict[str, int] | None = None) -> str:
    """The project page's lede and meta description: where it installs from wheels before and on 3.15, then what blocks
    it (in its card's order) and how."""
    full = build_pages.PLATFORM_NAMES
    py, earlier = data["python"], _earlier(data)
    counted = [t for t in TARGETS if p["py315"][t] is not None]
    where = _join([full[t] for t in counted])
    if False not in p["py315"].values():
        text = f"On Python {py}, every package {p['name']} needs has a wheel on {where}, as on Python {earlier}."
        if left := _where(p, None):
            text += (
                f" {_join([full[t] for t in left])} isn't counted: it doesn't install from wheels alone there on Python "
                f"{earlier} either."
            )
        return text
    fails, works = _where(p, False), _where(p, True)
    if works:
        on = f"on {_join([full[t] for t in fails])} (it still does on {_join([full[t] for t in works])})"
    else:
        on = "on any of them" if len(fails) > 1 else ""
    text = f"On Python {earlier}, {p['name']} installs from prebuilt wheels on {where}. On Python {py} it can't{' ' + on if on else ''}."
    return text + "".join(f" {line}." for line in project_lines(data, p, ranks))


def _share(data: dict, p: dict, ranks: dict[str, int] | None = None) -> str:
    """Links that post the page to X and Bluesky (their own compose pages: no script here) and its address to copy."""
    e = html.escape
    url, text = project_url(p), post_text(data, p, ranks)
    x = "https://x.com/intent/post?" + urlencode({"text": text, "url": url}, quote_via=quote)
    bluesky = "https://bsky.app/intent/compose?" + urlencode({"text": f"{text} {url}"}, quote_via=quote)
    return (
        '<p class="share-links">'
        f'<a class="share-link" href="{e(x, quote=True)}">Post on X</a> '
        f'<a class="share-link" href="{e(bluesky, quote=True)}">Post on Bluesky</a></p>'
        f'<p class="meta">This page: <code>{e(url)}</code></p>'
    )


def _platform_table(data: dict, p: dict) -> str:
    """Per platform: wheels on the earlier Pythons (where it counts at all) and its row's cell for 3.15."""
    e = html.escape
    earlier = _earlier(data)
    rows = []
    for t in TARGETS:
        before = (
            '<td><span class="status s-wheel">✓ wheels</span></td>'
            if p["py315"][t] is not None
            else '<td><span class="status s-none" title="Not counted: no wheels-only install here on earlier Pythons">–</span></td>'
        )
        rows.append(f'<tr><th scope="row">{e(build_pages.PLATFORM_NAMES[t])}</th>{before}{_cell(p, t)}</tr>')
    return (
        build_campaigns.table_open(f"{p['repo']} by platform", "caption-platforms")
        + f'<thead><tr><th scope="col">Platform</th><th scope="col">Python {e(earlier)}</th>'
        f'<th scope="col">Python {e(data["python"])}</th></tr></thead><tbody>'
        + "".join(rows)
        + "</tbody></table></div>"
    )


def _blockers_table(p: dict) -> str:
    """Every package in the project's way, in its row's order, with the row's detail and way out."""
    e = html.escape
    rows = [
        f"<tr><td>{_blocker(b)}</td><td>{e(_join([build_pages.PLATFORM_NAMES[t] for t in TARGETS if t in b['targets']]))}</td>"
        f"<td>{_way_out(b)}</td></tr>"
        for b in _order(p)
    ]
    return (
        build_campaigns.table_open(f"What blocks {p['repo']}", "caption-blockers")
        + '<thead><tr><th scope="col">Blocked by</th><th scope="col">On</th><th scope="col">Way out</th></tr></thead><tbody>'
        + "".join(rows)
        + "</tbody></table></div>"
    )


def project_page(data: dict, p: dict, preview: dict | None = None, ranks: dict[str, int] | None = None) -> str:
    e = html.escape
    root, py, repo = PROJECT_ROOT, data["python"], p["repo"]
    title = project_headline(data, p)
    summary = _project_lede(data, p, ranks)
    url = project_url(p)
    check = (
        '<aside class="check-box" aria-label="Check this project">'
        f'<p><strong>Check it yourself:</strong> <a href="{e(root)}check/?repo={e(repo, quote=True)}&amp;py={e(py, quote=True)}">'
        f"see which of {e(repo)}'s dependencies lack a wheel for Python {e(py)}, in your browser "
        '<span aria-hidden="true">→</span></a></p>'
        f'<p>It checks the repository as it is today, so it can differ from this snapshot. Is your own project affected? '
        f'<a href="{e(root)}check/?py={e(py, quote=True)}">Check your own repo</a>, or run '
        f"<code>uvx wheelgap requirements.txt -p {e(py)}</code>.</p></aside>"
    )
    dash = (
        f" A dash: not counted there, since it doesn't install from wheels alone on Python {e(_earlier(data))} there "
        "either."
        if None in p["py315"].values()
        else ""
    )
    legend = (PILLS if False in p["py315"].values() else "") + dash  # the pills' meanings only where they're shown
    status = (
        f'<section aria-labelledby="platforms"><h2 id="platforms">By platform</h2>'
        + (f"<p>{legend.strip()}</p>" if legend else "")
        + _platform_table(data, p)
        + "</section>"
    )
    if False in p["py315"].values():
        notes = []
        if pins_only(p):
            notes.append(
                "Every package in the way already has a release with the wheel, and version pins keep it out: the fix "
                "is a newer pin, in the project or in one of its dependencies."
            )
        if p.get("with_gap_wheels"):
            notes.append(_gap_note(p).removeprefix("<br>") + ".")
        blockers = (
            f'<section aria-labelledby="blockers"><h2 id="blockers">What blocks it</h2>'
            f"<p>{'Every package' if p.get('resolved', True) else 'The packages'} uv found no wheel for, each checked "
            "again with <code>pip download --only-binary=:all:</code>."
            + (
                ""
                if p.get("resolved", True)
                else " A version conflict stopped the search before it reached a set of releases that installs, so "
                "there may be more."
            )
            + "</p>"
            + _blockers_table(p)
            + "".join(f"<p>{note}</p>" for note in notes)
            + "</section>"
        )
    else:
        blockers = ""
    method = (
        '<section aria-labelledby="method"><h2 id="method">How this was checked</h2>'
        f"<p>Checked as <code>{e(p['install'])}</code>, at <a href=\"{e(_commit(p), quote=True)}\">{e(repo)}'s commit "
        f"{e(p['sha'][:7])}</a> on GitHub, with <code>uv pip compile --no-build</code> (wheels only) for each platform "
        f'and Python. The <a href="{UP}#method">Python {e(py)} projects page</a> has the details, and every other project.</p>'
        f'<p>Source data: <a href="{root}data/python-3.15-projects.json">data/python-3.15-projects.json</a>.</p>'
        "</section>"
    )
    content = (
        check
        + status
        + blockers
        + method
        + f'<p><a href="{UP}">All {len(data["projects"]):,} projects on Python {e(py)}</a> · '
        f'<a href="{root}platforms/">Wheel coverage by platform</a></p>'
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="{e(build_pages.CSP, quote=True)}">
  <title>{e(title)}</title>
  <meta name="description" content="{e(summary, quote=True)}">
{build_campaigns.og_tags(title, summary, url, preview)}
  <link rel="canonical" href="{e(url, quote=True)}">
{build_campaigns.stylesheets(root)}
  <link rel="icon" href="{root}favicon.svg" type="image/svg+xml">
</head>
<body>
{build_campaigns.site_header(root)}
  <header class="wrap" id="page_content">
    <p class="meta"><a href="{UP}">{e(TITLE)}</a></p>
    <h1>{e(title)}</h1>
    <p class="lede">{e(summary)}</p>
    {_meta(data)}
    {_share(data, p, ranks) if p["repo"] not in NO_CARD else ""}
  </header>
  <main class="wrap">{content}</main>
{build_campaigns.FOOTER}
</body></html>
"""


def build(data_path: Path, site: Path, coverage: Path | None = None) -> Path:
    """coverage: data/coverage.json, for the download ranks the project cards and posts order blockers by."""
    data = load(data_path)
    load_upstream(data_path.with_name("python-3.15-upstream.json"))  # optional: {} when absent (#314)
    ranks = load_ranks(coverage)
    out = site / "python-3.15"
    out.mkdir(parents=True, exist_ok=True)
    # The link preview card, if share_cards.py installed one drawn from this data (see share_cards.install).
    preview = card(data) if (out / "og.png").is_file() else None
    path = out / "index.html"
    path.write_text(page(data, preview), encoding="utf-8")
    urls = [URL]
    for p in data["projects"]:  # check() has made sure each repo is a safe OWNER/NAME
        folder = out / "p" / p["repo"]
        folder.mkdir(parents=True, exist_ok=True)
        has = p["repo"] not in NO_CARD and (folder / "og.png").is_file()
        own = project_card(data, p, ranks) if has else None
        (folder / "index.html").write_text(project_page(data, p, own, ranks), encoding="utf-8")
        urls.append(project_url(p))
    build_campaigns.add_to_sitemap(site, urls)
    return path


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        sys.exit("usage: build_python315_page.py DATA_JSON SITE [COVERAGE_JSON]")
    written = build(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]) if len(sys.argv) == 4 else None)
    print(f"python-3.15: wrote {written}")
