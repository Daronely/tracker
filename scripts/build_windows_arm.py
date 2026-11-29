"""Publish the "Windows on ARM: where the top Python packages stand" page from data/upstream-fixes.json (build_upstream_fixes.py,
refreshed weekly by upstream-fixes.yml) and the build lab's data/builds.json.

    python3 scripts/build_windows_arm.py data/upstream-fixes.json data/builds.json data/coverage.json _site

Writes <site>/platforms/windows-arm/index.html and adds it to <site>/sitemap.xml, so run it after build_pages.py,
which writes the sitemap, and before build_platform_history.py and build_platform_pages.py, which link the page once
it exists. The lab evidence, and so each package's status, is read from builds.json now, not from when the fixes
were found, so a lab run shows on the next publish. Plain HTML, no JavaScript, under the site's usual CSP; every
value from the file (upstream text included) is escaped. A file of another shape stops with an error, so the publish
step can warn and leave the page out.
"""

from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

if __package__:  # imported as scripts.build_windows_arm (the tests)
    from . import build_campaigns, build_pages, build_platform_pages, build_upstream_fixes, record_proofs
else:
    import build_campaigns
    import build_pages
    import build_platform_pages
    import build_upstream_fixes
    import record_proofs

BASE = build_pages.BASE_URL
URL = f"{BASE}platforms/windows-arm/"
ROOT = "../../"
NAME = "Windows on ARM"  # the page's short name: its breadcrumb and its link preview card
TITLE = f"{NAME}: where the top Python packages stand"
STATUSES = build_upstream_fixes.STATUSES
# The badge colour of each status, from the site's result colours.
BADGES = {
    "ready": "s-wheel",
    "ready-untested": "s-bundled",
    "lab-failed": "s-missing",
    "proposed": "s-proposed",
    "done-upstream": "s-wheel",
    "released-elsewhere": "s-bundled",
    "manual": "s-source",
    "custom": "s-unknown",
    "unmaintained": "s-unknown",
    "not-linked": "s-unknown",
    "blocked": "s-unknown",
    "not-checked": "s-unknown",
}
EXPLAIN = {
    "ready": "a diff, and the lab built and imported it on windows-11-arm",
    "ready-untested": "a diff; no lab result for it yet",
    "lab-failed": "a diff, but the lab's build on windows-11-arm failed",
    "proposed": "an open pull request upstream already proposes Windows on ARM: review or help that one",
    "done-upstream": "a wheel build on the default branch already targets Windows on ARM; the latest PyPI release doesn't have it",
    "released-elsewhere": "win_arm64 wheels are published on another index (download.pytorch.org), not on PyPI",
    "manual": "the change isn't a clean insertion: described in words",
    "custom": "wheels aren't built with cibuildwheel or maturin-action",
    "unmaintained": "the README says so, or no pushes for 18 months and no maintainer comment for a year",
    "not-linked": "PyPI's project URLs don't name a GitHub repo, so none was read",
    "blocked": "CUDA 12 builds (CUDA 13 has Windows on ARM), closed-source vendor builds, archived repos",
    "not-checked": "the repo couldn't be read this time",
}


def _link(url: object, text: str) -> str:
    e = html.escape
    if isinstance(url, str) and build_upstream_fixes.SAFE_LINK.fullmatch(url):
        return f'<a href="{e(url, quote=True)}">{e(text)}</a>'
    return e(text)


def _doc(key: str, text: str) -> str:
    """A link to one of build_upstream_fixes.SOURCES, the docs this page's method cites (constants, not data)."""
    return f'<a href="{html.escape(build_upstream_fixes.SOURCES[key], quote=True)}">{html.escape(text)}</a>'


def _name(name: str, page_names: set[str]) -> str:
    e = html.escape
    slug = build_pages.canonical(name)
    if build_pages.SAFE_NAME.fullmatch(slug) and slug in page_names:
        return f'<a href="{ROOT}p/{e(slug)}/">{e(name)}</a>'
    return e(name)


def diff_html(diff: str) -> str:
    """A unified diff in a <pre>, escaped, with added and removed lines marked."""
    e = html.escape
    out = []
    for line in diff.rstrip("\n").split("\n"):
        if line.startswith(("+++", "---")):
            out.append(f'<span class="d-file">{e(line)}</span>')
        elif line.startswith("+"):
            out.append(f'<span class="d-add">{e(line)}</span>')
        elif line.startswith("-"):
            out.append(f'<span class="d-del">{e(line)}</span>')
        elif line.startswith("@@"):
            out.append(f'<span class="d-hunk">{e(line)}</span>')
        else:
            out.append(e(line))
    return '<pre class="diff"><code>' + "\n".join(out) + "</code></pre>"


def _lab_cell(record: dict) -> str:
    e = html.escape
    parts = []
    for target in build_upstream_fixes.LAB_TARGETS:
        lab = record["lab"].get(target)
        python = target.split()[0]
        if lab is None:
            parts.append(f'<span class="lab-line">{e(python)}: no result yet</span>')
            continue
        version = "" if lab["version"] == record["version"] else f" ({e(str(lab['version']))})"
        log = f" · {_link(lab['log'], 'log')}" if lab.get("log") else ""
        parts.append(f'<span class="lab-line">{e(python)}{version}: {e(lab["verdict"])}{log}</span>')
    return "".join(parts)


def prose(text: str) -> str:
    """Escaped text with its `backquoted` parts as <code> (the quotes and what's in them are escaped first)."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(text))


def _change_cell(record: dict) -> str:
    e = html.escape
    parts = [f"<p>{prose(record['summary'])}</p>"] if record["summary"] else []
    if record.get("workflow") and record.get("workflow_url"):
        parts.append(f'<p class="fix-file">{_link(record["workflow_url"], record["workflow"])}</p>')
    if record.get("diff"):
        added = sum(1 for line in record["diff"].split("\n") if line.startswith("+") and not line.startswith("+++"))
        removed = sum(1 for line in record["diff"].split("\n") if line.startswith("-") and not line.startswith("---"))

        def lines(n: int) -> str:
            return f"{n} line{'s' * (n != 1)}"

        changed, extra = min(added, removed), max(added - removed, 0)
        size = ", ".join(
            ([f"{lines(changed)} changed"] if changed else []) + ([f"{lines(extra)} added"] if extra else [])
        )
        parts.append(f"<details><summary>The diff ({size})</summary>{diff_html(record['diff'])}</details>")
    if record.get("evidence"):
        items = "".join(
            f"<li>{_link(item['url'], str(item.get('path', '')) + (':' + str(item['line']) if item.get('line') else ''))}: "
            f"<code>{e(str(item.get('text', '')))}</code></li>"
            for item in record["evidence"][:5]
        )
        parts.append(f"<details><summary>Where</summary><ul>{items}</ul></details>")
    notes = [str(n) for n in record.get("notes") or []]
    if notes:
        parts.append(
            "<details><summary>Check</summary><ul>" + "".join(f"<li>{prose(n)}</li>" for n in notes) + "</ul></details>"
        )
    related = record.get("related") or []
    if related:
        items = "".join(
            f'<li>{_link(r["url"], r["title"])} <span class="rel-state">({e(str(r.get("kind", "")))}, '
            f"{e(str(r.get('state', '')))})</span></li>"
            for r in related
        )
        parts.append(f'<details{" open" if any(r.get("state") == "open" for r in related) else ""}>'
                     f"<summary>Upstream issues and pull requests</summary><ul>{items}</ul></details>")  # fmt: skip
    return "".join(parts)


def _builder(record: dict) -> str:
    e = html.escape
    builder = record.get("builder")
    if not builder:
        return "–"
    version = record.get("builder_version")
    text = e(builder)
    if version:
        text += f' <span class="ver">{e(str(version))}</span>'
    if record.get("needs_builder"):
        text += f'<span class="bver">needs ≥ {e(str(record["needs_builder"]))}</span>'
    return text


def open_prs(record: dict) -> list[int]:
    """The numbers of the open pull requests about Windows on ARM linked from a package's row."""
    numbers = []
    for r in build_upstream_fixes.open_pull_requests(record.get("related")):
        match = re.search(r"/pull/(\d+)$", str(r.get("url") or ""))
        if match:
            numbers.append(int(match.group(1)))
    return numbers


def proofs_for(record: dict, proofs: list[dict], target: str = "win_arm64") -> list[dict]:
    """The proof runs for this target that speak for this row: one per open PR linked from it, and the newest on its
    default branch. A proof whose PR record_proofs.py has since marked closed or merged (`pr_state`) isn't live."""
    repo = str(record.get("repo") or "").lower()
    if not repo:
        return []
    mine = [p for p in proofs if p["repo"].lower() == repo and p.get("target", "win_arm64") == target
            and not p.get("pr_state")]  # fmt: skip
    out = [p for p in mine if p["pr"] in open_prs(record)]
    branch = sorted((p for p in mine if p["pr"] is None), key=lambda p: (p["date"], p["run_id"]))
    return sorted(out, key=lambda p: p["pr"]) + branch[-1:]


SETTINGS = (
    "the project's own cibuildwheel settings (pyproject, cibuildwheel.toml and the CIBW_ variables in its workflow; "
    "other workflow steps aren't run)"
)


# The lede counts cibuildwheel and maturin proofs together, so it names both; SETTINGS is the cibuildwheel method's.
LEDE_SETTINGS = "the project's own build settings (its cibuildwheel or maturin configuration; other workflow steps aren't run)"

MATURIN_TESTS = "tests not run for maturin projects"


def maturin_words(proof: dict, built: str) -> str:
    """A maturin proof in a few words: it built (tests aren't run for maturin projects) or it didn't build with its
    maturin settings alone, naming the before-script-linux it didn't run when the project has one (Linux only)."""
    if proof["outcome"] == "built":
        return f"{built} with maturin ({MATURIN_TESTS})"
    linux = proof.get("target") == "freethreaded"
    unrun = linux and "before-script-linux" in proof["workflow_inputs_unused"]
    skipped = ", before-script-linux not run" if unrun else ""
    return f"didn't build with its maturin settings alone{skipped}"


def proof_words(proof: dict) -> str:
    """What a proof run reported, in a few words. A failed build is evidence about the project's cibuildwheel (or
    maturin) settings run on their own (its workflow may set things up first), so it never says the PR or project
    fails."""
    if proof.get("builder") == "maturin":
        return maturin_words(proof, "built")
    if proof.get("note") == "subfolder":
        return "not tested: the package is in a subfolder"
    if proof["outcome"] == "tests failed":
        return "built, but its test step failed on ARM64"
    if proof["outcome"] == "built":
        if proof["tests_passed"]:
            count = re.search(r"(\d+) passed", proof.get("tests_summary") or "")
            return "built, and its own tests passed" + (f" ({count.group(1)} passed)" if count else "")
        if proof["tests_ran"]:
            return "built, but its test step failed on ARM64"
        if any(name.startswith("CIBW_TEST") for name in proof.get("skipped_env") or []):
            return "built; tests not run (its test-command uses a workflow expression we can't evaluate)"
        return "built; tests not run (no test-command found in its pyproject, cibuildwheel.toml or workflow)"
    return "didn't build with its cibuildwheel settings alone"


def ended_proof_lines(record: dict, proofs: list[dict], target: str = "win_arm64") -> list[str]:
    """For a row's linked pull requests that record_proofs.py has marked closed or merged since their proof ran: one
    line each saying so, in place of the proof's result, which no longer speaks for an open PR."""
    repo = str(record.get("repo") or "").lower()
    linked = {r.get("number") for r in record.get("related") or [] if r.get("kind") == "pull request"}
    mine = [p for p in proofs if p["repo"].lower() == repo and p.get("target", "win_arm64") == target]
    ended = sorted((p for p in mine if p.get("pr_state") in ("closed", "merged") and p["pr"] in linked),
                   key=lambda p: p["pr"])  # fmt: skip
    return [
        f'<span class="lab-line">PR #{p["pr"]}: {html.escape(p["pr_state"])} since its proof '
        f'({_link(p["run_url"], "run")}, {html.escape(p["date"][:10])})</span>'
        for p in ended
    ]


def _proof_cell(record: dict, proofs: list[dict]) -> str:
    e = html.escape
    lines = []
    for proof in proofs_for(record, proofs):
        where = f"PR #{proof['pr']}" if proof["pr"] else f"default branch at {proof['sha'][:7]}"
        lines.append(
            f'<span class="lab-line">{e(where)}: {e(proof_words(proof))} ({_link(proof["run_url"], "run")}, '
            f"{e(proof['date'][:10])})</span>"
        )
    return "".join(lines + ended_proof_lines(record, proofs)) or "–"


def built_prs(records: list[dict], proofs: list[dict]) -> tuple[int, int, int]:
    """For the packages whose status is "open PR upstream": (how many, how many have a linked open PR whose proof
    built, how many have one whose proof built and passed the project's own tests)."""
    proposed = [r for r in records if r["status"] == "proposed"]
    built = passed = 0
    for record in proposed:
        mine = [p for p in proofs_for(record, proofs) if p["pr"] and p["outcome"] == "built"]
        built += bool(mine)
        passed += any(p["tests_passed"] for p in mine)
    return len(proposed), built, passed


def verified_prs(records: list[dict], proofs: list[dict]) -> tuple[int, int]:
    """(open Windows on ARM pull requests linked on the page whose proof built and passed the project's own tests,
    open Windows on ARM pull requests linked on the page)."""
    linked = {(str(r.get("repo") or "").lower(), n) for r in records if r.get("repo") for n in open_prs(r)}
    passed = {(p["repo"].lower(), p["pr"]) for p in proofs if p["pr"] and p["outcome"] == "built" and p["tests_passed"]
              and p.get("target", "win_arm64") == "win_arm64" and not p.get("pr_state")}
    return len(linked & passed), len(linked)


def _table(records: list[dict], page_names: set[str], proofs: list[dict] | None = None) -> str:
    e = html.escape
    order = list(STATUSES)
    rows = sorted(records, key=lambda r: (order.index(r["status"]), r["rank"]))
    body = []
    for r in rows:
        repo = _link(r["repo_url"], r["repo"]) if r.get("repo") else "–"
        body.append(
            f'<tr id="{e(build_pages.canonical(r["name"]))}"><td>{r["rank"]:,}</td>'
            f'<td>{_name(r["name"], page_names)} <span class="ver">{e(r["version"])}</span>'
            f'<span class="lab-line">{repo}</span><span class="lab-line">{_builder(r)}</span></td>'
            f'<td><span class="status {BADGES[r["status"]]}">{e(STATUSES[r["status"]])}</span></td>'
            + (f"<td>{_proof_cell(r, proofs)}</td>" if proofs else "")
            + f"<td>{_lab_cell(r)}</td>"
            + f"<td>{_change_cell(r)}</td></tr>"
        )
    return (
        f"{build_campaigns.table_open('Packages with a Windows x64 wheel and no Windows on ARM wheel', 'caption-fixes', 'matrix fixes')}"
        '<thead><tr><th scope="col">Rank</th><th scope="col">Package, repo and builder</th>'
        '<th scope="col">Status</th>'
        + ('<th scope="col">Proof on windows-11-arm</th>' if proofs else "")
        + '<th scope="col">Build lab on windows-11-arm</th><th scope="col">The change</th></tr></thead>'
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
        "<p>Your package already ships Windows wheels, so adding Windows on ARM is usually a change to the job that "
        "builds them: run it once more on GitHub's <code>windows-11-arm</code> runner, which is an ARM64 machine, "
        "so the wheels are built and tested natively. With cibuildwheel, add <code>windows-11-arm</code> next to "
        "<code>windows-latest</code> in the job's runner list; its default archs (<code>auto</code>) build ARM64 "
        "there and stay AMD64 (and x86) on the x64 runner. With maturin-action, add a matrix entry with "
        "<code>runner: windows-11-arm</code> and <code>target: aarch64</code> next to your x64 one, as "
        "<code>maturin generate-ci github</code> now writes. Your release job then uploads the new "
        "<code>win_arm64</code> wheels with the rest.</p>"
        "<p>A diff here is a suggestion made by reading your workflow, not by running it: check it against your "
        "own release process (tests, native dependencies, signing, upload) before you merge it. If something here "
        'is wrong, please <a href="https://github.com/wheelgap/tracker/issues">open an issue</a>.</p></details>'
    )


def _method(data: dict) -> str:
    e = html.escape
    fetched = str(data.get("fetched") or data["generated"])[:10]
    return (
        '<details class="fold" id="method"><summary><h2>How this is worked out, and its limits</h2></summary><ul>'
        f"<li>The packages: the {data['candidates']:,} compiled packages in PyPI's top 5,000 whose latest release "
        f"has a win_amd64 wheel and no win_arm64 one, from the weekly "
        f'<a href="{ROOT}platforms/history/">platform history</a> data; this page covers the top '
        f"{data['top']:,} by downloads.</li>"
        "<li>Blocked, from PyPI's own data: a CUDA 12 package (<code>-cu12</code>) whose CUDA 13 counterpart ships "
        "a win_arm64 wheel, since NVIDIA builds Windows on ARM for CUDA 13 only; and a closed-source vendor build "
        "(a proprietary licence on PyPI), which only its publisher can add. An archived repo that names no new home is "
        "blocked too.</li>"
        "<li>Released elsewhere: a PyTorch project whose win_arm64 wheels for the latest release series are on "
        f"{_doc('pytorch_index', 'download.pytorch.org')} but not on PyPI.</li>"
        "<li>The repo is the GitHub repo the package's PyPI project URLs (Source, Repository, Code, Homepage, "
        "Download) point at, only when they all name the same one, or, for a few packages PyPI doesn't link, one from "
        "a short list checked by hand (the row says so). Otherwise the row says the repo isn't linked on PyPI, which "
        "doesn't mean there is none. An archived repo whose description or README names its new GitHub home is "
        "followed there, reading only the workflows that name the package. Its workflows, pyproject.toml and "
        f"cibuildwheel.toml are read at the default branch's latest commit (read {e(fetched)}; each diff names the file "
        "at that commit). They are parsed as YAML and TOML, never run.</li>"
        "<li>Unmaintained: the README's opening says the project is unmaintained or deprecated, or nothing has been "
        "pushed for 18 months, no maintainer has commented on an issue or pull request in a year, and no pull request "
        "about Windows on ARM is open. No change is suggested for it.</li>"
        "<li>Already done upstream needs a wheel build's configuration (its runners, matrix, or builder inputs and "
        "settings) to target Windows on ARM; a script line, a step name or an upload step doesn't count.</li>"
        "<li>Each repo's issues and pull requests are searched by title for Windows on ARM. If one of its pull "
        "requests is open, isn't a draft or a bot's, and changes a file the wheel build uses (the workflow of a job "
        "that builds the wheels, whether with cibuildwheel, maturin-action or a custom job; a script that job runs; "
        "the package's build configuration: pyproject.toml, setup.py, setup.cfg, cibuildwheel.toml, Cargo.toml, "
        "CMakeLists.txt, meson.build; or a file in .github/, ci/, tools/, scripts/ or packaging/ whose path names "
        "wheels, or arm64 or aarch64 together with win or windows, such as a new workflow this check couldn't read "
        "on the default branch), and the "
        "finding is a diff, a manual change or a custom build, the status is &ldquo;open PR "
        "upstream&rdquo;: review or help that one rather than open another. An already-done, released-elsewhere, "
        "blocked or unmaintained finding keeps its own status. Closed and merged ones are listed too, and named under "
        "Check.</li>"
        "<li>A diff is given only when it's a clean insertion into a literal list, and the edited file still parses "
        "and loads to the original plus that one item. It isn't given when cibuildwheel's Windows archs or build "
        "selection leave out ARM64, a Windows setting or step names x64, a step runs only on the x64 runner, both "
        "Windows jobs would upload an artifact of the same name, or the Windows build is a separate job or a matrix "
        "include entry: those are described in words instead.</li>"
        f"<li>cibuildwheel: on a Windows ARM64 runner, <code>archs</code> <code>auto</code>, <code>auto64</code> and "
        f"<code>native</code> all mean ARM64, and on an Intel 64-bit Windows runner <code>auto</code> is AMD64 and x86 "
        f"and <code>auto64</code> is AMD64 ({_doc('cibuildwheel_archs', 'options: archs')}). ARM64 wheels can be "
        f"cross-compiled on an x64 runner, but only a native ARM64 runner tests them "
        f"({_doc('cibuildwheel_platforms', 'platforms: Windows ARM64 builds')}), and the docs still call Windows "
        f"arm64 support experimental ({_doc('cibuildwheel_build_identifiers', 'build identifiers')}). Building "
        f"on a Windows ARM64 machine has been supported since v2.3.0 ({_doc('cibuildwheel_changelog', 'changelog')}"
        f"), and the docs' GitHub Actions example lists <code>windows-11-arm</code> from v3.0.1 "
        f"({_doc('cibuildwheel_docs_pr', 'pypa/cibuildwheel#2468')}, "
        f"{_doc('cibuildwheel_example', 'the example')}), so a pin older than 3.0.1 is marked "
        "a change that also needs a cibuildwheel update, described in words rather than diffed.</li>"
        f"<li>maturin-action: its README has no Windows on ARM example, so the entry follows "
        f"{_doc('maturin_generate_ci', 'the workflow maturin generate-ci writes')}: <code>runner: "
        "windows-11-arm</code>, <code>target: aarch64</code> and, where the entries set setup-python's "
        "architecture, <code>python_arch: arm64</code>.</li>"
        "<li><strong>The lab evidence is the wheelgap build lab building the package's sdist</strong> with pip on "
        "GitHub's windows-11-arm runner and importing it (Python 3.14, and free-threaded 3.14t), not a run of the "
        "project's own workflow or cibuildwheel config: a package can build there and still fail in its own release "
        "job, or the other way round. Its version may be older than the latest; it's named when it differs. The "
        f'results are <a href="{ROOT}data/builds.json">data/builds.json</a>, read when this page is published.</li>'
        "<li><strong>A diff is a suggestion</strong>: it changes your release workflow, so check it against your "
        "own release process. An already-done entry means the default branch builds Windows on ARM and the latest "
        "release on PyPI doesn't have it yet.</li>"
        f'<li>The data is <a href="{ROOT}data/upstream-fixes.json">data/upstream-fixes.json</a> '
        '(<code>"schema": 1</code>): per package its <code>repo</code>, the commit <code>sha</code>, '
        "<code>workflow</code>, <code>builder</code>, <code>change</code> (the upstream finding), <code>status</code>, "
        "<code>summary</code>, <code>diff</code>, <code>evidence</code> and <code>related</code> links, and "
        "<code>lab</code>; <code>method</code> repeats these rules. It's refreshed weekly by "
        '<a href="https://github.com/wheelgap/tracker/blob/main/scripts/build_upstream_fixes.py">'
        "scripts/build_upstream_fixes.py</a>, and it's CC0.</li>"
        "</ul></details>"
    )


def _verified_note(records: list[dict], proofs: list[dict]) -> str:
    verified, linked = verified_prs(records, proofs)
    if not linked or not proofs:
        return ""
    return (
        f'<p class="note"><strong>{verified:,} of the {linked:,} open Windows on ARM pull requests</strong> linked '
        "here built and passed the project's own tests on a real windows-11-arm runner, as the run reported "
        '(<a href="#proofs">how</a>).</p>'
    )


def card(data: dict, lab: dict[str, dict[str, dict]], proofs: list[dict] | None = None) -> dict:
    """The page's link preview card (build_platform_pages.share_card()): the lede's numbers, worked out the same way."""
    proofs = proofs or []
    records = [build_upstream_fixes.add_lab(dict(r), lab) for r in data["packages"]]
    proposed, built, passed = built_prs(records, proofs)
    lines = []
    if built:
        lines.append(f"{built:,} {'builds' if built == 1 else 'build'} on a real Windows ARM runner · {passed:,} "
                     f"{'passes its' if passed == 1 else 'pass their'} own tests")  # fmt: skip
    return build_platform_pages.share_card(
        URL, NAME,
        f"{proposed:,} of the top {len(records):,} Python packages missing it {'has' if proposed == 1 else 'have'} an "
        "open PR to add it",
        lines, "win_arm64", emphasis=f"{proposed:,}",
    )  # fmt: skip


CHECK = build_platform_pages.check_box(ROOT, "t=win-arm64", "Windows on ARM", "uvx wheelgap requirements.txt -t win-arm64")


def page(
    data: dict, lab: dict[str, dict[str, dict]], page_names: set[str], proofs: list[dict] | None = None,
    free_threaded: bool = False, preview: dict | None = None,
) -> str:
    """free_threaded: link the free-threaded page (build_free_threaded.py), which the publish step builds first.
    preview: the page's link preview card (card()), when share_cards.py put its image in the site."""
    e = html.escape
    proofs = proofs or []
    records = [build_upstream_fixes.add_lab(dict(r), lab) for r in data["packages"]]
    counts = build_upstream_fixes.counts(records)
    diffs = sum(r["change"] == "diff" for r in records)
    proposed, built, passed = built_prs(records, proofs)
    lead = ""
    if proposed:
        lead = f"{proposed:,} {'has' if proposed == 1 else 'have'} an open pull request that adds it"
        if built:
            lead += (f"; {built:,} of those {'builds' if built == 1 else 'build'} on a real windows-11-arm runner "
                     f"with {LEDE_SETTINGS}, and {passed:,} of those {'passes its' if passed == 1 else 'pass their'} own "
                     "tests there, as the run reported")  # fmt: skip
        lead += ". "
    lede = (
        f"{data['candidates']:,} compiled packages in PyPI's top 5,000 ship a Windows x64 wheel but no Windows on ARM "
        f"one. Of the top {len(records):,}, {lead}For each: how it builds its wheels, the change that adds win_arm64 "
        f"({diffs:,} {'has' if diffs == 1 else 'have'} a diff), and the build evidence from windows-11-arm."
    )
    fetched = str(data.get("fetched") or data["generated"])[:10]
    meta = (f'<p class="meta">From the maintainers\' repos as of {e(fetched)} and the build lab\'s results as of '
            f"{e(str(lab_updated(lab)) or '–')}.</p>")  # fmt: skip
    content = (
        CHECK
        + '<section aria-labelledby="headline"><h2 id="headline">Where they stand</h2>'
        + _stats(counts)
        + '<p class="note">Out of the top '
        + f"{len(records):,} by downloads. Each row says what to change: a diff where the change is a clean "
        + "insertion, otherwise in words, with the upstream pull requests to look at first.</p>"
        + _verified_note(records, proofs)
        + "</section>"
        + _maintainers()
        + '<section aria-labelledby="packages"><h2 id="packages">The packages</h2>'
        + build_platform_pages.rows_fold(_table(records, page_names, proofs), len(records))
        + "</section>"
        + _method(data)
        + _proofs_method()
        + f'<p><a href="{ROOT}platforms/win-arm64/">Windows ARM64 today</a>, from the nightly scan · '
        + (f'<a href="{ROOT}platforms/free-threaded/">Free-threaded Python: where the top packages stand</a> · '
           if free_threaded else "")
        + f'<a href="{ROOT}platforms/">Wheel coverage by platform</a></p>'
    )
    return build_platform_pages._page(TITLE, lede, meta, content, URL, ROOT, card=preview, crumb=NAME)


def _proofs_method() -> str:
    return (
        # Not folded: the "(how)" link above points here, and without a script (these pages' CSP allows none) a link
        # can't open a <details> in every browser.
        '<section aria-labelledby="proofs"><h2 id="proofs">How a proof is run</h2>'
        "<p>A proof runs cibuildwheel with <code>--archs ARM64</code> on GitHub's windows-11-arm runner, in the "
        "wheelgap tracker's "
        '<a href="https://github.com/wheelgap/tracker/blob/main/.github/workflows/upstream-proof.yml">Upstream proof '
        f"workflow</a>, with {SETTINGS}. Those variables come from the one workflow job that runs cibuildwheel (the "
        "workflow's, the job's and that step's <code>env</code>, in that order); a value that uses a workflow "
        "expression can't be evaluated there, so it's left out and named. The build selection stays CPython 3.13 "
        "and 3.14, and the architecture ARM64. It runs at one commit: on the project's default branch, or the head "
        "of an open pull request (the workflow checks the commit is that pull request's head).</p>"
        "<p>The project's own build and test code runs in the job that writes the result, so a result is what the "
        "run reported, not something checked independently. That's why only runs given a single project are "
        "recorded, so no project's result can speak for another; each is checked against the run's plan and the "
        "runner's own log of the checkout before it's added to "
        f'<a href="{ROOT}data/upstream-proofs.json">data/upstream-proofs.json</a>.</p>'
        "<p>What a pass means: at that commit, the wheels built and the project's own tests passed, for CPython 3.13 "
        "and 3.14 only. It doesn't review the pull request's code, and a later commit isn't covered. A build that "
        "fails may need steps the project's workflow runs before cibuildwheel, which a proof doesn't run.</p>"
        f"{MATURIN_METHOD.format(how=MATURIN_WINDOWS)}"
        "</section>"
    )


# The maturin paragraph of both pages' "How a proof is run", with the build on that page's runner.
MATURIN_METHOD = (
    "<p>For a project whose wheels are built with maturin (PyO3/maturin-action), a proof runs "
    "<code>maturin build --release</code> instead: {how}. It uses the project's own maturin-action settings from the "
    "one workflow job that builds its wheels for that platform: its <code>args</code>, each flag checked against an "
    "allowlist (the interpreters, <code>--out</code> and <code>--target</code> are the proof's), its "
    "<code>working-directory</code> and <code>rust-toolchain</code>, and its build-related env (RUSTFLAGS, CARGO_, "
    "PYO3_ and MATURIN_ variables); a value with a workflow expression is left out and named. Rust comes from the "
    "official rustup-init, pinned by version and checksum, and maturin is pinned too. maturin has no test-command, "
    "and a proof doesn't run the project's other workflow steps, so a maturin proof says whether the wheels built "
    "(tests not run for maturin projects).</p>"
)
MATURIN_WINDOWS = "built natively for aarch64-pc-windows-msvc on windows-11-arm, for arm64 CPython 3.13 and 3.14"


def lab_updated(lab: dict[str, dict[str, dict]]) -> str:
    dates = [str(r.get("date")) for targets in lab.values() for r in targets.values() if r.get("date")]
    return max(dates) if dates else ""


def read_proofs(path: Path | None) -> list[dict]:
    """data/upstream-proofs.json's records (record_proofs.py), or [] with a warning when it can't be used."""
    if path is None or not path.is_file():
        return []
    data = build_upstream_fixes.read_json(path)
    problems = record_proofs.check(data) if data is not None else ["not a readable JSON file"]
    if problems:
        print(f"::warning::build_windows_arm: {path.name} isn't usable ({problems[0]}), so the page shows no proofs")
        return []
    return data["proofs"]


def load(
    fixes_path: Path, builds_path: Path, proofs_path: Path | None = None
) -> tuple[dict, dict[str, dict[str, dict]], list[dict]]:
    """The page's data, lab results and proofs, as build() and share_cards.py read them; a fixes file of another shape
    stops with an error."""
    data = build_upstream_fixes.read_json(fixes_path)
    problems = build_upstream_fixes.check(data) if data is not None else ["not a readable JSON file"]
    if not problems and "target" in data:
        problems = ["it isn't the Windows on ARM file"]
    if problems:
        sys.exit(f"build_windows_arm: {fixes_path}: " + "; ".join(problems[:5]))
    builds = build_upstream_fixes.read_json(builds_path) if builds_path.is_file() else None
    if builds_path.is_file() and builds is None:
        print(f"::warning::build_windows_arm: can't read {builds_path.name}, so the page has no lab results")
    return data, build_upstream_fixes.lab_results(builds), read_proofs(proofs_path)


def build(
    fixes_path: Path, builds_path: Path, coverage_path: Path, site: Path, proofs_path: Path | None = None
) -> Path:
    data, lab, proofs = load(fixes_path, builds_path, proofs_path)
    scan = json.loads(coverage_path.read_text(encoding="utf-8"))
    page_names = {build_pages.canonical(p["name"]) for p in scan.get("packages", []) if isinstance(p.get("name"), str)}
    out = site / "platforms" / "windows-arm"
    out.mkdir(parents=True, exist_ok=True)
    path = out / "index.html"
    free_threaded = (site / "platforms" / "free-threaded" / "index.html").is_file()
    # The page's own link preview, if share_cards.py put its image in the site (it checks the image was drawn from
    # this card); otherwise the site's og.png.
    preview = card(data, lab, proofs) if (out / "og.png").is_file() else None
    path.write_text(page(data, lab, page_names, proofs, free_threaded, preview), encoding="utf-8")
    build_campaigns.add_to_sitemap(site, [URL])
    return path


if __name__ == "__main__":
    args = sys.argv[1:]
    proofs_arg = None
    if "--proofs" in args:
        at = args.index("--proofs")
        if at + 1 >= len(args):
            sys.exit("build_windows_arm: --proofs needs a path")
        proofs_arg = Path(args[at + 1])
        del args[at : at + 2]
    if len(args) != 4:
        sys.exit("usage: build_windows_arm.py UPSTREAM_FIXES BUILDS COVERAGE SITE [--proofs UPSTREAM_PROOFS]")
    written = build(Path(args[0]), Path(args[1]), Path(args[2]), Path(args[3]), proofs_arg)
    print(f"windows on arm fixes: wrote {written}")
