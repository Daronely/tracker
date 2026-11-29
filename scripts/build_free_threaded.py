"""Publish the "Free-threaded Python: where the top packages stand" page from data/upstream-fixes-freethreaded.json
(build_upstream_fixes.py --target freethreaded, refreshed weekly by upstream-fixes.yml), the build lab's
data/builds.json and the free-threaded proofs in data/upstream-proofs.json.

    python3 scripts/build_free_threaded.py data/upstream-fixes-freethreaded.json data/builds.json data/coverage.json \\
        _site [--proofs data/upstream-proofs.json] [--timeline data/timeline.json]

Writes <site>/platforms/free-threaded/index.html and adds it to <site>/sitemap.xml, so run it after build_pages.py
and before build_windows_arm.py, build_platform_history.py and build_platform_pages.py, which link it once it exists.
It is the Windows on ARM page's counterpart (build_windows_arm.py), and shares its table cells; the lab evidence, and
so each package's status, is read from builds.json at publish time. Plain HTML, no JavaScript, under the site's CSP;
every value from the files is escaped. A file of another shape stops with an error. The timeline (the platform
history's data) is read only for the link preview card's share of packages with a free-threaded build.
"""

from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

if __package__:
    from . import build_campaigns, build_pages, build_platform_history, build_platform_pages, build_timeline
    from . import build_upstream_fixes, build_windows_arm
else:
    import build_campaigns
    import build_pages
    import build_platform_history
    import build_platform_pages
    import build_timeline
    import build_upstream_fixes
    import build_windows_arm

BASE = build_pages.BASE_URL
URL = f"{BASE}platforms/free-threaded/"
ROOT = "../../"
TARGET = "freethreaded"
NAME = "Free-threaded Python"  # the page's short name: its breadcrumb and its link preview card
TITLE = f"{NAME}: where the top packages stand"
STATUSES = build_upstream_fixes.FT_STATUSES
BADGES = {**build_windows_arm.BADGES, "gil-on": "s-source"}
EXPLAIN = {
    "ready": "a diff, and the lab built it on 3.14t and importing it kept the GIL off",
    "ready-untested": "a diff; no lab result for it yet, or one with no compiled module",
    "gil-on": "a diff, and the lab built it on 3.14t, but importing it turned the GIL back on",
    "lab-failed": "a diff, but the lab's build or import on 3.14t failed",
    "proposed": "an open pull request upstream is about free-threading and changes the build: review or help that one",
    "done-upstream": "the default branch's wheel build already builds 3.14t; the latest PyPI release doesn't have it",
    "released-elsewhere": "cp314t wheels are published on another index (download.pytorch.org), not on PyPI",
    "manual": "the change isn't a clean literal edit: described in words",
    "custom": "wheels aren't built with cibuildwheel or maturin-action",
    "unmaintained": "the README says so, or no pushes for 18 months and no maintainer comment for a year",
    "not-linked": "PyPI's project URLs don't name a GitHub repo, so none was read",
    "blocked": "closed-source vendor builds, archived repos",
    "not-checked": "the repo couldn't be read this time",
}
LAB_LABELS = {"3.14t linux-x86_64": "Linux x86-64", "3.14t win-arm64": "Windows ARM64"}


def _doc(key: str, text: str) -> str:
    """A link to one of build_upstream_fixes.FT_SOURCES (constants, not data)."""
    return f'<a href="{html.escape(build_upstream_fixes.FT_SOURCES[key], quote=True)}">{html.escape(text)}</a>'


def _lab_cell(record: dict) -> str:
    e = html.escape
    parts = []
    for target in build_upstream_fixes.FT_LAB_TARGETS:
        lab = record["lab"].get(target)
        label = LAB_LABELS[target]
        if lab is None:
            parts.append(f'<span class="lab-line">{e(label)}: no result yet</span>')
            continue
        version = "" if lab["version"] == record["version"] else f" ({e(str(lab['version']))})"
        log = f" · {build_windows_arm._link(lab['log'], 'log')}" if lab.get("log") else ""
        parts.append(f'<span class="lab-line">{e(label)}{version}: {e(lab["verdict"])}{log}</span>')
    return "".join(parts)


GIL_OFF = ", and importing it keeps the GIL off"  # how proof_words() ends for a proof that kept the GIL off


def proof_words(proof: dict) -> str:
    """What a free-threaded proof run reported, in a few words. Like the Windows page, a failed build is evidence
    about the project's cibuildwheel (or maturin) settings run on their own, never that the PR or project fails."""
    if proof.get("builder") == "maturin" and proof["outcome"] != "built":
        return build_windows_arm.maturin_words(proof, "builds for 3.14t")
    if proof.get("note") == "subfolder":
        return "not tested: the package is in a subfolder"
    if proof.get("note") == "enable":
        return "not tested: its config enables cpython-freethreading, which the proof's cibuildwheel no longer accepts"
    if proof["outcome"] == "tests failed":
        return "builds for 3.14t, but its test step failed"
    if proof["outcome"] != "built":
        return "didn't build for 3.14t with its cibuildwheel settings alone"
    if proof.get("builder") == "maturin":
        text = build_windows_arm.maturin_words(proof, "builds for 3.14t")
    elif proof["tests_passed"]:
        count = re.search(r"(\d+) passed", proof.get("tests_summary") or "")
        text = "builds for 3.14t, its own tests pass" + (f" ({count.group(1)} passed)" if count else "")
    elif proof["tests_ran"]:
        return "builds for 3.14t, but its test step failed"
    elif any(name.startswith("CIBW_TEST") for name in proof.get("skipped_env") or []):
        text = "builds for 3.14t; tests not run (its test-command uses a workflow expression we can't evaluate)"
    else:
        text = "builds for 3.14t; tests not run (no test-command found in its pyproject, cibuildwheel.toml or workflow)"
    gil = proof.get("gil_enabled_after_import")
    total, imported = proof.get("extensions_total"), proof.get("extensions_checked")
    if gil is True:
        module = proof.get("gil_module")
        return text + ", but importing it turns the GIL back on" + (f" (module {module})" if module else "")
    if gil is False and imported == total:
        return text + GIL_OFF
    if gil is False:
        return (text + f", and importing it keeps the GIL off for {imported} of {total} extension modules (the rest "
                "couldn't be imported)")  # fmt: skip
    checked = proof.get("import_check")
    if checked == "install failed":
        return text + "; the import wasn't checked (installing it with its dependencies failed)"
    if checked == "failed":
        return text + ", but it didn't import"
    if checked == "ok" and total:
        return text + "; none of its extension modules could be imported, so the GIL wasn't measured"
    return text + "; the import wasn't checked"


# How a free-threaded maturin proof builds, for the "How a proof is run" section.
MATURIN_LINUX = (
    "built with maturin on the ubuntu-24.04 runner, not in the project's manylinux container, for the free-threaded "
    "3.14t interpreter (so the project's <code>manylinux</code> and <code>before-script-linux</code> aren't used, "
    "nor <code>--zig</code> or <code>--compatibility</code>), then checked on import as above"
)


def _proof_cell(record: dict, proofs: list[dict]) -> str:
    e = html.escape
    lines = []
    for proof in build_windows_arm.proofs_for(record, proofs, TARGET):
        where = f"PR #{proof['pr']}" if proof["pr"] else f"default branch at {proof['sha'][:7]}"
        lines.append(
            f'<span class="lab-line">{e(where)}: {e(proof_words(proof))} '
            f'({build_windows_arm._link(proof["run_url"], "run")}, {e(proof["date"][:10])})</span>'
        )
    return "".join(lines + build_windows_arm.ended_proof_lines(record, proofs, TARGET)) or "–"


def gil_off_prs(records: list[dict], proofs: list[dict]) -> tuple[int, int]:
    """(how many packages whose status is "open PR upstream" have a proof of a linked open pull request that built and
    kept the GIL off on import, as its row says, how many have that status)."""
    proposed = [r for r in records if r["status"] == "proposed"]
    kept = sum(
        any(p["pr"] and proof_words(p).endswith(GIL_OFF) for p in build_windows_arm.proofs_for(r, proofs, TARGET))
        for r in proposed
    )
    return kept, len(proposed)


def _verified_note(records: list[dict], proofs: list[dict]) -> str:
    kept, proposed = gil_off_prs(records, proofs)
    if not proposed or not proofs:
        return ""
    return (
        f'<p class="note"><strong>{kept:,} of the {proposed:,} packages with an open pull request</strong> have a '
        "proof of it that built 3.14t wheels and kept the GIL off on import, as the run reported "
        '(<a href="#proofs">how</a>).</p>'
    )


def _table(records: list[dict], page_names: set[str], proofs: list[dict]) -> str:
    e = html.escape
    order = list(STATUSES)
    rows = sorted(records, key=lambda r: (order.index(r["status"]), r["rank"]))
    body = []
    for r in rows:
        repo = build_windows_arm._link(r["repo_url"], r["repo"]) if r.get("repo") else "–"
        body.append(
            f'<tr id="{e(build_pages.canonical(r["name"]))}"><td>{r["rank"]:,}</td>'
            f'<td>{build_windows_arm._name(r["name"], page_names)} <span class="ver">{e(r["version"])}</span>'
            f'<span class="lab-line">{repo}</span><span class="lab-line">{build_windows_arm._builder(r)}</span></td>'
            f'<td><span class="status {BADGES[r["status"]]}">{e(STATUSES[r["status"]])}</span></td>'
            + (f"<td>{_proof_cell(r, proofs)}</td>" if proofs else "")
            + f"<td>{_lab_cell(r)}</td>"
            + f"<td>{build_windows_arm._change_cell(r)}</td></tr>"
        )
    return (
        build_campaigns.table_open(
            "Packages with a CPython 3.14 wheel and no free-threaded 3.14t wheel", "caption-fixes", "matrix fixes"
        )
        + '<thead><tr><th scope="col">Rank</th><th scope="col">Package, repo and builder</th>'
        '<th scope="col">Status</th>'
        + ('<th scope="col">Proof on 3.14t</th>' if proofs else "")
        + '<th scope="col">Build lab on 3.14t</th><th scope="col">The change</th></tr></thead>'
        "<tbody>" + "".join(body) + "</tbody></table></div>"
    )


def _stats(counts: dict[str, int]) -> str:
    e = html.escape
    cards = "".join(
        f'<li class="fix-{e(key)}"><span class="stat-value">{counts[key]:,}</span>'
        f'<span class="stat-label">{e(STATUSES[key])}</span><span class="stat-sub">{e(EXPLAIN[key])}</span></li>'
        for key in STATUSES
        if counts.get(key)
    )
    return f'<ul class="stats">{cards}</ul>'


def _maintainers() -> str:
    return (
        '<details class="fold" id="maintainers"><summary><h2>For maintainers</h2></summary>'
        "<p>Your package already ships wheels for CPython 3.14, so a free-threaded (3.14t) wheel is usually a small "
        "change to the job that builds them. cibuildwheel 3.1.0 and later build 3.14t by default "
        f"({_doc('cibuildwheel_changelog', 'changelog')}), so the change is often removing a skip such as "
        "<code>*t-*</code> or <code>cp3??t-*</code>, or updating an older cibuildwheel; cibuildwheel 4 no longer "
        "has the <code>cpython-freethreading</code> enable group, since it isn't needed. With maturin-action, "
        "<code>--find-interpreter</code> finds 3.14t on Linux, and <code>-i python3.14t</code> names it "
        f"({_doc('maturin_action', 'its README')}); PyO3 builds free-threaded extensions from 0.23 "
        f"({_doc('pyo3_free_threading', 'PyO3 and free-threading')}).</p>"
        "<p><strong>Building isn't the hard part.</strong> Each extension module must also declare that it can run "
        "without the GIL: in C, the <code>Py_mod_gil</code> slot set to <code>Py_MOD_GIL_NOT_USED</code> (or "
        "<code>PyUnstable_Module_SetGIL()</code> for single-phase initialization); with PyO3, "
        "<code>#[pymodule(gil_used = false)]</code>, which is the default from PyO3 0.28. Without it, importing the "
        "module on free-threaded Python raises a warning and enables the GIL at runtime "
        f"({_doc('cpython_extensions', 'C API extension support for free threading')}). Declare it only once the "
        "module is safe to run without the GIL (its shared state, its use of other libraries). The build lab's "
        "column shows whether importing it kept the GIL off.</p>"
        "<p>A diff here is a suggestion made by reading your configuration, not by running it: check it against "
        "your own release process before you merge it. If something here is wrong, please "
        '<a href="https://github.com/wheelgap/tracker/issues">open an issue</a>.</p></details>'
    )


def _method(data: dict) -> str:
    e = html.escape
    fetched = str(data.get("fetched") or data["generated"])[:10]
    return (
        '<details class="fold" id="method"><summary><h2>How this is worked out, and its limits</h2></summary><ul>'
        f"<li>The packages: the {data['candidates']:,} compiled packages in PyPI's top 5,000 whose latest release "
        "has a wheel for CPython 3.14 (<code>cp314</code>, or <code>abi3</code> from a CPython tag up to 3.14) and "
        "neither a <code>cp314t</code> wheel nor an <code>abi3t</code> one, from the weekly "
        f'<a href="{ROOT}platforms/history/">platform history</a> data; this page covers the top '
        f"{data['top']:,} by downloads. The free-threaded build can't use abi3 wheels: it needs its own "
        f"({_doc('cpython_extensions', 'CPython docs')}).</li>"
        "<li>The repo, how it's found, and the archived, moved, unmaintained and blocked rules are those of the "
        f'<a href="{ROOT}platforms/windows-arm/">Windows on ARM page</a>. Its workflows, pyproject.toml, '
        f"cibuildwheel.toml and Cargo.toml are read at the default branch's latest commit (read {e(fetched)}), "
        "parsed as YAML and TOML, never run.</li>"
        "<li>The build job is one that runs cibuildwheel or maturin-action, in a workflow that publishes to PyPI "
        "if any does; jobs named for tests, nightlies, PyPy and the like are left out when there's another.</li>"
        "<li>cibuildwheel: 3.0.0 added CPython 3.14 behind <code>cpython-prerelease</code>; 3.1.0 and later "
        "build 3.14t by default; 4.0.0 removed the <code>cpython-freethreading</code> enable group "
        f"({_doc('cibuildwheel_changelog', 'changelog')}, {_doc('cibuildwheel_enable', 'options: enable')}). "
        "Already done upstream means the pinned version is 3.1.0 or later (a floating tag such as "
        "<code>v3</code>, or an unpinned install, counts as its newest release) and the build and skip selection "
        "(CIBW_BUILD and CIBW_SKIP in the workflow, or <code>build</code> and <code>skip</code> in "
        "[tool.cibuildwheel]) leaves cp314t in "
        f"({_doc('cibuildwheel_build_skip', 'options: build and skip')}).</li>"
        "<li>maturin-action: already done upstream means its args name a 3.14t interpreter, or pass "
        "<code>--find-interpreter</code> on a Linux runner, with PyO3 0.25 or later (0.23 added free-threaded "
        "builds, 0.25 Python 3.14). A PyO3 build with an abi3 "
        "feature, or an older PyO3, is described in words: PyO3 ignores abi3 (with a warning) when it builds for a "
        f"free-threaded interpreter ({_doc('pyo3_free_threading', 'PyO3')}).</li>"
        "<li>A diff is given only for a clean literal edit: removing the skip patterns that leave out cp314t, adding "
        "<code>cp314t-*</code> next to <code>cp314-*</code> in a build list, or adding <code>python3.14t</code> next "
        "to <code>python3.14</code> in maturin-action's <code>-i</code> list on Linux runners. The edited file must "
        "still parse and load to the original with exactly that change. A comment about free-threading next to "
        "the skip is shown under Check: it often says why. Anything else is described in words.</li>"
        "<li>The limited API: a package whose setup.py, setup.cfg or pyproject.toml declares it "
        "(<code>Py_LIMITED_API</code>, <code>py_limited_api</code>, meson-python's <code>limited-api</code>, "
        "scikit-build-core's <code>wheel.py-api</code>) without a <code>Py_GIL_DISABLED</code> check in that file "
        "gets words, not a diff: the free-threaded build doesn't support the limited API "
        f"({_doc('cpython_extensions', 'CPython docs')}), so it must be turned off there first.</li>"
        "<li>Each repo's pull requests are searched for free-threading in their title or body (free-threaded, "
        "nogil, 3.13t, 3.14t, cp313t, cp314t, Py_GIL_DISABLED and the like). One counts only if it is open, isn't a "
        "draft or a bot's, has a title about free-threading that doesn't name only another version (3.13 or 3.15), "
        "and changes a file the wheel build uses: the workflow of a job that builds the wheels (cibuildwheel, "
        "maturin-action or a custom wheel job), a script that job runs, or the package's build configuration "
        "(pyproject.toml, setup.py, setup.cfg, cibuildwheel.toml, Cargo.toml, CMakeLists.txt, meson.build), or a "
        "file in .github/, ci/, tools/, scripts/ or packaging/ whose path names wheels, free-thread, ft, 314t or "
        "nogil. A change only to tests or other CI doesn't count. When one counts and the finding is a diff, a manual change or a "
        "custom build, the status is &ldquo;open PR upstream&rdquo;; other findings keep their own status. The rest "
        "are listed with a note saying why they don't count, and closed and merged ones are listed only when their "
        "title is "
        "about it.</li>"
        "<li><strong>The lab evidence is the wheelgap build lab building the package's sdist</strong> with pip "
        "on free-threaded CPython 3.14t (Linux x86-64, and windows-11-arm) and importing it, with whether the "
        "import kept the GIL off, not a run of the project's own workflow. Its version may be older than the "
        f'latest; it\'s named when it differs. The results are <a href="{ROOT}data/builds.json">data/builds.json</a>, '
        "read when this page is published.</li>"
        f'<li>The data is <a href="{ROOT}data/upstream-fixes-freethreaded.json">data/upstream-fixes-freethreaded.json'
        '</a> (<code>"schema": 1</code>, <code>"target": "freethreaded"</code>), in the same shape as the Windows on '
        "ARM page's; <code>method</code> repeats these rules. It's refreshed weekly by "
        '<a href="https://github.com/wheelgap/tracker/blob/main/scripts/build_upstream_fixes.py">'
        "scripts/build_upstream_fixes.py</a>, and it's CC0.</li>"
        "</ul></details>"
    )


def _proofs_method() -> str:
    return (
        # Not folded: the "(how)" link above points here, and without a script (these pages' CSP allows none) a link
        # can't open a <details> in every browser.
        '<section aria-labelledby="proofs"><h2 id="proofs">How a proof is run</h2>'
        "<p>A proof runs cibuildwheel with <code>--platform linux --archs x86_64</code> and "
        "<code>CIBW_BUILD=cp314t-*</code> on GitHub's ubuntu-24.04 runner, in the wheelgap tracker's "
        '<a href="https://github.com/wheelgap/tracker/blob/main/.github/workflows/upstream-proof.yml">Upstream proof '
        f"workflow</a>, with {build_windows_arm.SETTINGS}, taken from the one workflow job that runs cibuildwheel for "
        "Linux. A value that uses a workflow expression is left out and named. The proof's cibuildwheel builds 3.14t "
        "by default and refuses the old <code>cpython-freethreading</code> enable group, so that word is left out of "
        "the project's CIBW_ENABLE. It runs at one commit: on the default branch, or the head of an open pull "
        "request.</p>"
        "<p>After the build, in the same job, the cp314t wheel is installed with its dependencies into a fresh "
        "free-threaded 3.14t environment with <code>PYTHON_GIL</code> unset. Its top modules are imported as the "
        "build lab does, then each extension module in a fresh interpreter of its own; the run records how many "
        "extension modules imported, whether any import enabled the GIL (<code>sys._is_gil_enabled()</code>) and "
        "which module did. &ldquo;Keeps the GIL off&rdquo; means every extension module imported and none turned "
        "it on; otherwise the row says how many were measured.</p>"
        "<p>The project's own code runs in the job that writes the result, so a result is what the run reported. "
        "Only runs given a single project are recorded, each checked against the run's plan, the runner GitHub "
        "says it ran on, and the runner's own log of the checkout. A pass means: at that commit, the 3.14t wheels "
        "built on Linux x86-64 and the project's own tests passed; it doesn't review the code, and a later commit "
        "isn't covered.</p>"
        + build_windows_arm.MATURIN_METHOD.format(how=MATURIN_LINUX)
        + "</section>"
    )


def card(
    data: dict, lab: dict[str, dict[str, dict]], proofs: list[dict] | None, timeline: dict
) -> dict:
    """The page's link preview card (build_platform_pages.share_card()): the share of Python extension packages that
    ship a free-threaded build, as the Platform history page shows it, and the open pull requests from this page."""
    proofs = [p for p in proofs or [] if p.get("target") == TARGET]
    records = [build_upstream_fixes.add_lab(dict(r), lab, TARGET) for r in data["packages"]]
    kept, proposed = gil_off_prs(records, proofs)
    rows = [row for row in build_platform_history.valued(timeline["series"]) if row["extensions"]]
    if not rows:
        raise ValueError("the timeline has no month with a Python extension package")
    share = build_platform_history.whole(build_timeline.share(rows[-1], "freethreaded"))
    lines = [f"{proposed:,} of the top {len(records):,} without one {'has' if proposed == 1 else 'have'} an open PR "
             "about it"]  # fmt: skip
    if proofs and proposed:
        lines.append(f"{kept:,} of those kept the GIL off on import in a proof run")
    return build_platform_pages.share_card(
        URL, NAME, f"{share} of top Python extension packages ship a build for it", lines,
        "freethreaded", emphasis=share,
    )


CHECK = build_platform_pages.check_box(
    ROOT, "py=3.14t", "free-threaded Python", "uvx wheelgap requirements.txt -p 3.14t"
)


def page(
    data: dict, lab: dict[str, dict[str, dict]], page_names: set[str], proofs: list[dict] | None = None,
    preview: dict | None = None,
) -> str:
    """share: the page's link preview card (card()), when share_cards.py put its image in the site."""
    e = html.escape
    proofs = [p for p in proofs or [] if p.get("target") == TARGET]
    records = [build_upstream_fixes.add_lab(dict(r), lab, TARGET) for r in data["packages"]]
    counts = build_upstream_fixes.counts(records, TARGET)
    diffs = sum(r["change"] == "diff" for r in records)
    proposed = counts.get("proposed", 0)
    lead = ""
    if proposed:
        lead = (f"{proposed:,} {'has' if proposed == 1 else 'have'} an open pull request about free-threading "
                "that changes the build. ")  # fmt: skip
    lede = (
        f"{data['candidates']:,} compiled packages in PyPI's top 5,000 ship a CPython 3.14 wheel but no free-threaded "
        f"3.14t one. Of the top {len(records):,}, {lead}For each: how it builds its wheels, the change that adds "
        f"cp314t ({diffs:,} {'has' if diffs == 1 else 'have'} a diff), and whether importing it keeps the GIL off, "
        "from the build lab."
    )
    fetched = str(data.get("fetched") or data["generated"])[:10]
    meta = (f'<p class="meta">From the maintainers\' repos as of {e(fetched)} and the build lab\'s results as of '
            f"{e(str(build_windows_arm.lab_updated(lab)) or '–')}.</p>")  # fmt: skip
    content = (
        CHECK
        + '<section aria-labelledby="headline"><h2 id="headline">Where they stand</h2>'
        + _stats(counts)
        + f'<p class="note">Out of the top {len(records):,} by downloads. Each row says what to change: a diff '
        + "where the change is a clean literal edit, otherwise in words, with the upstream pull requests to look at "
        + "first.</p>"
        + _verified_note(records, proofs)
        + "</section>"
        + _maintainers()
        + '<section aria-labelledby="packages"><h2 id="packages">The packages</h2>'
        + build_platform_pages.rows_fold(_table(records, page_names, proofs), len(records))
        + "</section>"
        + _method(data)
        + _proofs_method()
        + f'<p><a href="{ROOT}platforms/windows-arm/">Windows on ARM: where the top Python packages stand</a> · '
        + f'<a href="{ROOT}platforms/history/">Platform history</a> · '
        + f'<a href="{ROOT}platforms/">Wheel coverage by platform</a></p>'
    )
    return build_platform_pages._page(TITLE, lede, meta, content, URL, ROOT, card=preview, crumb=NAME)


def load(
    fixes_path: Path, builds_path: Path, proofs_path: Path | None = None
) -> tuple[dict, dict[str, dict[str, dict]], list[dict]]:
    """The page's data, lab results and proofs, as build() and share_cards.py read them; a fixes file of another shape
    stops with an error."""
    data = build_upstream_fixes.read_json(fixes_path)
    problems = build_upstream_fixes.check(data) if data is not None else ["not a readable JSON file"]
    if not problems and data.get("target") != TARGET:
        problems = ["it isn't the free-threaded file"]
    if problems:
        sys.exit(f"build_free_threaded: {fixes_path}: " + "; ".join(problems[:5]))
    builds = build_upstream_fixes.read_json(builds_path) if builds_path.is_file() else None
    if builds_path.is_file() and builds is None:
        print(f"::warning::build_free_threaded: can't read {builds_path.name}, so the page has no lab results")
    lab = build_upstream_fixes.lab_results(builds, build_upstream_fixes.FT_LAB_TARGETS)
    return data, lab, build_windows_arm.read_proofs(proofs_path)


def build(
    fixes_path: Path, builds_path: Path, coverage_path: Path, site: Path, proofs_path: Path | None = None,
    timeline_path: Path | None = None,
) -> Path:
    data, lab, proofs = load(fixes_path, builds_path, proofs_path)
    scan = json.loads(coverage_path.read_text(encoding="utf-8"))
    page_names = {build_pages.canonical(p["name"]) for p in scan.get("packages", []) if isinstance(p.get("name"), str)}
    out = site / "platforms" / "free-threaded"
    out.mkdir(parents=True, exist_ok=True)
    path = out / "index.html"
    # The page's own link preview, if share_cards.py put its image in the site (it checks the image was drawn from
    # this card); otherwise, or with no usable timeline to say the card's share, the site's og.png.
    preview = None
    if (out / "og.png").is_file() and timeline_path is not None:
        try:
            preview = card(data, lab, proofs, build_platform_history.load(timeline_path))
        except (SystemExit, ValueError, OSError) as error:
            print(f"::warning::build_free_threaded: no link preview card ({error}), so the page uses the site's og.png")
    path.write_text(page(data, lab, page_names, proofs, preview), encoding="utf-8")
    build_campaigns.add_to_sitemap(site, [URL])
    return path


if __name__ == "__main__":
    args = sys.argv[1:]
    options: dict[str, Path | None] = {"--proofs": None, "--timeline": None}
    for flag in options:
        if flag in args:
            at = args.index(flag)
            if at + 1 >= len(args):
                sys.exit(f"build_free_threaded: {flag} needs a path")
            options[flag] = Path(args[at + 1])
            del args[at : at + 2]
    if len(args) != 4:
        sys.exit("usage: build_free_threaded.py FIXES BUILDS COVERAGE SITE [--proofs UPSTREAM_PROOFS] [--timeline TIMELINE]")
    written = build(
        Path(args[0]), Path(args[1]), Path(args[2]), Path(args[3]), options["--proofs"], options["--timeline"]
    )
    print(f"free-threaded fixes: wrote {written}")
