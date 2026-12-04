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
    target("3.13", "linux-x86_64"),
    target("3.13", "win-arm64"),
    target("3.13", "pyodide"),
    target("3.14", "linux-x86_64"),
    target("3.14", "win-arm64"),
    target("3.14", "pyodide"),
    target("3.14t", "linux-x86_64"),
    target("3.14t", "win-arm64"),
]
HOSTILE = 'a&b"<script>x</script>'


def package(rank, name, results, **extra):
    assert len(results) == len(TARGETS)
    return {"rank": rank, "name": name, "version": "1.0", "downloads": 1, "error": None, "results": results, **extra}


#                          3.13 linux, win, pyodide   3.14 linux, win, pyodide   3.14t linux, win
PACKAGES = [
    package(5, "late", ["wheel", "source", "wheel", "wheel", "source", "wheel", "wheel", "wheel"],
            way_out={"3.14 win-arm64": {"release": "0.9", "kind": "older"}}),
    package(1, "everywhere", ["source", "source", "wheel", "source", "source", "wheel", "source", "source"]),
    package(2, "newonly", ["wheel", "wheel", "wheel", "source", "wheel", "wheel", "wheel", "wheel"],
            way_out={"3.14 linux-x86_64": {"release": "3.0", "kind": "newer"}, "3.14 win-arm64": "junk"}),
    package(3, "oldonly", ["source", "wheel", "wheel", "wheel", "wheel", "wheel", "wheel", "wheel"],
            way_out={"3.13 linux-x86_64": {"release": "0.5", "kind": "older"}}),
    package(4, "nofiles", ["wheel", "missing", "wheel", "wheel", "missing", "wheel", "wheel", "missing"]),
    # Gaps only on free-threaded Python and Pyodide: its page keeps the coverage title, so the hub leaves it out.
    package(6, "ftonly", ["wheel", "wheel", "source", "wheel", "wheel", "missing", "source", "missing"]),
    package(7, HOSTILE, ["wheel", "source", "wheel", "wheel", "source", "wheel", "wheel", "wheel"]),
    package(8, "broken", ["source"] * 8, error="lookup failed"),
]  # fmt: skip


def coverage(packages=PACKAGES):
    return {
        "schema": 1, "generated": "2026-12-03T21:00:00+00:00", "wheelgap": "0.17.0", "targets": TARGETS,
        "summary": {}, "packages": packages,
    }  # fmt: skip


def names(items):
    return [item["package"]["name"] for item in items]


def page_names(data):
    return {build_pages.canonical(p["name"]) for p in data["packages"]}


def test_groups_per_platform_by_rank_on_regular_pythons_only():
    grouped = hub.groups(coverage())
    assert list(grouped) == ["linux-x86_64", "win-arm64"]  # no Pyodide
    assert names(grouped["linux-x86_64"]["source"]) == ["everywhere", "newonly", "oldonly"]
    assert names(grouped["win-arm64"]["source"]) == ["everywhere", "late", HOSTILE]
    assert names(grouped["linux-x86_64"]["missing"]) == []
    assert names(grouped["win-arm64"]["missing"]) == ["nofiles"]
    listed = {n for g in grouped.values() for items in g.values() for n in names(items)}
    assert "ftonly" not in listed  # free-threaded and Pyodide gaps aren't counted
    assert "broken" not in listed  # a failed lookup has no answer section on its page either
    everywhere, newonly, oldonly = grouped["linux-x86_64"]["source"]
    assert everywhere["pythons"] == ["3.13", "3.14"] and everywhere["newest"]
    assert newonly["pythons"] == ["3.14"] and newonly["newest"]
    assert oldonly["pythons"] == ["3.13"] and not oldonly["newest"]


def test_way_out_hints_read_as_on_the_package_pages():
    grouped = hub.groups(coverage())
    by_name = {item["package"]["name"]: item for g in grouped.values() for item in g["source"]}
    assert by_name["late"]["hint"] == "0.9 is the last release with a wheel here"
    assert by_name["newonly"]["hint"] == "Upgrade to 3.0 for a wheel here"
    assert by_name["oldonly"]["hint"] == "0.5 is the last release with a wheel here (Python 3.13)"
    assert by_name["everywhere"]["hint"] == ""


def test_page_lists_each_platform_and_the_counts():
    data = coverage()
    out = hub.page(data, page_names(data))
    assert check_tables(out) == ["Top packages that fail to install from a wheel, per platform"]
    assert headings(out).count("h1") == 1
    assert "<title>Failed building wheel? Which PyPI packages build from source on your platform</title>" in out
    linux = out.split('<h2 id="linux-x86_64">', 1)[1].split("</section>", 1)[0]
    assert "2 of the top packages have no wheel for Python 3.14 on Linux x86_64" in linux
    assert "1 more build from source here only on an older Python." in linux
    assert (
        '<li><a href="../p/everywhere/">everywhere</a> 1.0 · #1 · also Python 3.13</li>'
        '<li><a href="../p/newonly/">newonly</a> 1.0 · #2 · Python 3.14 only · Upgrade to 3.0 for a wheel here</li>'
    ) in linux
    assert "<li><a href=\"../p/oldonly/\">oldonly</a> 1.0 · #3 · Python 3.13 only · 0.5 is the last" in linux
    assert '<tr><th scope="row"><a href="#win-arm64">Windows ARM64</a></th><td>3</td><td>3</td>' in out
    assert '<a href="#missing-win-arm64">1</a>' in out
    missing = out.split('id="no-distribution"', 1)[1].split("</section>", 1)[0]
    assert '<details class="fold" id="missing-win-arm64">' in missing and "linux-x86_64" not in missing
    assert hub.COMMAND in out.replace("&gt;", ">").replace("&amp;", "&")
    assert "ftonly" not in out and "pyodide" not in out.lower().split("<main", 1)[1].replace("pyodide aren", "")


def test_a_hostile_name_is_escaped_and_not_linked():
    data = coverage()
    out = hub.page(data, page_names(data))
    assert "<script>x" not in out and 'a&b"' not in out
    assert '<li>a&amp;b&quot;&lt;script&gt;x&lt;/script&gt; 1.0 · #7' in out
    # Only the JSON-LD block's own tags: nothing in it can end it.
    assert out.count("<script") == 1 and out.count("</script>") == 1


def test_json_ld_names_the_collection_page():
    data = coverage()
    out = hub.page(data, page_names(data))
    (block,) = re.findall(r'<script type="application/ld\+json">\n(.*?)\n  </script>', out, re.S)
    assert "<" not in block and ">" not in block and "&" not in block
    ld = json.loads(block)
    assert ld["@type"] == "CollectionPage" and ld["name"] == hub.TITLE and ld["url"] == hub.URL
    assert ld["description"] == hub.description(hub.groups(data), len(data["packages"]))
    meta = re.search(r'<meta name="description" content="([^"]*)">', out).group(1)
    assert meta == ld["description"].replace("&", "&amp;").replace('"', "&quot;").replace("'", "&#x27;")


def test_package_pages_link_back_to_their_platforms():
    data = coverage()

    def answer(name):
        p = next(p for p in data["packages"] if p["name"] == name)
        out = build_pages.page(p, data, "3.14")
        return out.split('id="why-it-fails">', 1)[1].split("</section>", 1)[0] if "why-it-fails" in out else ""

    assert (
        '<p>All the top packages that build from source on <a href="../../failed-building-wheel/#linux-x86_64">'
        'Linux x86_64</a> and <a href="../../failed-building-wheel/#win-arm64">Windows ARM64</a>.</p>'
    ) in answer("everywhere")
    assert 'failed-building-wheel/#linux-x86_64">' in answer("oldonly")  # an older Python's gap is listed too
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
    assert "no regular Python on a native platform" in hub.check(dict(coverage([]), targets=TARGETS[6:]))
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
