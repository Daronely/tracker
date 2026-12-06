"""The Python 3.15 projects page: scripts/build_python315_page.py (the page, its shape check and its share card), from
the committed snapshot data/python-3.15-projects.json and from small hand-made files. Offline."""

import copy
import json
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
    assert page_mod.numbers(data) == {"projects": 115, "blocked": 31, "everywhere": 28, "bump": 5, "fails": 18}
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
    assert "data/timeline.json \\\n            data/python-3.15-projects.json \\" in cards
    step = scan.split("\n  publish:\n")[1].split("- name: Assemble the site")[1]
    install = step.index("scripts/share_cards.py install")
    assert "data/timeline.json \\\n            data/python-3.15-projects.json \\" in step[install:]
    assert install < step.index("python3 scripts/build_python315_page.py data/python-3.15-projects.json _site")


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
