"""The Python 3.15 projects page: scripts/build_python315_page.py (the page, its shape check and its share card), from
the committed snapshot data/python-3.15-projects.json and from small hand-made files. Offline."""

import copy
import html
import json
import re
from pathlib import Path

import pytest

from scripts import build_python315_page as page_mod
from scripts import share_cards
from table_checks import check_tables

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "python-3.15-projects.json"
SHA = "b" * 40
FINE = {"linux-x86_64": True, "macos-arm64": True, "win-amd64": True}


def project(repo, stars, py315=None, blockers=()):
    return {
        "repo": repo, "name": repo.split("/")[1], "stars": stars, "sha": SHA, "install": f"pip install {repo.split('/')[1]}==1.0",
        "py315": py315 or dict(FINE), "blockers": list(blockers),
    }  # fmt: skip


def blocker(package, version, fixed_in=None, has_sdist=True, targets=("linux-x86_64", "macos-arm64", "win-amd64")):
    return {"package": package, "version": version, "fixed_in": fixed_in, "has_sdist": has_sdist, "targets": list(targets)}


ALL_FAIL = {"linux-x86_64": False, "macos-arm64": False, "win-amd64": False}


def sample():
    return {
        "schema": 1, "generated": "2026-12-06", "python": "3.15", "python_released": "2026-10-09", "baselines": ["3.13", "3.14"],
        "uv": "0.13.1", "wheelgap": "0.19.0", "targets": ["linux-x86_64", "macos-arm64", "win-amd64"], "glibc": "2.39",
        "macos": "14.0", "candidates": 10, "candidates_python": 9, "candidates_other": 1,
        "projects": [
            project("big/works", 900),
            project("onnx/user-a", 800, dict(ALL_FAIL), [blocker("onnxruntime", "1.32.0", has_sdist=False)]),
            project("onnx/user-b", 700, dict(ALL_FAIL), [blocker("onnxruntime", "1.32.0", has_sdist=False)]),
            project("pin/pandas", 600, dict(ALL_FAIL), [blocker("pandas", "2.3.3", fixed_in="3.1.2")]),
            project("win/only", 500, {**FINE, "win-amd64": False},
                    [blocker("windows-curses", "2.4.2", has_sdist=False, targets=["win-amd64"])]),
            project("linux/only", 400, {"linux-x86_64": False, "macos-arm64": None, "win-amd64": None},
                    [blocker("outlines-core", "0.2.14", targets=["linux-x86_64"])]),
        ],
        "not_counted": [{"repo": "a/list", "stars": 1000, "why": "not_software"},
                        {"repo": "old/pins", "stars": 50, "why": "not_wheels_before"}],
    }  # fmt: skip


def test_the_committed_snapshot_passes_its_check_and_has_the_published_numbers():
    data = json.loads(DATA.read_text(encoding="utf-8"))
    assert page_mod.check(data) == []
    assert page_mod.numbers(data) == {"projects": 115, "blocked": 30, "everywhere": 27, "bump": 6, "fails": 17}
    assert page_mod.top_blocker(data) == ("onnxruntime", 6)
    assert page_mod.best_known(data) == ["Ray", "Keras", "TensorFlow", "vLLM"]
    assert len(data["projects"]) + len(data["not_counted"]) == data["candidates"]


def test_lede_and_card_say_the_same_numbers():
    data = sample()
    lede = page_mod.lede(data)
    assert lede.startswith("Of GitHub's most-starred Python projects, 6 install from prebuilt wheels on Python 3.13 or 3.14.")
    assert "Eight weeks after Python 3.15 came out, 5 of them still can't on 3.15:" in lede
    assert "for 3 of them pip can't install a package in the way at all" in lede
    assert "For 1 of the 5, every package in the way already has a release with the wheel" in lede
    card = page_mod.card(data)
    assert card["page"] == "python-3.15"
    assert card["headline"] == "5 of 6 popular Python projects still can't install from wheels"
    assert card["emphasis"] == "5 of 6"
    assert card["lines"] == ["8 weeks after Python 3.15 came out", "1 just need newer pins · onnxruntime alone blocks 2"]
    data["projects"][1]["downloads_last_month"] = 10
    data["projects"][3]["downloads_last_month"] = 99
    assert page_mod.best_known(data) == ["pandas", "user-a"]
    assert page_mod.card(data)["lines"][0] == "Including pandas and user-a"
    assert "still can't on 3.15, pandas and user-a among them: pip has to build" in page_mod.lede(data)
    data["projects"][3]["resolved"] = False  # a pin conflict stopped the search: not counted as just needing pins
    assert page_mod.numbers(data)["bump"] == 0


def test_page_shows_builds_fails_and_wheels_per_platform():
    out = page_mod.page(sample())
    assert check_tables(out) == [
        "Projects that can't install from wheels on Python 3.15",
        "The packages that block them",
        "Projects that install from wheels on Python 3.15",
    ]
    blocked = out.split('id="caption-blocked"')[1].split("</table>")[0]
    row = blocked.split(">pin/pandas<")[1].split("</tr>")[0]
    assert row.count("✗ builds") == 3 and "pandas 3.1.2 has the wheel" in row
    row = blocked.split(">onnx/user-a<")[1].split("</tr>")[0]
    assert row.count("✗ fails") == 3 and "no source release" in row and "Waiting on onnxruntime: no Python 3.15 wheel yet" in row
    row = blocked.split(">win/only<")[1].split("</tr>")[0]
    assert row.count("✓ wheels") == 2 and row.count("✗ fails") == 1
    row = blocked.split(">linux/only<")[1].split("</tr>")[0]
    assert row.count("✗ builds") == 1 and row.count(">–<") == 2  # not counted where it never had wheels
    assert "big/works" not in blocked
    working = out.split('id="caption-working"')[1].split("</table>")[0]
    assert "big/works" in working and "pin/pandas" not in working
    assert "Yes, from 3.1.2: pins keep these projects on older releases" in out and "No: waiting on its maintainers" in out
    assert "?py=3.15" in out  # the box that checks your own repo on 3.15
    assert "a list, book, course or data" in out and "a/list" in out  # the folded list of what isn't counted


def test_page_escapes_everything_from_the_data():
    data = sample()
    data["projects"][3]["install"] = "<script>alert(1)</script>"
    data["projects"][3]["blockers"][0]["note"] = '<img src=x onerror="x">'
    assert page_mod.check(data) == []
    out = page_mod.page(data)
    assert "<script>alert" not in out and "<img src=x" not in out
    assert "&lt;img src=x onerror=&quot;x&quot;&gt;" in out


@pytest.mark.parametrize(
    "change, problem",
    [
        (lambda d: d["projects"][0].update(repo="no-slash"), "projects[0].repo isn't OWNER/NAME"),
        (lambda d: d["projects"][0].update(repo='a/"x'), "projects[0].repo isn't OWNER/NAME"),
        (lambda d: d["projects"][0].update(sha="nope"), "projects[0].sha isn't a commit"),
        (lambda d: d["projects"][0]["py315"].update({"linux-x86_64": False}), "projects[0] must have blockers if and only if a target fails"),
        (lambda d: d["projects"][1].update(blockers=[]), "projects[1] must have blockers if and only if a target fails"),
        (lambda d: d["projects"][0].update(py315={"linux-x86_64": None, "macos-arm64": None, "win-amd64": None}),
         "with at least one counted"),
        (lambda d: d["projects"][4]["blockers"][0].update(targets=["linux-x86_64"]), "targets isn't a list of the targets that fail"),
        (lambda d: d["projects"][3]["blockers"][0].update(package="bad name"), "package isn't a package name"),
        (lambda d: d["projects"][3]["blockers"][0].update(fixed_in="<b>"), "fixed_in isn't a version or null"),
        (lambda d: d.update(targets=["linux-x86_64"]), "targets isn't"),
        (lambda d: d["not_counted"].append({"repo": "x/y", "stars": 1, "why": "because"}), "not_counted[2]"),
        (lambda d: d["projects"].append(copy.deepcopy(d["projects"][0])), "a project is listed twice"),
    ],
)  # fmt: skip
def test_check_refuses_other_shapes(change, problem):
    data = sample()
    change(data)
    assert any(problem in p for p in page_mod.check(data)), page_mod.check(data)


def test_build_writes_the_page_and_the_sitemap_and_names_its_card_only_once_installed(tmp_path):
    path = tmp_path / "data.json"
    path.write_text(json.dumps(sample()), encoding="utf-8")
    site = tmp_path / "site"
    written = page_mod.build(path, site)
    assert written == site / "python-3.15" / "index.html"
    out = written.read_text(encoding="utf-8")
    assert f"{page_mod.BASE}og.png" in out  # the site's own image until a card is installed
    assert (site / "sitemap.xml").read_text(encoding="utf-8").count(f"<loc>{page_mod.URL}</loc>") == 1
    (site / "python-3.15" / "og.png").write_bytes(b"png")
    out = page_mod.build(path, site).read_text(encoding="utf-8")
    assert f"{page_mod.URL}og.png" in out
    assert (site / "sitemap.xml").read_text(encoding="utf-8").count(f"<loc>{page_mod.URL}</loc>") == 1


def test_a_bad_file_stops_the_build(tmp_path):
    path = tmp_path / "data.json"
    data = sample()
    data["projects"][0]["sha"] = "x"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SystemExit, match="sha isn't a commit"):
        page_mod.build(path, tmp_path / "site")


def test_share_cards_makes_its_card_only_when_given_the_file(tmp_path):
    fixed = [ROOT / "data" / n for n in ("upstream-fixes.json", "upstream-fixes-freethreaded.json", "builds.json",
                                          "upstream-proofs.json", "timeline.json")]  # fmt: skip
    assert "python-3.15" not in share_cards.cards(*fixed)
    found = share_cards.cards(*fixed, DATA)
    assert found["python-3.15"] == page_mod.card(page_mod.load(DATA))
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert isinstance(share_cards.cards(*fixed, bad)["python-3.15"], str)  # that page only, with the reason


def test_the_workflow_draws_its_card_and_builds_it_after_the_cards_are_installed():
    scan = (ROOT / ".github/workflows/scan.yml").read_text(encoding="utf-8")
    cards = scan.split("\n  cards:\n")[1].split("\n  publish:\n")[0]
    files = "data/timeline.json \\\n            data/python-3.15-projects.json data/coverage.json \\"
    assert files in cards
    step = scan.split("\n  publish:\n")[1].split("- name: Assemble the site")[1]
    install = step.index("scripts/share_cards.py install")
    assert files in step[install:]  # the same files as the draw, so the cards it recomputes are the ones drawn
    assert install < step.index("python3 scripts/build_python315_page.py data/python-3.15-projects.json _site data/coverage.json")


def test_a_long_blocker_list_shows_the_failing_ones_first_and_says_how_many_more():
    data = sample()
    many = [blocker(f"pkg{i}", "1.0", fixed_in="2.0") for i in range(6)] + [blocker("nosrc", "1.0", has_sdist=False)]
    data["projects"][3]["blockers"] = many
    assert page_mod.check(data) == []
    out = page_mod.page(data)
    row = out.split('id="caption-blocked"')[1].split(">pin/pandas<")[1].split("</tr>")[0]
    assert row.index("nosrc") < row.index("pkg0") and "and 3 more" in row and "pkg5" not in row


def test_check_wants_a_blocker_named_for_every_failing_target():
    data = sample()
    data["projects"][3]["blockers"][0]["targets"] = ["linux-x86_64"]
    assert any("no blocker named for macos-arm64, win-amd64" in p for p in page_mod.check(data))


def test_no_blocked_project_still_builds():
    data = sample()
    data["projects"] = [data["projects"][0]]
    assert page_mod.top_blocker(data) == ("", 0)


def test_projects_that_install_with_gap_wheels_say_so():
    data = sample()
    data["projects"][3]["with_gap_wheels"] = ["linux-x86_64", "win-amd64"]
    assert page_mod.check(data) == []
    out = page_mod.page(data)
    assert "<strong>pandas</strong> on Linux x86_64 and Windows x86_64." in out
    row = out.split('id="caption-blocked"')[1].split(">pin/pandas<")[1].split("</tr>")[0]
    assert "Installs today on Linux x86_64 and Windows x86_64" in row
    data["projects"][4]["with_gap_wheels"] = ["linux-x86_64"]  # it doesn't fail there
    assert any("with_gap_wheels" in p for p in page_mod.check(data))


def test_the_committed_snapshot_names_the_projects_gap_wheels_fix():
    data = json.loads(DATA.read_text(encoding="utf-8"))
    assert [p["name"] for p in page_mod.with_gap_wheels(data)] == ["Docling", "EasyOCR"]


def test_a_requires_python_that_leaves_315_out_shows_as_a_failed_install():
    data = sample()
    data["projects"][0]["py315"] = {"linux-x86_64": False, "macos-arm64": False, "win-amd64": False}
    data["projects"][0]["blockers"] = [
        {"package": "works", "version": "1.0", "fixed_in": None, "has_sdist": None, "requires_python": "!=3.15,>=3.11",
         "targets": ["linux-x86_64", "macos-arm64", "win-amd64"]}
    ]  # fmt: skip
    assert page_mod.check(data) == []
    row = page_mod.page(data).split('id="caption-blocked"')[1].split(">big/works<")[1].split("</tr>")[0]
    assert row.count("✗ fails") == 3 and "Requires-Python !=3.15,&gt;=3.11" in row and "Waiting on works to allow Python 3.15" in row
    assert page_mod.numbers(data)["fails"] == 4


# --- Each project's own page and card (python-3.15/p/OWNER/NAME/, #321) ---

FIXED = [ROOT / "data" / n for n in ("upstream-fixes.json", "upstream-fixes-freethreaded.json", "builds.json",
                                     "upstream-proofs.json", "timeline.json")]  # fmt: skip


def by_repo(data, repo):
    return next(p for p in data["projects"] if p["repo"] == repo)


def tags(text):
    """The page's <meta> tags by property or name, and its canonical link."""
    out = dict(re.findall(r'<meta (?:property|name)="([^"]+)" content="([^"]*)"', text.split("</head>")[0]))
    out["canonical"] = re.search(r'<link rel="canonical" href="([^"]+)"', text).group(1)
    return {k: html.unescape(v) for k, v in out.items()}


def test_a_blocked_project_whose_blocker_has_a_newer_release_with_the_wheel():
    data = sample()
    p = by_repo(data, "pin/pandas")
    card = page_mod.project_card(data, p)
    assert card["page"] == "python-3.15/p/pin/pandas"
    assert card["address"] == "wheelgap.github.io/tracker/python-3.15/p/pin/pandas/"
    assert (card["eyebrow"], card["colour"], card["emphasis"]) == ("Python 3.15", "freethreaded", "pandas")
    assert card["headline"] == "pandas can't install from wheels on Python 3.15"
    assert card["lines"] == ["Blocked by pandas", "It has a Python 3.15 wheel in a newer release"]
    assert page_mod.project_lines(data, p)[-1] == "pip has to build it from source"  # on the page, not the card
    assert page_mod.post_text(data, p) == (
        "pandas can't install from wheels on Python 3.15 yet: blocked by a pin on pandas (a newer release has a Python "
        "3.15 wheel)."
    )
    out = page_mod.project_page(data, p)
    platforms = out.split('id="caption-platforms"')[1].split("</table>")[0]
    assert platforms.count("✗ builds") == 3 and platforms.count("✓ wheels") == 3  # 3.15, and 3.13 or 3.14
    blockers = out.split('id="caption-blockers"')[1].split("</table>")[0]
    assert "<code>pandas</code> 2.3.3" in blockers and "pandas 3.1.2 has the wheel" in blockers
    assert "version pins keep it out" in out
    data["projects"][3]["resolved"] = False  # a pin conflict stopped the search: no "just pins" claim anywhere
    assert "pin" not in page_mod.post_text(data, p) and "version pins keep it out" not in page_mod.project_page(data, p)


def test_a_blocker_with_no_source_release_fails_outright():
    data = sample()
    p = by_repo(data, "onnx/user-a")
    card = page_mod.project_card(data, p)
    assert card["lines"] == ["Blocked by onnxruntime", "It has no Python 3.15 wheel yet"]
    assert page_mod.project_lines(data, p) == [
        "Blocked by onnxruntime", "It has no Python 3.15 wheel yet", "It has no source release for pip to build, so the install fails"
    ]
    assert page_mod.post_text(data, p) == "user-a can't install from wheels on Python 3.15 yet: blocked by onnxruntime."
    out = page_mod.project_page(data, p)
    assert out.split('id="caption-platforms"')[1].split("</table>")[0].count("✗ fails") == 3
    blockers = out.split('id="caption-blockers"')[1].split("</table>")[0]
    assert "(no source release)" in blockers and "Waiting on onnxruntime: no Python 3.15 wheel yet" in blockers


def test_a_requires_python_that_leaves_315_out_on_the_project_page():
    data = sample()
    data["projects"][0]["py315"] = dict(ALL_FAIL)
    data["projects"][0]["blockers"] = [
        {"package": "works", "version": "1.0", "fixed_in": None, "has_sdist": None, "requires_python": "!=3.15,>=3.11",
         "targets": ["linux-x86_64", "macos-arm64", "win-amd64"]}
    ]  # fmt: skip
    assert page_mod.check(data) == []
    p = data["projects"][0]
    assert page_mod.project_lines(data, p) == [
        "Blocked by works", "It doesn't allow Python 3.15 yet", "Its Requires-Python leaves Python 3.15 out, so pip won't install it"
    ]
    assert page_mod.project_card(data, p)["lines"] == ["Blocked by works", "It doesn't allow Python 3.15 yet"]  # as its way out
    out = page_mod.project_page(data, p)
    assert out.split('id="caption-platforms"')[1].split("</table>")[0].count("✗ fails") == 3
    assert "Requires-Python !=3.15,&gt;=3.11" in out and "Waiting on works to allow Python 3.15" in out


def test_a_project_that_installs_from_wheels():
    data = sample()
    p = by_repo(data, "big/works")
    card = page_mod.project_card(data, p)
    assert card["headline"] == "works installs from wheels on Python 3.15"
    assert card["lines"] == ["Every dependency has a wheel on Linux, macOS and Windows"]
    assert (card["colour"], card["emphasis"]) == ("linux_aarch64", "works")
    assert page_mod.post_text(data, p) == "works installs from wheels on Linux, macOS and Windows with Python 3.15."
    out = page_mod.project_page(data, p)
    assert 'id="caption-blockers"' not in out and "✗" not in out.split('id="caption-platforms"')[1].split("</table>")[0]
    assert check_tables(out) == ["big/works by platform"]
    # Counted on two platforms only: it says where, and why the third isn't counted. The page's headline names them;
    # the card's would run to a third line, so its first line does instead.
    data["projects"][0]["py315"]["win-amd64"] = None
    assert page_mod.project_headline(data, p) == "works installs from wheels on Linux and macOS with Python 3.15"
    card = page_mod.project_card(data, p)
    assert card["headline"] == "works installs from wheels on Python 3.15"
    assert card["lines"] == [
        "Every dependency has a wheel on Linux and macOS",
        "Windows not counted: no wheels-only install on 3.13 or 3.14 either",
    ]
    assert page_mod.project_lines(data, p) == [
        "Every dependency has a wheel on Linux and macOS",
        "Not counted on Windows: no wheels-only install there on Python 3.13 or 3.14 either",
    ]
    assert page_mod.post_text(data, p) == "works installs from wheels on Linux and macOS with Python 3.15."
    data["projects"][0]["name"] = "w"  # short enough for two lines with its one platform: kept
    data["projects"][0]["py315"]["macos-arm64"] = None
    assert page_mod.project_card(data, p)["headline"] == "w installs from wheels on Linux with Python 3.15"


def test_a_project_blocked_on_some_platforms_only_says_where():
    data = sample()
    win = by_repo(data, "win/only")
    assert page_mod.project_headline(data, win) == "only can't install from wheels on Windows with Python 3.15"
    assert "(it still does on Linux x86_64 and macOS Apple silicon)" in page_mod.project_page(data, win)
    # Not counted elsewhere (no wheels-only install there on 3.13 or 3.14 either): blocked wherever it's counted.
    linux = by_repo(data, "linux/only")
    assert page_mod.project_headline(data, linux) == "only can't install from wheels on Python 3.15"
    out = page_mod.project_page(data, linux)
    assert out.split('id="caption-platforms"')[1].split("</table>")[0].count(">–<") == 4
    assert "A dash: not counted there" in out


def test_more_than_three_blockers():
    data = sample()
    p = data["projects"][3]
    p["blockers"] = [
        blocker("nosrc", "1.0", has_sdist=False),
        blocker("waits", "1.0"),
        blocker("pinned-a", "1.0", fixed_in="2.0"),
        blocker("pinned-b", "1.0", fixed_in="2.0"),
        {**blocker("old", "1.0", fixed_in="3.0", has_sdist=None), "requires_python": "<3.15"},
    ]
    assert page_mod.check(data) == []
    assert page_mod.project_lines(data, p) == [
        "Blocked by nosrc, waits, old and 2 more",  # the card's order: can't install, no fix, then a newer release
        "3 of them install on Python 3.15 in a newer release",  # two have the wheel, one allows 3.15: said of both
        "pip would have to build 3 from source; 1 has no source release; 1 leaves Python 3.15 out of its "
        "Requires-Python, so the install fails",
    ]
    assert page_mod.post_text(data, p) == (
        "pandas can't install from wheels on Python 3.15 yet: blocked by nosrc, waits, old and 2 more."
    )
    blockers = page_mod.project_page(data, p).split('id="caption-blockers"')[1].split("</table>")[0]
    assert blockers.count("<tr>") == 6 and "more" not in blockers  # every one, unlike the row's four
    for b in p["blockers"]:  # only pins in the way: the post says so, and that the newer releases have the wheel
        b.update(fixed_in="9.0", has_sdist=True)
        b.pop("requires_python", None)
    assert page_mod.post_text(data, p) == (
        "pandas can't install from wheels on Python 3.15 yet: blocked by pins on nosrc, waits, pinned-a and 2 more "
        "(newer releases of all 5 have a Python 3.15 wheel)."
    )
    assert page_mod.project_lines(data, p)[1:] == [
        "All 5 have a Python 3.15 wheel in a newer release", "pip has to build all 5 from source"
    ]


def test_project_pages_escape_everything_from_the_data():
    data = sample()
    p = data["projects"][3]
    p["name"] = '<img src=x onerror="alert(1)">'
    p["install"] = "<script>alert(1)</script>"
    p["blockers"][0]["note"] = "<b>note</b>"
    assert page_mod.check(data) == []
    out = page_mod.project_page(data, p)
    assert "<img src=x" not in out and "<script>alert" not in out and "<b>note" not in out
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt; can&#x27;t install" in out
    share = re.search(r'<a class="share-link" href="([^"]+)">Post on X</a>', out).group(1)
    assert "<" not in share and '"' not in share and "%3Cimg%20src%3Dx" in share  # in the link, percent-encoded


@pytest.mark.parametrize("repo", ["../etc", "a/..", "./b", "a/.", "a/b/c", "a/b c", "a\\b/c", "a/b?x", ""])
def test_the_repo_pattern_refuses_names_that_arent_a_safe_folder(repo):
    data = sample()
    data["projects"][0]["repo"] = repo
    assert "projects[0].repo isn't OWNER/NAME" in page_mod.check(data)
    assert not page_mod.safe_repo(repo)


def test_a_project_listed_twice_in_another_case_is_refused():
    data = sample()
    data["projects"].append({**copy.deepcopy(data["projects"][0]), "repo": "BIG/Works"})
    assert "a project is listed twice" in page_mod.check(data)


def test_the_main_tables_link_each_projects_page():
    out = page_mod.page(sample())
    blocked = out.split('id="caption-blocked"')[1].split("</table>")[0]
    assert '<a href="p/pin/pandas/">pin/pandas</a>' in blocked
    assert f'href="https://github.com/pin/pandas/tree/{SHA}"' in blocked  # the commit checked, still linked
    packages = out.split('id="caption-packages"')[1].split("</table>")[0]
    assert '<a href="p/onnx/user-a/">onnx/user-a</a>, <a href="p/onnx/user-b/">onnx/user-b</a>' in packages
    working = out.split('id="caption-working"')[1].split("</table>")[0]
    assert '<a href="p/big/works/">big/works</a>' in working
    assert len(set(re.findall(r'href="p/([^"]+)/"', out))) == len(sample()["projects"])


def test_the_project_page_links_the_checker_for_it_and_the_full_page():
    data = sample()
    out = page_mod.project_page(data, by_repo(data, "pin/pandas"))
    box = re.search(r'<aside class="check-box" aria-label="Check this project">(.*?)</aside>', out).group(1)
    assert '<a href="../../../../check/?repo=pin/pandas&amp;py=3.15">' in box
    assert '<a href="../../../../check/?py=3.15">Check your own repo</a>' in box
    # The checker reads repo= and py= (check-logic.mjs fromQuery()), and knows 3.15.
    logic = (ROOT / "site/check/check-logic.mjs").read_text(encoding="utf-8")
    assert 'const repoText = q.get("repo");' in logic and 'list("py",' in logic
    assert "3.15" in json.loads(re.search(r"^export const PYTHONS = (\[.*?\]);", logic, re.M).group(1))
    assert '<a href="../../../">All 6 projects on Python 3.15</a>' in out
    assert '<p class="meta"><a href="../../../">Popular Python projects on Python 3.15</a></p>' in out
    assert '<a href="../../../#method">' in out
    x = re.search(r'<a class="share-link" href="([^"]+)">Post on X</a>', out).group(1)
    assert x.startswith("https://x.com/intent/post?text=pandas%20can%27t%20install") and x.endswith(
        "&amp;url=https%3A%2F%2Fwheelgap.github.io%2Ftracker%2Fpython-3.15%2Fp%2Fpin%2Fpandas%2F"
    )
    bsky = re.search(r'<a class="share-link" href="([^"]+)">Post on Bluesky</a>', out).group(1)
    assert bsky.startswith("https://bsky.app/intent/compose?text=pandas%20can%27t")
    assert bsky.endswith("%20https%3A%2F%2Fwheelgap.github.io%2Ftracker%2Fpython-3.15%2Fp%2Fpin%2Fpandas%2F")
    assert "<script" not in out  # the site's CSP allows none: the share links are plain links


def test_build_writes_every_project_page_with_its_tags_and_sitemap_entry(tmp_path):
    path = tmp_path / "data.json"
    path.write_text(json.dumps(sample()), encoding="utf-8")
    site = tmp_path / "site"
    page_mod.build(path, site)
    page_mod.build(path, site)  # twice: each entry still once
    sitemap = (site / "sitemap.xml").read_text(encoding="utf-8")
    for p in sample()["projects"]:
        url = f"{page_mod.URL}p/{p['repo']}/"
        assert sitemap.count(f"<loc>{url}</loc>") == 1
        out = (site / "python-3.15" / "p" / p["repo"] / "index.html").read_text(encoding="utf-8")
        found, card = tags(out), page_mod.project_card(sample(), p)
        assert found["canonical"] == found["og:url"] == url
        assert found["og:title"] == card["headline"] and f"<title>{html.escape(card['headline'])}</title>" in out
        assert found["og:description"] == found["description"]
        assert found["og:image"] == f"{page_mod.BASE}og.png"  # no card installed: the site's own
        assert found["twitter:card"] == "summary_large_image" and "twitter:image" not in found
        assert f'content="{html.escape(page_mod.build_pages.CSP, quote=True)}"' in out
    assert sitemap.count("<loc>") == 1 + 1 + len(sample()["projects"])  # the site, the page and each project


def test_share_cards_makes_a_card_for_each_project_from_the_same_data(tmp_path):
    data = page_mod.load(DATA)
    found = share_cards.cards(*FIXED, DATA)
    projects = {k: v for k, v in found.items() if k.startswith("python-3.15/p/")}
    assert len(projects) == len(data["projects"]) - len(page_mod.NO_CARD) == 114
    assert found["python-3.15/p/ray-project/ray"] == page_mod.project_card(data, by_repo(data, "ray-project/ray"))
    ray = found["python-3.15/p/ray-project/ray"]
    assert ray["headline"] == "Ray can't install from wheels on Python 3.15" and ray["emphasis"] == "Ray"
    assert ray["lines"] == ["Blocked by ray", "It has no Python 3.15 wheel yet"]
    ready = found["python-3.15/p/pydantic/pydantic"]
    assert ready["headline"] == "pydantic installs from wheels on Python 3.15" and ready["colour"] == "linux_aarch64"
    # One that only needs newer pins says so in its post, and nowhere claims more blockers than the data has.
    timesfm = by_repo(data, "google-research/timesfm")
    assert page_mod.post_text(data, timesfm).endswith(
        "blocked by pins on numpy and PyYAML (newer releases of both have a Python 3.15 wheel)."
    )
    for p in data["projects"]:
        if p["repo"] in page_mod.NO_CARD:
            continue
        card = found[f"python-3.15/p/{p['repo']}"]
        assert card == json.loads(json.dumps(card))
        assert ("pins on" in page_mod.post_text(data, p) or "a pin on" in page_mod.post_text(data, p)) == (
            bool(p["blockers"]) and page_mod.pins_only(p)
        )
        assert len(card["lines"]) <= 2
        assert " on Python 3.15 on " not in card["headline"] + page_mod.post_text(data, p)  # never a doubled "on"
        if p["blockers"]:  # the first names in the card's order, and the rest counted: never more than there are
            named = re.sub(r"^(Checked as \S+: blocked|Blocked) by ", "", card["lines"][0])
            more = re.search(r" and (\d+) more$", named)
            names = re.split(r", | and ", named.removesuffix(more.group(0)) if more else named)
            assert names == [b["package"] for b in page_mod.card_order(p)][: len(names)]
            assert len(names) + (int(more.group(1)) if more else 0) == len(p["blockers"])
            assert named in page_mod.post_text(data, p)
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert [k for k in share_cards.cards(*FIXED, bad) if k.startswith("python-3.15")] == ["python-3.15"]


def test_install_puts_each_projects_card_beside_its_page(tmp_path):
    path = tmp_path / "data.json"
    path.write_text(json.dumps(sample()), encoding="utf-8")
    drawn, site = tmp_path / "cards", tmp_path / "site"
    found = {k: v for k, v in share_cards.cards(*FIXED, path).items() if k.startswith("python-3.15")}
    png = (ROOT / "site" / "og.png").read_bytes()
    assert share_cards.png_size(png) == (1280, 640)
    for page, card in found.items():
        (drawn / page).mkdir(parents=True)
        (drawn / page / "og.png").write_bytes(png)
        (drawn / page / "card.json").write_text(json.dumps(card), encoding="utf-8")
    assert share_cards.install(drawn, site, found) == list(found)
    page_mod.build(path, site)
    for p in sample()["projects"]:
        folder = site / "python-3.15" / "p" / p["repo"]
        assert (folder / "og.png").read_bytes() == png
        found_tags, card = tags((folder / "index.html").read_text(encoding="utf-8")), found[f"python-3.15/p/{p['repo']}"]
        assert found_tags["og:image"] == found_tags["twitter:image"] == f"{page_mod.URL}p/{p['repo']}/og.png" == card["image"]
        assert found_tags["og:image:alt"] == found_tags["twitter:image:alt"] == card["alt"]


def test_install_never_writes_outside_the_site(tmp_path, capsys):
    card = page_mod.project_card(sample(), sample()["projects"][0])
    for page in ("python-3.15/p/../../../x", "/abs", "a//b"):
        assert share_cards.install(tmp_path / "cards", tmp_path / "site", {page: card}) == []
    assert capsys.readouterr().out.count("isn't a page's folder") == 3


def test_the_cards_first_line_names_as_many_as_fit_and_never_wraps():
    data = sample()
    p = data["projects"][3]
    p["blockers"] = [blocker(f"pkg-{i}", "1.0") for i in range(5)]
    assert page_mod.card_blocked_by(p) == "Blocked by pkg-0, pkg-1, pkg-2 and 2 more"  # three at most
    p["blockers"] = [blocker(f"package-name-{i}", "1.0") for i in range(5)]  # three don't fit on one line
    line = page_mod.card_blocked_by(p)
    assert line == "Blocked by package-name-0, package-name-1 and 3 more"
    assert page_mod.card_text.fits(line, "regular", 32, 1120)
    p["blockers"] = [blocker("x" * 60 + str(i), "1.0") for i in range(4)]  # not even one name and the rest fit
    assert page_mod.card_blocked_by(p) == "Blocked by 4 packages"
    assert page_mod.post_text(data, p).endswith("yet: blocked by 4 packages.")
    p["blockers"] = [blocker("x" * 100, "1.0")]  # a single one is named anyway (the drawing cuts it short)
    assert page_mod.card_blocked_by(p) == f"Blocked by {'x' * 100}"


COVERAGE = ROOT / "data" / "coverage.json"


def test_short_lists_name_what_cant_install_first_then_no_fix_then_by_downloads():
    data = sample()
    p = data["projects"][3]
    p["blockers"] = [
        blocker("nosrc", "1.0", has_sdist=False),  # can't install, no fix
        {**blocker("old", "1.0", has_sdist=None), "requires_python": "<3.15"},  # can't install, no allowing release
        blocker("torchish", "1.0", fixed_in="2.0", has_sdist=False),  # no sdist, but a newer release has the wheel
        blocker("Rare_Pkg", "1.0"),  # no fix: pip builds it
        blocker("tied.b", "1.0", fixed_in="2.0"),
        blocker("tied-a", "1.0", fixed_in="2.0"),
        blocker("unranked", "1.0", fixed_in="2.0"),
    ]
    assert page_mod.check(data) == []
    # Canonical names, as load_ranks() keys them; the fixed ones are the most downloaded, and still come last.
    ranks = {"rare-pkg": 4000, "tied-b": 7, "tied-a": 7, "torchish": 1, "nosrc": 300, "old": 200}
    assert [b["package"] for b in page_mod.card_order(p, ranks)] == [
        "old", "nosrc", "Rare_Pkg", "torchish", "tied.b", "tied-a", "unranked"
    ]
    assert page_mod.card_blocked_by(p, ranks) == "Blocked by old, nosrc, Rare_Pkg and 4 more"
    assert page_mod.post_text(data, p, ranks).endswith("blocked by old, nosrc, Rare_Pkg and 4 more.")
    out = page_mod.project_page(data, p, None, ranks)
    assert "Blocked by old, nosrc, Rare_Pkg and 4 more." in out  # the lede: the same order
    assert "old%2C%20nosrc%2C%20Rare_Pkg" in out  # and the share links
    # Without ranks: the same groups, in the row's order within each.
    assert [b["package"] for b in page_mod.card_order(p)] == [
        "nosrc", "old", "Rare_Pkg", "torchish", "tied.b", "tied-a", "unranked"
    ]
    # The project's own package leads its group: "pandas" here.
    p["blockers"].append(blocker("pandas", "1.0", has_sdist=False))
    assert page_mod.card_order(p, ranks)[0]["package"] == "pandas"
    # The page's table keeps the row's order (_order()).
    blockers = page_mod.project_page(data, p, None, ranks).split('id="caption-blockers"')[1].split("</table>")[0]
    assert [blockers.index(f"<code>{b['package']}</code>") for b in page_mod._order(p)] == sorted(
        blockers.index(f"<code>{b['package']}</code>") for b in p["blockers"]
    )


def test_ranks_come_from_coverage_by_canonical_name(tmp_path):
    path = tmp_path / "coverage.json"
    path.write_text(json.dumps({"packages": [{"rank": 2, "name": "PyYAML"}, {"rank": 5, "name": "pydantic_core"},
                                             {"rank": "x", "name": "bad"}, {"name": "norank"}]}), encoding="utf-8")  # fmt: skip
    assert page_mod.load_ranks(path) == {"pyyaml": 2, "pydantic-core": 5}
    p = project("a/b", 1, dict(ALL_FAIL), [blocker("other", "1"), blocker("pydantic-core", "1"), blocker("pyyaml", "1")])
    assert page_mod.card_blocked_by(p, page_mod.load_ranks(path)) == "Blocked by pyyaml, pydantic-core and other"


@pytest.mark.parametrize("content", [None, "not json", "[]", '{"packages": 3}', '{"packages": ["x"]}'])
def test_missing_or_unreadable_coverage_falls_back_to_the_rows_order(tmp_path, capsys, content):
    path = tmp_path / "coverage.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    assert page_mod.load_ranks(path) == {}
    assert "::warning::build_python315_page: no download ranks from" in capsys.readouterr().out
    data_path = tmp_path / "data.json"
    data_path.write_text(json.dumps(sample()), encoding="utf-8")
    page_mod.build(data_path, tmp_path / "site", path)  # still builds every page
    assert (tmp_path / "site" / "python-3.15" / "p" / "pin" / "pandas" / "index.html").is_file()
    found = share_cards.cards(*FIXED, data_path, path)
    assert found["python-3.15/p/pin/pandas"] == page_mod.project_card(sample(), sample()["projects"][3])


@pytest.mark.parametrize(
    "repo, line, post",
    [
        # vllm's own Requires-Python and the packages with no source release and no fix, before numba, torch and
        # torchvision, which have the wheel in a newer release.
        ("vllm-project/vllm", "Blocked by vllm, nvidia-cutlass-dsl-libs-cu12 and 15 more",
         "vLLM can't install from wheels on Python 3.15 yet: blocked by vllm, nvidia-cutlass-dsl-libs-cu12 and 15 more."),
        ("crewAIInc/crewAI", "Blocked by crewai, google-re2, pydantic_core and 2 more",
         "crewAI can't install from wheels on Python 3.15 yet: blocked by crewai, google-re2, pydantic_core and 2 more."),
        ("facefusion/facefusion", "Blocked by onnxruntime, pydantic_core, pandas and 1 more",
         "facefusion can't install from wheels on Python 3.15 yet: blocked by onnxruntime, pydantic_core, pandas and 1 more."),
        ("harry0703/MoneyPrinterTurbo", "Checked as mpt: blocked by onnxruntime, fastuuid and 2 more",
         "MoneyPrinterTurbo can't install from wheels on Python 3.15 yet (checked as mpt): blocked by onnxruntime, "
         "fastuuid and 2 more."),
        ("microsoft/graphrag", "Blocked by graphrag, onnxruntime, fastuuid and 1 more",
         "GraphRAG can't install from wheels on Python 3.15 yet: blocked by graphrag, onnxruntime, fastuuid and 1 more."),
    ],
)  # fmt: skip
def test_the_committed_datas_cards_name_the_real_blockers_first(repo, line, post):
    data, ranks = page_mod.load(DATA), page_mod.load_ranks(COVERAGE)
    p = by_repo(data, repo)
    assert page_mod.card_blocked_by(p, ranks) == line
    assert page_mod.post_text(data, p, ranks) == post
    found = share_cards.cards(*FIXED, DATA, COVERAGE)
    assert found[f"python-3.15/p/{repo}"]["lines"][0] == line
    assert found[f"python-3.15/p/{repo}"] == page_mod.project_card(data, p, ranks)
    named = line.split(" by ", 1)[1].removesuffix(".")
    assert f"Blocked by {named.split(' and ')[0]}" in page_mod._project_lede(data, p, ranks)  # the lede: same order


def test_a_requires_python_fix_is_about_allowing_315_not_about_wheels():
    data, ranks = page_mod.load(DATA), page_mod.load_ranks(COVERAGE)
    vnpy = by_repo(data, "vnpy/vnpy")  # pyside6 and co.: only Requires-Python changed in the newer releases
    assert page_mod.project_card(data, vnpy, ranks)["lines"][1] == "All 4 allow Python 3.15 in a newer release"
    assert page_mod.post_text(data, vnpy, ranks).endswith("(newer releases of all 4 allow Python 3.15).")
    assert "allow Python 3.15" in page_mod._project_lede(data, vnpy, ranks) and "wheel in a newer" not in page_mod._project_lede(data, vnpy, ranks)
    sample_data = sample()
    p = sample_data["projects"][3]
    p["blockers"] = [{**blocker("old", "1.0", fixed_in="2.0", has_sdist=None), "requires_python": "<3.15"}]
    assert page_mod.fix_line(sample_data, p) == "It allows Python 3.15 in a newer release"
    assert page_mod.post_text(sample_data, p).endswith("blocked by a pin on old (a newer release allows Python 3.15).")


def test_a_project_whose_search_stopped_at_a_version_conflict_says_so():
    data, ranks = page_mod.load(DATA), page_mod.load_ranks(COVERAGE)
    gpt = by_repo(data, "Pythagora-io/gpt-pilot")
    assert gpt["resolved"] is False and all(b["fixed_in"] for b in gpt["blockers"])
    card = page_mod.project_card(data, gpt, ranks)
    assert card["lines"][1] == "Even with newer releases, a version conflict remains" and len(card["lines"]) == 2
    assert "pin" not in page_mod.post_text(data, gpt, ranks)
    out = page_mod.project_page(data, gpt, None, ranks)
    assert "<p>The packages uv found no wheel for" in out and "Every package uv found" not in out
    assert "so there may be more" in out and "version pins keep it out" not in out
    ok = page_mod.project_page(data, by_repo(data, "google-research/timesfm"), None, ranks)
    assert "<p>Every package uv found no wheel for" in ok and "there may be more" not in ok


def test_a_project_checked_under_another_name_says_which():
    data, ranks = page_mod.load(DATA), page_mod.load_ranks(COVERAGE)
    ghidra = by_repo(data, "NationalSecurityAgency/ghidra")
    assert page_mod.checked_as(ghidra) == "pyghidra"
    card = page_mod.project_card(data, ghidra, ranks)
    assert card["headline"] == "ghidra installs from wheels on Python 3.15"
    assert card["lines"] == ["Checked as pyghidra", "Every dependency has a wheel on Linux, macOS and Windows"]
    assert page_mod.post_text(data, ghidra, ranks) == (
        "ghidra installs from wheels on Linux, macOS and Windows with Python 3.15 (checked as pyghidra)."
    )
    assert page_mod.checked_as(by_repo(data, "ray-project/ray")) is None  # ray: the same name
    assert page_mod.checked_as(by_repo(data, "nicolargo/glances")) is None  # Glances: the same, canonically
    assert page_mod.checked_as(by_repo(data, "google-research/timesfm")) is None  # its requirements.txt
    assert page_mod.checked_as(by_repo(data, "hiyouga/LlamaFactory")) is None  # pip install .
    # A ready card that's also not counted somewhere keeps to two lines.
    sample_data = sample()
    p = sample_data["projects"][0]
    p["install"], p["py315"]["win-amd64"] = "pip install other-name==1.0", None
    assert page_mod.card_lines(sample_data, p) == ["Checked as other-name", "Every dependency has a wheel on Linux and macOS (Windows not counted)"]


def test_a_project_in_no_card_keeps_its_page_without_a_card_or_share_links(tmp_path):
    assert page_mod.NO_CARD == {"MetaCubeX/mihomo"}
    data = page_mod.load(DATA)
    mihomo = by_repo(data, "MetaCubeX/mihomo")
    assert mihomo["install"].startswith("pip install .")
    assert "python-3.15/p/MetaCubeX/mihomo" not in share_cards.cards(*FIXED, DATA, COVERAGE)
    site = tmp_path / "site"
    folder = site / "python-3.15" / "p" / "MetaCubeX" / "mihomo"
    folder.mkdir(parents=True)
    (folder / "og.png").write_bytes(b"png")  # even if one were there
    page_mod.build(DATA, site, COVERAGE)
    out = (folder / "index.html").read_text(encoding="utf-8")
    assert tags(out)["og:image"] == f"{page_mod.BASE}og.png" and "share-link" not in out
    assert f"<loc>{page_mod.URL}p/MetaCubeX/mihomo/</loc>" in (site / "sitemap.xml").read_text(encoding="utf-8")
    assert '<a href="p/MetaCubeX/mihomo/">' in (site / "python-3.15" / "index.html").read_text(encoding="utf-8")


def test_a_partial_result_says_on_which_platforms_with_which_python():
    data, ranks = page_mod.load(DATA), page_mod.load_ranks(COVERAGE)
    crg = by_repo(data, "tirth8205/code-review-graph")
    assert page_mod.project_headline(data, crg) == "code-review-graph can't install from wheels on macOS with Python 3.15"
    assert page_mod.post_text(data, crg, ranks).startswith(
        "code-review-graph can't install from wheels on macOS with Python 3.15 yet: blocked by a pin on watchdog"
    )
    thefuck = by_repo(data, "nvbn/thefuck")
    assert page_mod.project_headline(data, thefuck) == "thefuck installs from wheels on Linux and macOS with Python 3.15"
    for p in data["projects"]:
        assert " on Python 3.15 on " not in page_mod.project_headline(data, p) + page_mod.post_text(data, p, ranks)


def test_the_pill_legend_only_on_a_blocked_projects_page():
    data = sample()
    assert "<strong>✗ builds</strong>" not in page_mod.project_page(data, by_repo(data, "big/works"))
    assert "<strong>✗ builds</strong>" in page_mod.project_page(data, by_repo(data, "pin/pandas"))
    linux = page_mod.project_page(data, by_repo(data, "linux/only"))
    assert "A dash: not counted there" in linux


def test_a_blocked_card_with_room_says_where_gap_wheels_get_it_installing():
    data, ranks = page_mod.load(DATA), page_mod.load_ranks(COVERAGE)
    easyocr = page_mod.project_card(data, by_repo(data, "JaidedAI/EasyOCR"), ranks)
    assert easyocr["lines"][1] == "Installs today on Linux with wheelgap's gap wheels"  # with_gap_wheels: linux-x86_64
    docling = page_mod.project_card(data, by_repo(data, "docling-project/docling"), ranks)
    assert docling["lines"][1] == "1 of them has a Python 3.15 wheel in a newer release"  # no room: line 2 is taken


# data/python-3.15-upstream.json: the waiting packages' upstream issues, linked from the page (#314).
UPSTREAM_DATA = ROOT / "data" / "python-3.15-upstream.json"


def upstream_entry(upstream="owner/repo#1", url="https://github.com/owner/repo/issues/1", state="open", checked="2026-12-07"):
    return {"upstream": upstream, "url": url, "state": state, "checked": checked}


# The packages #314 asked about: each is linked or confirmed to have no upstream issue about 3.15 wheels.
ISSUE_314 = {"onnxruntime", "h5py", "ray", "tensorflow", "fastuuid", "pyclipper", "dukpy", "quadrants", "outlines-core",
             "windows-curses"}  # fmt: skip


def test_the_committed_upstream_file_passes_its_check():
    upstream = json.loads(UPSTREAM_DATA.read_text(encoding="utf-8"))
    assert page_mod.check_upstream(upstream) == []
    linked, none_found = set(upstream["packages"]), set(upstream["none_found"])
    assert not linked & none_found
    assert ISSUE_314 <= linked | none_found, f"neither linked nor confirmed: {sorted(ISSUE_314 - linked - none_found)}"
    # And nothing listed that the page no longer waits on (a release with the wheel, or a project that now installs).
    data = json.loads(DATA.read_text(encoding="utf-8"))
    waiting = {b["package"] for p in data["projects"] if False in p["py315"].values() for b in p["blockers"] if b["fixed_in"] is None}
    assert linked | none_found <= waiting, f"no longer waiting: {sorted((linked | none_found) - waiting)}"


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda e: e.update(url="https://github.com/login?return_to=/owner/repo/issues/1"), "url isn't https://github.com/"),
        (lambda e: e.update(url="https://example.com/owner/repo/issues/1"), "url isn't https://github.com/"),
        (lambda e: e.update(url="javascript:alert(1)"), "url isn't https://github.com/"),
        (lambda e: e.update(url="https://github.com/owner/repo/issues/1#x"), "url isn't https://github.com/"),
        (lambda e: e.update(url="https://github.com/owner/repo/discussions/1"), "url isn't https://github.com/"),
        (lambda e: e.update(url="https://github.com/other/repo/issues/1"), "isn't the issue or pull request upstream names"),
        (lambda e: e.update(url="https://github.com/owner/repo/pull/2"), "isn't the issue or pull request upstream names"),
        (lambda e: e.update(upstream="owner/repo"), "upstream isn't an OWNER/NAME#number"),
        (lambda e: e.update(upstream="../x#1"), "upstream isn't an OWNER/NAME#number"),
        (lambda e: e.update(upstream="<b>/x#1"), "upstream isn't an OWNER/NAME#number"),
        (lambda e: e.update(state="merged"), "state isn't open or closed"),
        (lambda e: e.update(checked="7 Dec"), "checked isn't a YYYY-MM-DD date"),
    ],
)  # fmt: skip
def test_check_upstream_refuses_other_links(change, problem):
    entry = upstream_entry()
    change(entry)
    problems = page_mod.check_upstream({"schema": 1, "generated": "2026-12-07", "packages": {"x": entry}, "none_found": []})
    assert any(problem in p for p in problems), problems


def test_check_upstream_takes_an_issue_or_a_pull_request_in_any_case():
    for url in ("https://github.com/owner/repo/issues/1", "https://github.com/owner/repo/pull/1",
                "https://github.com/Owner/Repo/issues/1"):  # fmt: skip
        doc = {"schema": 1, "generated": "2026-12-07", "packages": {"x": upstream_entry(url=url)}, "none_found": []}
        assert page_mod.check_upstream(doc) == [], url


def test_the_page_links_the_waiting_packages_upstream_issues():
    data = sample()
    page_mod.UPSTREAM = {"onnxruntime": upstream_entry(url="https://github.com/microsoft/onnxruntime/issues/33271")}
    try:
        out = page_mod.page(data)
        blocked = out.split('id="caption-blocked"')[1].split("</table>")[0]
        row = blocked.split(">onnx/user-a<")[1].split("</tr>")[0]
        assert (
            'Waiting on onnxruntime: no Python 3.15 wheel yet '
            '(<a href="https://github.com/microsoft/onnxruntime/issues/33271">upstream: owner/repo#1</a>)' in row
        )
        # A blocker with a release that has the wheel stays a pin, not a wait, so no link.
        row = blocked.split(">pin/pandas<")[1].split("</tr>")[0]
        assert "upstream:" not in row
        packages = out.split('id="caption-packages"')[1].split("</table>")[0]
        assert packages.count("upstream: owner/repo#1") == 1
        assert "No: waiting on its maintainers (<a href=" in packages
        project = page_mod.project_page(data, by_repo(data, "onnx/user-a"))
        assert project.count("upstream: owner/repo#1") == 1
    finally:
        page_mod.UPSTREAM = {}


@pytest.mark.parametrize("content", ["not json", json.dumps({"packages": {"onnxruntime": 3}})])
def test_a_bad_upstream_file_warns_and_the_page_builds_without_links(tmp_path, capsys, content):
    path = tmp_path / "python-3.15-projects.json"
    path.write_text(json.dumps(sample()), encoding="utf-8")
    (tmp_path / "python-3.15-upstream.json").write_text(content, encoding="utf-8")
    try:
        out = page_mod.build(path, tmp_path / "site").read_text(encoding="utf-8")
    finally:
        page_mod.UPSTREAM = {}
    assert "upstream:" not in out and "Waiting on onnxruntime: no Python 3.15 wheel yet" in out
    err = capsys.readouterr().err
    assert err.startswith("::warning::build_python315_page:") and "no upstream links" in err


def test_the_build_loads_the_upstream_file_and_links_without_it_changes_nothing(tmp_path):
    path = tmp_path / "python-3.15-projects.json"
    path.write_text(json.dumps(sample()), encoding="utf-8")
    (tmp_path / "python-3.15-upstream.json").write_text(
        json.dumps({"schema": 1, "generated": "2026-12-07", "none_found": [],
                    "packages": {"onnxruntime": upstream_entry()}}), encoding="utf-8")
    out = page_mod.build(path, tmp_path / "site").read_text(encoding="utf-8")
    assert "upstream: owner/repo#1" in out
    page_mod.UPSTREAM = {}
    try:  # without the file the page builds exactly as before
        (tmp_path / "python-3.15-upstream.json").unlink()
        out = page_mod.build(path, tmp_path / "site").read_text(encoding="utf-8")
        assert "upstream:" not in out
    finally:
        page_mod.UPSTREAM = {}
