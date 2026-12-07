"""Offline tests for the link preview cards (scripts/share_cards.py and each page's card()) and the box at the top of
the Windows on ARM, free-threaded and history pages that links the repo checker. The card data, the og tags, the
install step's checks and the fallback need only the standard library; the drawing tests need Pillow and the DejaVu
fonts (check.yml runs them with both, SHARE_CARDS_FONTS naming the runner's font folder, and then they must run)."""

import contextlib
import io
import json
import os
import re
import struct
import tempfile
import unittest
import zlib
from html.parser import HTMLParser
from pathlib import Path

from scripts import build_free_threaded, build_platform_history, build_timeline, build_upstream_fixes
from scripts import build_windows_arm, record_proofs, share_cards

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://wheelgap.github.io/tracker/"
SHA = "0123456789abcdef0123456789abcdef01234567"
DATA = [ROOT / "data" / name for name in (
    "upstream-fixes.json", "upstream-fixes-freethreaded.json", "builds.json", "upstream-proofs.json", "timeline.json",
)]  # fmt: skip


def win_record(repo, rank, pr=None):
    record = {
        "rank": rank, "name": repo.split("/")[1], "version": "1.0", "repo": repo, "repo_url": f"https://github.com/{repo}",
        "sha": SHA, "default_branch": "main", "archived": False, "builder": "cibuildwheel", "builder_version": "v3.2.1",
        "needs_builder": None, "workflow": ".github/workflows/w.yml",
        "workflow_url": f"https://github.com/{repo}/blob/{SHA}/.github/workflows/w.yml", "job": "build",
        "change": "manual", "summary": "s", "notes": [], "diff": None, "evidence": [],
        "related": [{"title": "Add Windows ARM64 wheels", "url": f"https://github.com/{repo}/pull/{pr}", "state": "open",
                     "kind": "pull request", "number": pr}] if pr else [],
    }  # fmt: skip
    return build_upstream_fixes.add_lab(record, {})


def win_data(*records):
    return {"schema": 1, "generated": "2026-11-28T18:00:00+00:00", "fetched": None, "top": len(records),
            "candidates": 310, "method": "m", "packages": list(records)}  # fmt: skip


def proof(repo, pr, target="win_arm64", **changes):
    base = {
        "key": "", "target": target, "repo": repo, "pr": pr, "sha": SHA, "dir": ".", "run_id": 7,
        "run_url": "https://github.com/wheelgap/tracker/actions/runs/7", "date": "2026-11-28T17:00:00Z",
        "outcome": "built", "tests_ran": True, "tests_passed": True, "seconds": 100, "cibuildwheel": "4.3.5",
        "tests_summary": "=== 3 passed in 1.00s ===", "note": None, "harness": 2, "workflow_job": "w.yml:build",
        "workflow_env_applied": [], "skipped_env": [], "workflow_note": None,
    }  # fmt: skip
    if target == "win_arm64":
        base["arm64_wheels"] = 1
    else:
        base.update({"cp314t_wheels": 1, "import_check": "ok", "gil_enabled_after_import": False, "gil_module": None,
                     "extensions_total": 2, "extensions_checked": 2})  # fmt: skip
    base.update(changes)
    base["key"] = record_proofs.key(base["repo"], base["pr"], base["sha"], base["target"])
    return base


def ft_data(*records):
    return {"schema": 1, "target": "freethreaded", "generated": "2026-11-28T20:00:00+00:00", "fetched": None,
            "top": len(records), "candidates": 253, "method": "m", "packages": list(records)}  # fmt: skip


def ft_record(repo, rank, pr=None):
    record = win_record(repo, rank, pr)
    record["related"] = [dict(r, title="Build free-threaded wheels") for r in record["related"]]
    return build_upstream_fixes.add_lab(record, {}, "freethreaded")


def timeline(freethreaded=None, extensions=None):
    """The committed timeline, with its latest point's free-threaded count changed when asked."""
    data = json.loads((ROOT / "data" / "timeline.json").read_text(encoding="utf-8"))
    if freethreaded is not None:
        data["series"][-1].update(freethreaded=freethreaded, extensions=extensions)
    return data


def png(width=1280, height=640) -> bytes:
    """A real PNG of that size (one grey channel, all white), with the standard library."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    raw = b"".join(b"\x00" + b"\xff" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))  # fmt: skip


class Head(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and ("property" in a or "name" in a):
            self.meta[a.get("property") or a["name"]] = a.get("content", "")


def meta(page: str) -> dict[str, str]:
    head = Head()
    head.feed(page.split("</head>")[0])
    return head.meta


class CardDataTests(unittest.TestCase):
    """What each card says comes from the page's own numbers."""

    def test_windows_arm_card_has_the_ledes_numbers(self):
        records = [win_record("a/one", 1, 11), win_record("b/two", 2, 22), win_record("c/three", 3)]
        proofs = [proof("a/one", 11), proof("b/two", 22, tests_passed=False, tests_summary="1 failed")]
        card = build_windows_arm.card(win_data(*records), {}, proofs)
        self.assertEqual(card["eyebrow"], "Windows on ARM")
        self.assertEqual(card["headline"], "2 of the top 3 Python packages missing it have an open PR to add it")
        self.assertEqual(card["lines"], ["2 build on a real Windows ARM runner · 1 passes its own tests"])
        self.assertEqual(card["emphasis"], "2")
        self.assertEqual(card["image"], f"{BASE}platforms/windows-arm/og.png")
        self.assertEqual(card["address"], "wheelgap.github.io/tracker/platforms/windows-arm/")
        lede = re.search(r'<p class="lede">(.*?)</p>', build_windows_arm.page(win_data(*records), {}, set(), proofs)).group(1)
        self.assertIn("Of the top 3, 2 have an open pull request that adds it; 2 of those build on a real "
                      "windows-11-arm runner", lede)  # fmt: skip
        self.assertIn("and 1 of those passes its own tests there", lede)

    def test_windows_arm_card_wording_follows_the_counts(self):
        one = build_windows_arm.card(win_data(win_record("a/one", 1, 11), win_record("c/three", 3)), {}, [])
        self.assertEqual(one["headline"], "1 of the top 2 Python packages missing it has an open PR to add it")
        self.assertEqual(one["lines"], [])  # no proof built: no second line
        built = build_windows_arm.card(win_data(win_record("a/one", 1, 11)), {}, [proof("a/one", 11)])
        self.assertEqual(built["lines"], ["1 builds on a real Windows ARM runner · 1 passes its own tests"])

    def test_free_threaded_card_has_the_history_pages_share_and_the_pages_prs(self):
        records = [ft_record("a/one", 1, 12), ft_record("b/two", 2, 13), ft_record("c/three", 3)]
        kept = proof("a/one", 12, "freethreaded")
        turned_on = proof("b/two", 13, "freethreaded", gil_enabled_after_import=True, gil_module="two._c")
        windows = proof("b/two", 13)  # another target's proof never counts here
        data = ft_data(*records)
        card = build_free_threaded.card(data, {}, [kept, turned_on, windows], timeline(3, 10))
        self.assertEqual(card["eyebrow"], "Free-threaded Python")
        self.assertEqual(card["headline"], "30% of top Python extension packages ship a build for it")
        self.assertEqual(card["emphasis"], "30%")
        self.assertEqual(card["lines"], ["2 of the top 3 without one have an open PR about it",
                                         "1 of those kept the GIL off on import in a proof run"])  # fmt: skip
        page = build_free_threaded.page(data, {}, set(), [kept, turned_on, windows])
        self.assertIn("Of the top 3, 2 have an open pull request about free-threading", page)
        self.assertIn("<strong>1 of the 2 packages with an open pull request</strong> have a proof of it that built "
                      "3.14t wheels and kept the GIL off on import", page)  # fmt: skip
        # No proofs: no verified line on the card, and no note on the page.
        bare = build_free_threaded.card(data, {}, [], timeline(3, 10))
        self.assertEqual(bare["lines"], ["2 of the top 3 without one have an open PR about it"])
        self.assertNotIn("packages with an open pull request</strong>", build_free_threaded.page(data, {}, set(), []))

    def test_free_threaded_share_is_the_history_pages_figure(self):
        committed = timeline()
        shown = next(s for s in build_platform_history.stats(committed["series"]) if s["key"] == "freethreaded")
        card = build_free_threaded.card(ft_data(ft_record("a/one", 1)), {}, [], committed)
        self.assertTrue(card["headline"].startswith(shown["value"].split(" → ")[1] + " of top Python extension"))

    def test_history_card_is_the_charts_headline_lines(self):
        committed = timeline()
        card = build_platform_history.card(committed)
        page = build_platform_history.page(committed, set(), 5000)
        self.assertEqual(card["headline"], re.search(r"<h1>(.*?)</h1>", page).group(1).replace("&#x27;", "'"))
        self.assertRegex(card["headline"], r"^Python's platform shifts, 2019–20\d\d$")
        stats = {s["key"]: s["value"].split(" → ")[1] for s in build_platform_history.stats(committed["series"])}
        lines = card["chart"]["lines"]
        self.assertEqual({line["key"] for line in lines}, set(stats))  # the headline's four
        for line in lines:
            with self.subTest(line=line["key"]):
                self.assertEqual(line["end"], stats[line["key"]])
                self.assertIn(f"{line['name']} {line['end']}", card["alt"])
                self.assertTrue(all(0 <= at <= 1 and 0 <= value <= 100 for at, value in line["points"]))
                self.assertEqual(line["points"][-1][0], 1.0)  # the latest point is at the axis's end
        self.assertEqual(card["chart"]["years"][0], [0.0, "2019"])
        self.assertTrue(card["alt"].startswith(f"Line chart: {card['headline']}. Share of top compiled"))

    def test_cards_come_from_the_same_files_as_the_pages(self):
        found = share_cards.cards(*DATA)
        self.assertEqual(set(found), {"platforms/windows-arm", "platforms/free-threaded", "platforms/history"})
        data, lab, proofs = build_windows_arm.load(DATA[0], DATA[2], DATA[3])
        self.assertEqual(found["platforms/windows-arm"], build_windows_arm.card(data, lab, proofs))
        for card in found.values():
            self.assertIsInstance(card, dict, card)
            self.assertEqual(json.loads(json.dumps(card)), card)  # what card.json holds compares equal

    def test_a_bad_file_means_no_card_for_that_page_only(self):
        with tempfile.TemporaryDirectory() as temp:
            bad = Path(temp) / "timeline.json"
            bad.write_text('{"schema": 2}', encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                found = share_cards.cards(*DATA[:4], bad)
        self.assertIsInstance(found["platforms/windows-arm"], dict)
        self.assertIsInstance(found["platforms/free-threaded"], str)
        self.assertIsInstance(found["platforms/history"], str)

    def test_colours_are_the_stylesheets(self):
        css = (ROOT / "site" / "style.css").read_text(encoding="utf-8")
        brand = (ROOT / "site" / "brand.css").read_text(encoding="utf-8")
        light = {
            "--c": css.split("@media (prefers-color-scheme: dark)")[0],
            "--wg": brand.split("@media (prefers-color-scheme: dark)")[0],
        }
        for name, value in share_cards.COLOURS.items():
            prefix = "--c" if name in build_timeline.KEYS else "--wg"
            with self.subTest(name=name):
                self.assertIn(f"{prefix}-{name}: {value};", light[prefix])
        favicon = (ROOT / "site" / "favicon.svg").read_text(encoding="utf-8")
        self.assertIn(share_cards.NAVY, favicon)
        self.assertIn(share_cards.AMBER, favicon)


class BuildTests(unittest.TestCase):
    """The pages name their own card only once it's in the site; otherwise the site's og.png."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.site = Path(temp.name) / "_site"
        self.site.mkdir()
        (self.site / "sitemap.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n</urlset>\n',
            encoding="utf-8",
        )

    def build_all(self, timeline_path=DATA[4]) -> dict[str, str]:
        with contextlib.redirect_stdout(io.StringIO()):
            build_free_threaded.build(DATA[1], DATA[2], ROOT / "data/coverage.json", self.site, DATA[3], timeline_path)
            build_windows_arm.build(DATA[0], DATA[2], ROOT / "data/coverage.json", self.site, DATA[3])
            build_platform_history.build(DATA[4], ROOT / "data/coverage.json", self.site)
        return {page: (self.site / "platforms" / page / "index.html").read_text(encoding="utf-8")
                for page in ("windows-arm", "free-threaded", "history")}  # fmt: skip

    def install(self) -> list[str]:
        drawn = self.site.parent / "cards"
        for page, card in share_cards.cards(*DATA).items():
            (drawn / page).mkdir(parents=True)
            (drawn / page / "og.png").write_bytes(png())
            (drawn / page / "card.json").write_text(json.dumps(card), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            return share_cards.install(drawn, self.site, share_cards.cards(*DATA))

    def test_without_cards_the_pages_keep_the_sites_image(self):
        for page, text in self.build_all().items():
            with self.subTest(page=page):
                tags = meta(text)
                self.assertEqual(tags["og:image"], f"{BASE}og.png")
                self.assertTrue(tags["og:image:alt"].startswith("wheelgap tracker:"))
                self.assertEqual(tags["twitter:card"], "summary_large_image")
                self.assertNotIn("twitter:image", tags)

    def test_with_cards_each_page_names_its_own(self):
        self.assertEqual(len(self.install()), 3)
        found = share_cards.cards(*DATA)
        for page, text in self.build_all().items():
            with self.subTest(page=page):
                tags, card = meta(text), found[f"platforms/{page}"]
                image = f"{BASE}platforms/{page}/og.png"
                self.assertEqual(tags["og:image"], image)
                self.assertEqual(tags["twitter:image"], image)
                self.assertEqual(tags["twitter:card"], "summary_large_image")
                self.assertEqual((tags["og:image:width"], tags["og:image:height"]), ("1280", "640"))
                self.assertEqual(tags["og:image:alt"], card["alt"])
                self.assertEqual(tags["twitter:image:alt"], card["alt"])
                self.assertIn(card["headline"], card["alt"])
                self.assertTrue((self.site / "platforms" / page / "og.png").is_file())
        windows = found["platforms/windows-arm"]["alt"]
        self.assertRegex(windows, r"^Windows on ARM: \d+ of the top \d+ Python packages missing it ha(s|ve) an open PR")

    def test_free_threaded_needs_a_good_timeline_for_its_card(self):
        self.install()
        with contextlib.redirect_stdout(io.StringIO()):
            build_free_threaded.build(DATA[1], DATA[2], ROOT / "data/coverage.json", self.site, DATA[3])
        page = (self.site / "platforms/free-threaded/index.html").read_text(encoding="utf-8")
        self.assertEqual(meta(page)["og:image"], f"{BASE}og.png")  # no --timeline: nothing to say the share
        bad = self.site.parent / "bad.json"
        bad.write_text("[]", encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            build_free_threaded.build(DATA[1], DATA[2], ROOT / "data/coverage.json", self.site, DATA[3], bad)
        page = (self.site / "platforms/free-threaded/index.html").read_text(encoding="utf-8")
        self.assertEqual(meta(page)["og:image"], f"{BASE}og.png")
        self.assertIn("::warning::build_free_threaded: no link preview card", out.getvalue())


class InstallTests(unittest.TestCase):
    """The publish job copies a card in only if it's a 1280x640 PNG drawn from this build's numbers."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.drawn, self.site = Path(temp.name) / "cards", Path(temp.name) / "_site"
        self.found = share_cards.cards(*DATA)
        for page, card in self.found.items():
            (self.drawn / page).mkdir(parents=True)
            (self.drawn / page / "og.png").write_bytes(png())
            (self.drawn / page / "card.json").write_text(json.dumps(card, indent=1), encoding="utf-8")

    def run_install(self) -> tuple[list[str], str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            done = share_cards.install(self.drawn, self.site, self.found)
        return done, out.getvalue()

    def test_good_cards_are_copied(self):
        done, warnings = self.run_install()
        self.assertEqual(done, list(self.found))
        self.assertEqual(warnings, "")
        self.assertEqual((self.site / "platforms/history/og.png").read_bytes(), png())

    def test_a_card_drawn_from_other_numbers_is_left_out(self):
        page = "platforms/windows-arm"
        other = dict(self.found[page], headline=self.found[page]["headline"].replace("of the top", "of the top 1"))
        (self.drawn / page / "card.json").write_text(json.dumps(other), encoding="utf-8")
        done, warnings = self.run_install()
        self.assertNotIn(page, done)
        self.assertIn(f"::warning::share_cards: not using the {page} card (it was drawn from other numbers", warnings)
        self.assertFalse((self.site / page / "og.png").exists())
        self.assertEqual(len(done), 2)  # the others still go in

    def test_only_a_whole_1280x640_png(self):
        page = "platforms/free-threaded"
        for bad, why in ((png(1200, 630), "isn't a 1280x640 PNG (1200x630)"), (png()[:-12], "isn't a 1280x640 PNG"),
                         (b"<svg/>", "isn't a 1280x640 PNG"), (b"\0" * (share_cards.MAX_PNG + 1), "is over")):
            with self.subTest(why=why):
                (self.drawn / page / "og.png").write_bytes(bad)
                done, warnings = self.run_install()
                self.assertNotIn(page, done)
                self.assertIn(why, warnings)
        self.assertEqual(share_cards.png_size(png()), (1280, 640))
        broken = bytearray(png())
        broken[20] ^= 1  # the IHDR's CRC no longer matches
        self.assertIsNone(share_cards.png_size(bytes(broken)))

    def test_links_and_missing_files_are_refused(self):
        page = "platforms/history"
        target = self.drawn.parent / "elsewhere.png"
        target.write_bytes(png())
        (self.drawn / page / "og.png").unlink()
        (self.drawn / page / "og.png").symlink_to(target)
        (self.drawn / "platforms/windows-arm/card.json").unlink()
        done, warnings = self.run_install()
        self.assertEqual(done, ["platforms/free-threaded"])
        self.assertIn("og.png is missing or not a regular file", warnings)
        self.assertIn("card.json is missing or not a regular file", warnings)

    def test_nothing_drawn_warns_for_each_page_and_installs_nothing(self):
        self.drawn = self.drawn.parent / "never"
        done, warnings = self.run_install()
        self.assertEqual(done, [])
        self.assertEqual(warnings.count("::warning::"), 3)
        self.assertEqual(share_cards.main(["install", str(self.drawn), str(self.site), *map(str, DATA)]), 0)

    def test_drawing_without_the_fonts_fails_and_writes_nothing(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = share_cards.main(["draw", str(self.site / "x"), *map(str, DATA), "--fonts", str(self.site)])
        self.assertEqual(code, 1)
        self.assertIn("::warning::share_cards: can't draw the link preview cards: no DejaVuSans-Bold.ttf, DejaVuSans.ttf", out.getvalue())
        self.assertFalse((self.site / "x").exists())


class CheckBoxTests(unittest.TestCase):
    """The box at the top of each page links the repo checker with the page's platform or Python picked."""

    PAGES = {
        "windows-arm": ("check/?t=win-arm64", "Windows on ARM", "uvx wheelgap requirements.txt -t win-arm64"),
        "free-threaded": ("check/?py=3.14t", "free-threaded Python", "uvx wheelgap requirements.txt -p 3.14t"),
        "history": ("check/?t=win-arm64&amp;py=3.14t", "Windows on ARM or free-threaded Python",
                    "uvx wheelgap requirements.txt -p 3.14,3.14t -t all"),
    }  # fmt: skip

    def pages(self) -> dict[str, str]:
        win = json.loads(DATA[0].read_text(encoding="utf-8"))
        ft = json.loads(DATA[1].read_text(encoding="utf-8"))
        return {
            "windows-arm": build_windows_arm.page(win, {}, set()),
            "free-threaded": build_free_threaded.page(ft, {}, set()),
            "history": build_platform_history.page(timeline(), set(), 5000),
        }

    def test_each_page_has_the_box_before_its_first_section(self):
        logic = (ROOT / "site/check/check-logic.mjs").read_text(encoding="utf-8")
        platforms = set(re.findall(r'^  \["([a-z0-9_-]+)", "', logic, re.M))
        pythons = set(json.loads(re.search(r"^export const PYTHONS = (\[.*?\]);", logic, re.M).group(1)))
        self.assertIn("win-arm64", platforms)
        for page, text in self.pages().items():
            href, what, command = self.PAGES[page]
            with self.subTest(page=page):
                box = re.search(r'<aside class="check-box" aria-label="Check your project">(.*?)</aside>', text).group(1)
                self.assertEqual(text.count('class="check-box"'), 1)
                main = text.split('<main class="wrap">')[1]
                self.assertTrue(main.startswith('<aside class="check-box"'))  # right after the lede
                self.assertIn(f'<a href="../../{href}">Paste a GitHub repo and see which of your dependencies lack a '
                              f"wheel for {what}, in your browser", box)  # fmt: skip
                self.assertIn(f"<p>Or from a terminal: <code>{command}</code></p>", box)
                self.assertTrue(box.startswith("<p><strong>Is your project affected?</strong> "))
                self.assertNotRegex(box.lower(), r"star|share")
                # The link is to the checker's page, with only targets it knows (check-logic.mjs presetFromQuery()).
                query = href.split("?")[1].replace("&amp;", "&")
                for key, value in (part.split("=") for part in query.split("&")):
                    self.assertIn(value, platforms if key == "t" else pythons)
                self.assertTrue((ROOT / "site" / "check" / "index.html").is_file())
        # The bottom links are still there.
        self.assertIn('<a href="../../platforms/">Wheel coverage by platform</a></p>', self.pages()["windows-arm"])

    def test_the_box_has_its_styles(self):
        css = (ROOT / "site" / "style.css").read_text(encoding="utf-8")
        self.assertIn(".check-box {", css)
        self.assertIn("border-left: 4px solid var(--accent)", css)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.scan = (ROOT / ".github/workflows/scan.yml").read_text(encoding="utf-8")

    def test_cards_are_drawn_in_a_read_only_job_and_checked_before_the_pages(self):
        job = self.scan.split("\n  cards:\n")[1].split("\n  publish:\n")[0]
        self.assertIn("permissions:\n      contents: read", job)
        self.assertIn("continue-on-error: true", job)
        self.assertIn('uv run --no-project --with "$PILLOW" python scripts/share_cards.py draw cards', job)
        self.assertRegex(self.scan, r'\n  PILLOW: "pillow==\d+\.\d+\.\d+"\n')
        publish = self.scan.split("\n  publish:\n")[1]
        self.assertIn("needs: [scan, commit, cards]", publish)
        self.assertNotIn("needs.cards", publish)  # a cards failure never stops the publish
        self.assertNotIn("PILLOW", publish)  # no third-party code where the deploy token is
        step = publish.split("- name: Assemble the site")[1]
        install = step.index("scripts/share_cards.py install")
        for page in ("build_free_threaded.py", "build_windows_arm.py", "build_platform_history.py"):
            self.assertLess(install, step.index(page), page)
        self.assertIn("--timeline data/timeline.json", step)

    def test_check_workflow_draws_the_cards_with_the_same_pillow(self):
        check = (ROOT / ".github/workflows/check.yml").read_text(encoding="utf-8")
        self.assertIn("sed -n 's/^  PILLOW: \"\\(.*\\)\"$/\\1/p' .github/workflows/scan.yml", check)
        self.assertIn('--with "$pin" pytest@8.4.2 tests/test_share_cards.py', check)
        self.assertIn("SHARE_CARDS_FONTS: /usr/share/fonts/truetype/dejavu", check)


def _drawing_setup():
    """(fonts, None) when the drawing tests can run, else (None, why they're skipped). With SHARE_CARDS_FONTS set
    (check.yml), Pillow and the fonts must be there."""
    required = os.environ.get("SHARE_CARDS_FONTS")
    try:
        import PIL  # noqa: F401
    except ImportError:
        if required:
            raise
        return None, "needs Pillow"
    try:
        return share_cards.font_paths(Path(required) if required else share_cards.FONT_DIR), None
    except FileNotFoundError:
        if required:
            raise
        return None, "needs the DejaVu fonts (set SHARE_CARDS_FONTS)"


FONTS, SKIP = _drawing_setup()


@unittest.skipIf(FONTS is None, SKIP or "")
class DrawingTests(unittest.TestCase):
    def test_each_card_draws_what_it_says(self):
        for page, card in share_cards.cards(*DATA).items():
            with self.subTest(page=page):
                image, drawn = share_cards.draw(card, FONTS)
                self.assertEqual((image.size, image.mode), ((1280, 640), "RGB"))
                text = " ".join(" ".join(drawn).split())
                self.assertIn("wheel", drawn)
                self.assertIn("gap", drawn)
                self.assertIn(card["address"], drawn)
                if card["chart"]:
                    self.assertIn(card["headline"], drawn)
                    for line in card["chart"]["lines"]:
                        self.assertIn(f"{line['name']} ", drawn)
                        self.assertIn(line["end"], drawn)
                else:
                    self.assertIn(card["eyebrow"].upper(), drawn)
                    self.assertIn(card["headline"], text)  # drawn word by word, wrapped
                    for line in card["lines"]:
                        self.assertIn(line, text)

    def test_drawn_cards_install_and_the_pages_name_them(self):
        with tempfile.TemporaryDirectory() as temp:
            out, site = Path(temp) / "cards", Path(temp) / "_site"
            with contextlib.redirect_stdout(io.StringIO()):
                code = share_cards.main(["draw", str(out), *map(str, DATA), "--fonts", str(FONTS["bold"].parent)])
                done = share_cards.install(out, site, share_cards.cards(*DATA))
            self.assertEqual(code, 0)
            self.assertEqual(len(done), 3)
            for page in done:
                data = (site / page / "og.png").read_bytes()
                self.assertEqual(share_cards.png_size(data), (1280, 640))
                self.assertLess(len(data), share_cards.MAX_PNG)
                self.assertFalse((out / page / "og.png.part").exists())

    def test_a_long_headline_wraps_inside_the_card(self):
        card = build_windows_arm.card(win_data(win_record("a/one", 1, 11)), {}, [])
        card["headline"] = " ".join(["supercalifragilistic"] * 12)
        canvas = share_cards.Canvas(FONTS)
        size, lines = share_cards.fit(canvas, card["headline"], "bold", (68, 64, 60, 56, 52, 48), 1120, 3)
        self.assertEqual(size, 48)
        self.assertTrue(all(canvas.width(line, "bold", size) <= 1120 for line in lines))
        image, _ = share_cards.draw(card, FONTS)
        self.assertEqual(image.size, (1280, 640))

    def laid_out(self, card):
        """The texts drawn for a card and where: the wordmark's two, the address, then the rest."""
        canvas = share_cards.Canvas(FONTS)
        share_cards._frame(canvas, card)
        share_cards._text_card(canvas, card)
        return canvas.drawn, canvas.boxes

    def assert_fits(self, card):
        drawn, boxes = self.laid_out(card)
        address, content = boxes[2], boxes[3:]
        width, height, margin = share_cards.WIDTH, share_cards.HEIGHT, share_cards.MARGIN
        for text, (left, top, right, bottom) in zip(drawn, boxes):
            self.assertGreaterEqual(left, margin - 4, text)  # a "j" hangs a little to the left
            self.assertLessEqual(right, width - margin + 1, text)  # inside the margins
            self.assertLessEqual(bottom, height - share_cards.BAR, text)
        wordmark = max(box[3] for box in boxes[:2])
        for text, box in zip(drawn[3:], content):
            self.assertGreater(box[1], wordmark, text)  # below the wordmark
            self.assertLess(box[3], address[1], text)  # and above the address
        return drawn

    def test_the_card_text_widths_are_the_fonts(self):
        from scripts import card_text

        canvas = share_cards.Canvas(FONTS)
        for kind in ("regular", "bold"):
            for char in card_text.CHARS:
                with self.subTest(kind=kind, char=char):
                    self.assertAlmostEqual(card_text.width(char, kind, 1000), canvas.width(char, kind, 1000), delta=1)
            # A line is the sum of its letters, less any kerning (Pillow's raqm layout applies it, its basic one
            # doesn't) and give or take the font's hinting at the drawn size. So a line card_text says fits always
            # does: never more than its sum and the slack.
            for line in ("Blocked by nvidia-cutlass-dsl-libs-cu12, AVAWAY To and 14 more", "Every dependency has a wheel"):
                for size in (24, 32, 48, 68):
                    with self.subTest(kind=kind, size=size, line=line):
                        self.assertLessEqual(canvas.width(line, kind, size), card_text.width(line, kind, size) / card_text.SLACK)

    def test_every_python_315_project_card_fits(self):
        python315 = ROOT / "data" / "python-3.15-projects.json"
        coverage = ROOT / "data" / "coverage.json"  # as the workflow draws them: blockers by download rank
        found = {k: v for k, v in share_cards.cards(*DATA, python315, coverage).items() if k.startswith("python-3.15/p/")}
        self.assertEqual(len(found), 114)  # all but build_python315_page.NO_CARD's
        canvas = share_cards.Canvas(FONTS)
        for page, card in found.items():
            with self.subTest(page=page):
                self.assertLessEqual(len(card["lines"]), 2)
                for line in card["lines"]:  # each on one line, at the largest size
                    self.assertEqual(share_cards.wrap(canvas, line, "regular", 32, 1120), [line])
                if card["colour"] == "linux_aarch64" and not card["headline"].endswith(" 3.15"):
                    # A ready card names its platforms in the headline only if that keeps it to two lines.
                    self.assertEqual(len(share_cards.wrap(canvas, card["headline"], "bold", 68, 1120)), 2)
                drawn = self.assert_fits(card)
                text = " ".join(" ".join(drawn).split())
                self.assertIn(card["address"], drawn)
                self.assertIn(card["headline"], text)
                for line in card["lines"]:
                    self.assertIn(line, text)

    def test_the_longest_name_and_a_long_blocker_list_fit(self):
        from scripts import build_python315_page

        data = build_python315_page.load(ROOT / "data" / "python-3.15-projects.json")
        canvas = share_cards.Canvas(FONTS)
        widest = max(data["projects"], key=lambda p: canvas.width(p["name"], "bold", 68))["name"]
        longest = max(data["projects"], key=lambda p: len(p["repo"]))["repo"]
        self.assertEqual(longest, "python-telegram-bot/python-telegram-bot")
        # The widest name with the longest address and vLLM's 17 blockers, the most in the data.
        vllm = next(p for p in data["projects"] if p["repo"] == "vllm-project/vllm")
        self.assertEqual(len(vllm["blockers"]), max(len(p["blockers"]) for p in data["projects"]))
        card = build_python315_page.project_card(data, dict(vllm, name=widest, repo=longest))
        self.assertEqual(card["headline"], f"{widest} can't install from wheels on Python 3.15")
        self.assertNotIn("…", " ".join(self.assert_fits(card)))  # it fits without cutting anything
        # Longer than any GitHub name (39 for an owner, 100 for a repo) and the check()'s 100 for a name: clipped.
        project = dict(vllm, name="N" * 100, repo=f"{'o' * 39}/{'r' * 100}")
        drawn = self.assert_fits(build_python315_page.project_card(data, project))
        self.assertTrue(any(text.endswith("…") for text in drawn))


if __name__ == "__main__":
    unittest.main()
