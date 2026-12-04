"""Publish the Lockdown page from data/lockdown.json (lockdown_projects.py): for well-known open-source projects, what
`wheelgap lockdown` finds in their committed uv.lock. How many packages are locked, which must still build from source
(the allowlist), whether uv's `no-build = true` plus that list covers every install, and the packages that have a
wheel on some targets but build on others, with the way out wheelgap gives.

    python3 scripts/build_lockdown_page.py data/lockdown.json _site

Writes <site>/lockdown/index.html and adds it to <site>/sitemap.xml, so run it after build_pages.py, which writes the
sitemap, and before build_install_builds.py and build_platform_pages.py, which link it once it's built. Plain HTML,
no JavaScript, under the site's usual CSP; every value from the file is escaped. A file that fails check_lockdown.py
stops with an error, so the publish step can warn and leave the page out.
"""

from __future__ import annotations

import html
import json
import sys
from pathlib import Path

if __package__:  # imported as scripts.build_lockdown_page (the tests)
    from . import build_campaigns, build_pages, check_lockdown
else:
    import build_campaigns
    import build_pages
    import check_lockdown

BASE = build_pages.BASE_URL
URL = f"{BASE}lockdown/"
ROOT = "../"
TITLE = "Refusing install-time builds on popular Python projects"
FEW = 2  # "at most this many exceptions", in the lede
OWN_PROJECT = "uvx wheelgap@latest lockdown uv.lock"
# A dated, one-off check (by hand, on 3 Dec 2026): the nightly run doesn't ask uv again.
UV_CHECK = (
    "On 3 Dec 2026, that day's answers were checked against uv itself (<code>uv pip install --dry-run --no-build</code> "
    "on {targets}): no disagreements. The nightly run doesn't repeat this check."
)
REASONS = {
    "no_newer_release": "no newer release has a wheel there",
    "loses_wheel": "every newer release with a wheel there drops one it has elsewhere",
    "not_looked_up": "its releases couldn't be looked up",
    "no_binary": "it's set to never use a wheel",
    "uv_may_fork": "uv may lock a release per Python; try uv lock --upgrade-package",
    "held_back": "another requirement holds back the release with the wheel",
}


def platform(target: str) -> str:
    return build_pages.PLATFORM_NAMES.get(target, target)


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _date(when: str) -> str:
    return when[:10]


def _allowed(a: dict, targets: list[str]) -> str:
    """One package that must build: its name, and where it builds when that isn't every target."""
    e = html.escape
    if a["source"]:
        return f"{e(a['name'])} ({e(a['source'])})"
    if a["builds_on"] and set(a["builds_on"]) != set(targets):
        return f"{e(a['name'])} ({e(', '.join(platform(t) for t in a['builds_on']))} only)"
    return e(a["name"])


def _way_out(s: dict) -> str:
    """What gets a split package off source builds: wheelgap's fix per target, the targets with the same fix together."""
    e = html.escape
    groups: dict[str, list[str]] = {}
    for w in s["way_out"]:
        if w["kind"] == "upgrade" and w["version"]:
            fix = f"upgrade to {e(w['version'])}"
        elif w["kind"] == "gap_wheel" and w["wheel"]:
            fix = "an unofficial gap wheel"
        else:
            fix = f"no fix ({e(REASONS.get(w['reason'] or '', 'none known'))})"
        groups.setdefault(fix, []).append(platform(w["target"]))
    if not groups:
        return "no fix looked up"
    if len(groups) == 1:
        return next(iter(groups))
    return "; ".join(f"{fix} for {e(_join(where))}" for fix, where in groups.items())


def _split(s: dict) -> str:
    e = html.escape
    where = _join([platform(t) for t in s["builds_on"]])
    return f"{e(s['name'])} builds on {e(where)}: {_way_out(s)}"


def _status(p: dict) -> str:
    e = html.escape
    if p["sha"] is None:
        return f"Couldn't check: {e(p['error'] or '')}"
    if p["complete"]:
        text = "Complete"
    else:
        reasons = []
        if p["split"]:
            reasons.append("split: " + ". ".join(_split(s) for s in p["split"]))
        if p["unknown"]:
            reasons.append(f"{len(p['unknown'])} couldn't be looked up: {e(', '.join(p['unknown']))}")
        text = "Not complete. " + (". ".join(r[0].upper() + r[1:] for r in reasons) if reasons else "")
    if p["error"]:
        text += f" (as of {e(_date(p['generated']))}; the latest check failed: {e(p['error'])})"
    return text


def _repo_link(repo: str) -> str:
    e = html.escape
    return f'<a href="https://github.com/{e(repo, quote=True)}">{e(repo)}</a>'


def _table(data: dict) -> str:
    rows = []
    for p in data["projects"]:
        if p["sha"] is None:
            packages, building = "–", "–"
        else:
            packages = f"{p['packages']:,}"
            names = [_allowed(a, data["targets"]) for a in p["allowed"]]
            building = f"<strong>{len(names)}</strong>" + (f": {', '.join(names)}" if names else "")
        rows.append(
            f'<tr><th scope="row">{_repo_link(p["repo"])}</th><td>{packages}</td><td>{building}</td>'
            f"<td>{_status(p)}</td></tr>"
        )
    return (
        build_campaigns.table_open("Each project's locked packages and the ones that must build from source", "caption-projects")
        + '<thead><tr><th scope="col">Project</th><th scope="col">Locked packages</th>'
        '<th scope="col">Must build from source</th><th scope="col">Status</th></tr></thead>'
        "<tbody>" + "".join(rows) + "</tbody></table></div>"
    )


def _settings(p: dict, index: int) -> str:
    """A project's settings block, folded."""
    e = html.escape
    repo = p["repo"]
    lock_url = f"https://github.com/{repo}/blob/{p['sha']}/{p['lockfile']}"
    where = f"<code>{e(p['file'])}</code>" + (f"'s <code>{e(p['table'])}</code>" if p["table"] else "")
    parts = [
        f'<details class="fold" id="project-{index}"><summary><h3>{e(repo)}</h3></summary>',
        f'<p>Its <a href="{e(lock_url, quote=True)}"><code>{e(p["lockfile"])}</code> at {e(p["sha"][:7])}</a> '
        f"({e(p['branch'])}), checked {e(_date(p['generated']))}"
        + (f"; the latest check failed: {e(p['error'])}" if p["error"] else "")
        + f". The settings for {where}:</p>",
        f"<pre><code>{e(p['settings'])}</code></pre>",
    ]
    if p["complete"]:
        parts.append("<p>With these, uv builds only the packages listed and refuses every other build.</p>")
    if p["split"]:
        items = []
        for s in p["split"]:
            wheel = _join([platform(t) for t in s["wheel_on"]]) if s["wheel_on"] else "no target"
            hows = "".join(f" {e(w['how'])}" for w in s["way_out"] if w["how"])
            items.append(
                f"<li><strong>{e(s['name'])}</strong> {e(s['version'] or '')} has a wheel on {e(wheel)} but builds "
                f"from source on {e(_join([platform(t) for t in s['builds_on']]))}. Listing it would make it build "
                f"everywhere, so it isn't listed: {_way_out(s)}.{hows}</li>"
            )
        parts.append(
            "<p>Not covered yet: uv never gives a listed package a wheel, so a package with a wheel on some targets "
            "and a build on others can't be listed.</p><ul>" + "".join(items) + "</ul>"
        )
    if p["unknown"]:
        parts.append(f"<p>Couldn't be looked up, so the plan can't be sure: {e(', '.join(p['unknown']))}.</p>")
    if p["missing"]:
        items = "".join(
            f"<li>{e(m['name'])} {e(m['version'] or '')}: on {e(', '.join(platform(t) for t in m['on']))}</li>"
            for m in p["missing"]
        )
        parts.append(f"<p>No wheel and no source, so it fails to install either way:</p><ul>{items}</ul>")
    parts.append("</details>")
    return "".join(parts)


def lede(data: dict) -> str:
    """The page's summary, from the projects checked in the latest run: a result kept from an earlier night after a
    failed check is in the table, marked with its date, but not counted here."""
    fresh = [p for p in data["projects"] if p["sha"] is not None and p["error"] is None]
    complete = [p for p in fresh if p["complete"]]
    few = sum(len(p["allowed"]) <= FEW for p in complete)
    return (
        "A source build runs a package's own build code on your machine while it installs. uv's no-build and pip's "
        "--only-binary refuse it, but hardly anyone turns them on, because they can't tell what would break. Here is "
        f"what it takes for {len(fresh)} well-known project{'' if len(fresh) == 1 else 's'}, from their committed uv.lock: {len(complete)} can "
        f"refuse every other build today, {few} of them with at most {FEW} packages allowed to build."
    )


def page(data: dict) -> str:
    e = html.escape
    summary = lede(data)
    targets = _join([platform(t) for t in data["targets"]])
    meta = (
        f'<p class="meta">From the nightly check of {e(_date(data["generated"]))}, with wheelgap '
        f"{e(data['wheelgap'] or 'unknown')}, for Python {e(data['python'])} on {e(targets)}.</p>"
    )
    checked = [(i, p) for i, p in enumerate(data["projects"], 1) if p["sha"] is not None]
    content = (
        '<section aria-labelledby="projects"><h2 id="projects">The projects</h2>'
        "<p><strong>Must build from source</strong> is the allowlist: packages with no wheel for a target, which "
        "uv builds there. <strong>Complete</strong> means <code>no-build = true</code> plus that list covers "
        "every package the lockfile installs. A <strong>split</strong> package has a wheel on some targets and "
        "builds on others, so it can't be listed without building everywhere; the way out wheelgap gives is shown "
        "for each.</p>"
        + _table(data)
        + f"<p>{UV_CHECK.format(targets=e(targets))}</p>"
        + "</section>"
        + '<section aria-labelledby="settings"><h2 id="settings">Each project\'s settings</h2>'
        "<p>What <code>wheelgap lockdown</code> prints for each lockfile: the lines to add, naming only the "
        "packages that must still build.</p>"
        + "".join(_settings(p, i) for i, p in checked)
        + "</section>"
        + '<section aria-labelledby="yours"><h2 id="yours">Run it on your own project</h2>'
        "<p>In the folder with your <code>uv.lock</code> (or a requirements file, for pip's "
        "<code>--only-binary</code>):</p>"
        f"<pre><code>{e(OWN_PROJECT)}</code></pre>"
        "<p>Add <code>-p</code> and <code>-t</code> for the Pythons and platforms you install on. "
        '<a href="/wheelgap/cli/#lockdown">How it works <span aria-hidden="true">→</span></a></p>'
        "</section>"
        + '<section aria-labelledby="method"><h2 id="method">What this checks</h2>'
        f"<p>Each night, each project's <code>uv.lock</code> and <code>pyproject.toml</code> at the default branch's "
        f"latest commit, read by <code>wheelgap lockdown uv.lock -p {e(data['python'])} -t "
        f"{e(','.join(data['targets']))}</code>. The lockfiles are only read: no project's code runs. uv builds the "
        "project's own workspace members even under <code>no-build</code>, so they aren't counted; a git or path "
        "dependency is listed, since uv builds it from its own source.</p>"
        "<p>A wheel-only install stops a package's build code from running during install. It doesn't make a package "
        "safe: the code you install still runs when you import it, and a wheel can ship a <code>.pth</code> file "
        "that runs when Python starts.</p>"
        f'<p>Source data: <a href="{ROOT}data/lockdown.json">data/lockdown.json</a>, from the projects in '
        f'<a href="{build_campaigns.REPO_URL}/blob/main/data/lockdown_projects.toml">data/lockdown_projects.toml</a>.</p>'
        "</section>"
        f'<p><a href="{ROOT}platforms/install-builds/">Install-time builds of the top packages</a>'
        f' · <a href="{ROOT}platforms/">Wheel coverage by platform</a> · <a href="{ROOT}">Search packages</a></p>'
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="{e(build_pages.CSP, quote=True)}">
  <title>{e(TITLE)}</title>
  <meta name="description" content="{e(summary, quote=True)}">
{build_campaigns.og_tags(TITLE, summary, URL)}
  <link rel="canonical" href="{e(URL, quote=True)}">
{build_campaigns.stylesheets(ROOT)}
  <link rel="icon" href="{ROOT}favicon.svg" type="image/svg+xml">
</head>
<body>
{build_campaigns.site_header(ROOT)}
  <header class="wrap" id="page_content">
    <h1>{e(TITLE)}</h1>
    <p class="lede">{e(summary)}</p>
    {meta}
  </header>
  <main class="wrap">{content}</main>
{build_campaigns.FOOTER}
</body></html>
"""


def build(data_path: Path, site: Path) -> Path:
    if problems := check_lockdown.check_file(data_path):
        sys.exit(f"build_lockdown_page: {data_path}: " + "; ".join(problems[:5]))
    data = json.loads(data_path.read_text(encoding="utf-8"))
    out = site / "lockdown"
    out.mkdir(parents=True, exist_ok=True)
    path = out / "index.html"
    path.write_text(page(data), encoding="utf-8")
    build_campaigns.add_to_sitemap(site, [URL])
    return path


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: build_lockdown_page.py LOCKDOWN_JSON SITE")
    written = build(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"lockdown: wrote {written}")
