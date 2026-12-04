"""Offline tests for the "Failed building wheel?" hub (build_failed_building_wheel.py) and the package pages' links
back to it, from a small coverage file."""

import json
import re
import tempfile
from pathlib import Path

from scripts import build_failed_building_wheel as hub
from scripts import build_install_builds, build_pages
from table_checks import check_tables, headings

ROOT = Path(__file__).resolve().parent.parent


def target(python, platform):
    return {"label": f"{python} {platform}", "python": python, "platform": platform}


TARGETS = [
    target(python, platform)
    for python in ("3.13", "3.14", "3.14t", "3.15")
    for platform in ("linux-x86_64", "win-arm64", "pyodide")
    if not (platform == "pyodide" and python in ("3.14t", "3.15"))
]
HOSTILE = 'a&b"<script>x</script>'
L13, L14, L14T, L15 = "3.13 linux-x86_64", "3.14 linux-x86_64", "3.14t linux-x86_64", "3.15 linux-x86_64"
W13, W14, W14T, W15 = "3.13 win-arm64", "3.14 win-arm64", "3.14t win-arm64", "3.15 win-arm64"


def package(rank, name, gaps, **extra):
    """gaps: status by target label; every other target has a wheel."""
    results = [gaps.get(t["label"], "wheel") for t in TARGETS]
    return {"rank": rank, "name": name, "version": "1.0", "downloads": 1, "error": None, "results": results, **extra}


def older(release):
    return {"release": release, "kind": "older"}


PACKAGES = [
    package(5, "late", {W13: "source", W14: "source"}, way_out={W13: older("0.8"), W14: older("0.9")}),
    # Its checked whole-install result on 3.14 makes 3.14 the headline Python, though the scan's newest is 3.15.
    package(1, "everywhere", {k: "source" for k in (L13, L14, L14T, L15, W13, W14, W14T, W15)},
            install={L14: {"status": "source", "blockers": []}}),
    package(2, "newonly", {L14: "source"}, way_out={L14: {"release": "3.0", "kind": "newer"}, W14: "junk"}),
    package(3, "oldonly", {L13: "source"}, way_out={L13: older("0.5")}),
    package(4, "nofiles", {W13: "missing", W14: "missing", W14T: "missing", W15: "missing"}),
    # Gaps only on free-threaded Python and Pyodide: its page keeps the coverage title, so the hub leaves it out.
    package(6, "ftonly", {"3.13 pyodide": "source", L14T: "source", "3.14 pyodide": "missing", W14T: "missing"}),
    package(7, HOSTILE, {W13: "source", W14: "source"}),
    package(8, "broken", {t["label"]: "source" for t in TARGETS}, error="lookup failed"),
    package(9, "nofiles315", {L15: "missing"}),
    package(10, "unuploaded", {L15: "source", W15: "source"}, way_out={L15: older("0.1")}),
    package(11, "mixed", {L13: "source", L15: "source"}),
]  # fmt: skip


def coverage(packages=PACKAGES):
    return {
        "schema": 1, "generated": "2026-12-03T21:00:00+00:00", "wheelgap": "0.17.0", "targets": TARGETS,
        "summary": {}, "packages": packages,
    }  # fmt: skip


def names(items, where=None):
    return [item["package"]["name"] for item in items if where is None or item["where"] == where]


def page_names(data):
    return {build_pages.canonical(p["name"]) for p in data["packages"]}


def test_headline_is_the_newest_python_with_checked_installs():
    assert hub.headline_python(coverage()) == "3.14"
    without = [{k: v for k, v in p.items() if k != "install"} for p in PACKAGES]
    assert hub.headline_python(coverage(without)) == "3.15"  # nothing checked: the scan's newest
    free_threaded = [dict(p, install={L14T: {"status": "wheel", "blockers": []}}) for p in without]
    assert hub.headline_python(coverage(free_threaded)) == "3.15"  # a free-threaded check doesn't count
    unchecked = [dict(p, install={L14: {"status": "not_checked", "blockers": []}}) for p in without]
    assert hub.headline_python(coverage(unchecked)) == "3.15"


def test_groups_per_platform_by_rank_on_regular_pythons_only():
    grouped = hub.groups(coverage())
    assert list(grouped) == ["linux-x86_64", "win-arm64"]  # no Pyodide
    linux, win = grouped["linux-x86_64"], grouped["win-arm64"]
    assert names(linux["source"]) == ["everywhere", "newonly", "oldonly", "unuploaded", "mixed"]
    assert names(linux["source"], "headline") == ["everywhere", "newonly"]
    assert names(linux["source"], "newer") == ["unuploaded"]
    assert names(linux["source"], "older") == ["oldonly", "mixed"]
    assert names(win["source"]) == ["everywhere", "late", HOSTILE, "unuploaded"]
    assert names(linux["missing"]) == ["nofiles315"] and names(linux["missing"], "newer") == ["nofiles315"]
    assert names(win["missing"]) == ["nofiles"] and names(win["missing"], "headline") == ["nofiles"]
    listed = {n for g in grouped.values() for items in g.values() for n in names(items)}
    assert "ftonly" not in listed  # free-threaded and Pyodide gaps aren't counted
    assert "broken" not in listed  # a failed lookup has no answer section on its page either
    by_name = {item["package"]["name"]: item for item in linux["source"]}
    assert by_name["everywhere"]["pythons"] == ["3.13", "3.14", "3.15"]
    assert by_name["mixed"]["pythons"] == ["3.13", "3.15"]


def test_way_out_hints_read_as_on_the_package_pages():
    grouped = hub.groups(coverage())
    by_name = {item["package"]["name"]: item for g in grouped.values() for item in g["source"]}
    assert by_name["late"]["hint"] == "0.9 is the last release with a wheel here"  # the headline Python's first
    assert by_name["newonly"]["hint"] == "Upgrade to 3.0 for a wheel here"
    assert by_name["oldonly"]["hint"] == "0.5 is the last release with a wheel here (Python 3.13)"
    linux = {item["package"]["name"]: item for item in grouped["linux-x86_64"]["source"]}
    assert linux["unuploaded"]["hint"] == "0.1 is the last release with a wheel here (Python 3.15)"
    assert by_name["everywhere"]["hint"] == ""


def test_page_lists_each_platform_and_the_counts():
    data = coverage()
    out = hub.page(data, page_names(data))
    assert check_tables(out) == ["Top packages that fail to install from a wheel, per platform"]
    assert headings(out).count("h1") == 1
    assert "<title>Failed building wheel? Which PyPI packages build from source on your platform</title>" in out
    assert (
        '<th scope="col">Build from source on Python 3.14</th><th scope="col">Only on Python 3.15</th>'
        '<th scope="col">On any regular Python</th>'
    ) in out
    assert (
        '<tr><th scope="row"><a href="#linux-x86_64">Linux x86_64</a></th><td>2</td><td>1</td><td>5</td>'
        '<td><a href="#missing-linux-x86_64">1</a></td></tr>'
    ) in out
    assert '<tr><th scope="row"><a href="#win-arm64">Windows ARM64</a></th><td>3</td><td>1</td><td>4</td>' in out
    linux = out.split('<h2 id="linux-x86_64">', 1)[1].split("</section>", 1)[0]
    assert (
        "<p>2 of the top packages have no wheel for Python 3.14 on Linux x86_64, so pip builds them from source; 1 of "
        "them on every regular Python the scan checks (3.13, 3.14, 3.15). 1 more build from source here only on "
        "Python 3.15, mostly because their wheels for it aren't uploaded yet. 2 more not on Python 3.14 but on "
        "an older one.</p>"
    ) in linux
    folds = re.findall(r"<summary><h3>(.*?)</h3></summary>", linux)
    assert folds == [
        "The 2 on Python 3.14, most downloaded first",
        "Only on Python 3.15 (wheels not uploaded yet): 1",
        "Not on Python 3.14 but on an older one: 2",
    ]
    assert (
        '<li><a href="../p/everywhere/">everywhere</a> 1.0 · #1 · also Python 3.13, 3.15</li>'
        '<li><a href="../p/newonly/">newonly</a> 1.0 · #2 · Python 3.14 only · Upgrade to 3.0 for a wheel here</li>'
    ) in linux
    assert '<li><a href="../p/unuploaded/">unuploaded</a> 1.0 · #10 · Python 3.15 only · 0.1 is the last' in linux
    assert '<li><a href="../p/mixed/">mixed</a> 1.0 · #11 · Python 3.13, 3.15 only</li>' in linux
    missing = out.split('id="no-distribution"', 1)[1].split("</section>", 1)[0]
    assert '<details class="fold" id="missing-win-arm64"><summary><h3>Windows ARM64: 1 on Python 3.14</h3>' in missing
    assert (
        '<details class="fold" id="missing-linux-x86_64"><summary><h3>Linux x86_64: 0 on Python 3.14, 1 more on other '
        "Pythons</h3></summary><p>Only on Python 3.15:</p><ul><li>"
    ) in missing
    assert hub.COMMAND in out.replace("&gt;", ">").replace("&amp;", "&")
    assert "ftonly" not in out and "pyodide" not in out.lower().split("<main", 1)[1].replace("pyodide aren", "")


def test_without_a_newer_python_there_is_no_newer_column_or_fold():
    data = coverage([p for p in PACKAGES if p["name"] in ("everywhere", "newonly")])
    data["packages"][0] = {**data["packages"][0], "install": {L15: {"status": "wheel", "blockers": []}}}
    assert hub.headline_python(data) == "3.15"
    out = hub.page(data, page_names(data))
    assert "Only on Python" not in out and "listed apart" not in out
    assert "<td>1</td><td>2</td><td>0</td>" in out  # Linux x86_64: on 3.15, any, no distribution


def test_a_hostile_name_is_escaped_and_not_linked():
    data = coverage()
    out = hub.page(data, page_names(data))
    assert "<script>x" not in out and 'a&b"' not in out
    assert "<li>a&amp;b&quot;&lt;script&gt;x&lt;/script&gt; 1.0 · #7 · also Python 3.13</li>" in out
    # Only the JSON-LD block's own tags: nothing in it can end it.
    assert out.count("<script") == 1 and out.count("</script>") == 1


def test_json_ld_names_the_collection_page():
    data = coverage()
    out = hub.page(data, page_names(data))
    (block,) = re.findall(r'<script type="application/ld\+json">\n(.*?)\n  </script>', out, re.S)
    assert "<" not in block and ">" not in block and "&" not in block
    ld = json.loads(block)
    assert ld["@type"] == "CollectionPage" and ld["name"] == hub.TITLE and ld["url"] == hub.URL
    assert ld["description"] == hub.description(hub.groups(data), len(data["packages"]), "3.14")
    assert ld["description"] == (
        "pip's \"Failed building wheel\" means no wheel fits your platform and Python. The 4 of PyPI's top 11 packages "
        "that build from source on Python 3.14 (7 on any Python), per platform, and the fix."
    )
    meta = re.search(r'<meta name="description" content="([^"]*)">', out).group(1)
    assert meta == ld["description"].replace("&", "&amp;").replace('"', "&quot;").replace("'", "&#x27;")


def test_package_pages_link_back_to_their_platforms():
    data = coverage()

    def answer(name):
        p = next(p for p in data["packages"] if p["name"] == name)
        out = build_pages.page(p, data, "3.15")
        return out.split('id="why-it-fails">', 1)[1].split("</section>", 1)[0] if "why-it-fails" in out else ""

    assert (
        '<p>All the top packages that build from source on <a href="../../failed-building-wheel/#linux-x86_64">'
        'Linux x86_64</a> and <a href="../../failed-building-wheel/#win-arm64">Windows ARM64</a>.</p>'
    ) in answer("everywhere")
    assert 'failed-building-wheel/#linux-x86_64">' in answer("oldonly")  # an older Python's gap is listed too
    assert 'failed-building-wheel/#linux-x86_64">' in answer("unuploaded")  # and a newer one's
    assert (
        '<p>All the top packages that have no matching distribution on '
        '<a href="../../failed-building-wheel/#missing-win-arm64">Windows ARM64</a>.</p>'
    ) in answer("nofiles")
    assert answer("ftonly") == "" and answer("broken") == ""
    # Every platform a page links is one whose list on the hub names that package, and the other way round.
    grouped = hub.groups(data)
    for p in data["packages"]:
        linked = set(re.findall(r'failed-building-wheel/#((?:missing-)?[a-z0-9_-]+)"', answer(p["name"])))
        listed = {pl for pl, g in grouped.items() if p["name"] in names(g["source"])}
        listed |= {hub.missing_id(pl) for pl, g in grouped.items() if p["name"] in names(g["missing"])}
        assert linked == listed, p["name"]


def test_build_writes_the_page_and_the_sitemap():
    with tempfile.TemporaryDirectory() as tmp:
        site = Path(tmp)
        (site / "sitemap.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            "  <url><loc>https://wheelgap.github.io/tracker/</loc></url>\n</urlset>\n",
            encoding="utf-8",
        )
        src = site / "coverage.json"
        src.write_text(json.dumps(coverage()), encoding="utf-8")
        path = hub.build(src, site)
        assert path == site / "failed-building-wheel" / "index.html"
        assert f"<loc>{hub.URL}</loc>" in (site / "sitemap.xml").read_text(encoding="utf-8")
        assert '<a href="../p/everywhere/">' in path.read_text(encoding="utf-8")
        # The Install-time builds page links it once it's there.
        assert "failed-building-wheel/" not in build_install_builds.page(_install_data(), set())
        assert '<a href="../../failed-building-wheel/">' in build_install_builds.page(_install_data(), set(), hub=True)


def _install_data():
    return {
        "generated": "2026-12-01T00:00:00+00:00", "wheelgap": "0.17.0",
        "targets": [{"label": "3.14 linux-x86_64", "python": "3.14", "platform": "linux-x86_64"}], "packages": [],
    }  # fmt: skip


def test_check_refuses_other_shapes():
    assert hub.check([]) == ["not a JSON object"]
    assert "schema 2, expected 1" in hub.check(dict(coverage(), schema=2))
    bad = coverage([{"rank": 1, "name": "x", "results": ["wheel"]}])
    assert "x: results don't match the targets" in hub.check(bad)
    irregular = [t for t in TARGETS if not hub.regular(t)]
    assert "no regular Python on a native platform" in hub.check(dict(coverage([]), targets=irregular))
    assert hub.check(coverage()) == []
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "coverage.json"
        src.write_text("[]", encoding="utf-8")
        try:
            hub.build(src, Path(tmp))
        except SystemExit as err:
            assert "not a JSON object" in str(err)
        else:
            raise AssertionError("build accepted a file of another shape")


def test_linked_from_the_home_page_and_published_after_the_package_pages():
    assert '<a href="failed-building-wheel/">' in (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    workflow = (ROOT / ".github" / "workflows" / "scan.yml").read_text(encoding="utf-8")
    step = workflow.split("- name: Assemble the site", 1)[1].split("\n      - ", 1)[0]
    built = step.index("\n          python3 scripts/build_failed_building_wheel.py data/coverage.json _site\n")
    # After the package pages (which write the sitemap and link it), before the Install-time builds page (which links it
    # only if it's there); unguarded, so a failure can't publish the package pages' links dead.
    assert step.index("scripts/build_pages.py") < built < step.index("scripts/build_install_builds.py")
    assert "if ! python3 scripts/build_failed_building_wheel.py" not in step
