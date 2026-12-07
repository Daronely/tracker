"""Link preview cards (og:image, 1280x640 PNG) for the Windows on ARM, free-threaded, Platform history and Python 3.15
pages, and for each project's page under python-3.15/p/, from the same data and the same functions as the pages (each
page module's card(), and build_python315_page.project_card()), so a card's numbers are the page's.

    # The publish workflow's cards job: draw each card. Needs Pillow and the DejaVu fonts (the runner's
    # fonts-dejavu-core, or --fonts DIR with DejaVuSans.ttf, DejaVuSans-Bold.ttf, DejaVuSansMono.ttf and
    # DejaVuSansMono-Bold.ttf).
    python scripts/share_cards.py draw OUT FIXES FT_FIXES BUILDS PROOFS TIMELINE [PYTHON315 [COVERAGE]] [--fonts DIR]

    # The publish job, standard library only, before the three pages are built: copy each card into the site, but
    # only if it was drawn from the card this data gives (OUT/<page>/card.json) and is a 1280x640 PNG.
    python scripts/share_cards.py install OUT SITE FIXES FT_FIXES BUILDS PROOFS TIMELINE [PYTHON315 [COVERAGE]]

FIXES and FT_FIXES are data/upstream-fixes.json and data/upstream-fixes-freethreaded.json, BUILDS data/builds.json,
PROOFS data/upstream-proofs.json and TIMELINE data/timeline.json; PYTHON315, if given, is
data/python-3.15-projects.json, for the Python 3.15 projects page's card and one for each project's page
(build_python315_page.py); COVERAGE, data/coverage.json, gives the download ranks a project's card names its blockers
in (draw and install must both be given it, or neither). Each page links its own card only if its og.png is
in the site (build_windows_arm.py, build_free_threaded.py --timeline, build_platform_history.py); a card that wasn't
drawn or installed warns, and that page keeps the site's og.png. The draw step runs third-party code (Pillow), so it
is a job of its own with a read-only token, and install trusts nothing it uploaded beyond a PNG it checks.
"""

from __future__ import annotations

import json
import os
import struct
import sys
import zlib
from pathlib import Path

if __package__:  # imported as scripts.share_cards (the tests)
    from . import build_free_threaded, build_platform_history, build_python315_page, build_windows_arm
else:
    import build_free_threaded
    import build_platform_history
    import build_python315_page
    import build_windows_arm

WIDTH, HEIGHT = 1280, 640
MAX_PNG = 1_000_000  # bytes; a card is about 60 KB
MAX_JSON = 200_000
FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")  # Ubuntu's fonts-dejavu-core, on GitHub's ubuntu runners
FONTS = {
    "bold": "DejaVuSans-Bold.ttf",
    "regular": "DejaVuSans.ttf",
    "mono": "DejaVuSansMono.ttf",
    "mono-bold": "DejaVuSansMono-Bold.ttf",
}
# The site's light colours (site/brand.css's --wg-* and site/style.css's --c-*; tests/test_share_cards.py keeps them
# the same) and the wordmark's (site/favicon.svg, site/og.png).
COLOURS = {
    "bg": "#f8f9fa",
    "text": "#1a1f2c",
    "muted": "#596579",
    "line": "#e2e8f0",
    "intel_mac": "#2a78d6",
    "apple_silicon": "#e87ba4",
    "linux_aarch64": "#008300",
    "win_arm64": "#6250d6",
    "freethreaded": "#eb6834",
}
NAVY, AMBER = "#1f4e79", "#f2a900"
SCALE = 2  # drawn at twice the size and scaled down, so the lines and the logo's arcs are smooth


def cards(
    fixes: Path, ft_fixes: Path, builds: Path, proofs: Path, timeline: Path, python315: Path | None = None,
    coverage: Path | None = None,
) -> dict[str, dict | str]:
    """Each page's card (its path in the site: the card), or why there's none, from the files the pages are built
    from, read by the pages' own load()."""
    makers = {
        "platforms/windows-arm": lambda: build_windows_arm.card(*build_windows_arm.load(fixes, builds, proofs)),
        "platforms/free-threaded": lambda: build_free_threaded.card(
            *build_free_threaded.load(ft_fixes, builds, proofs), build_platform_history.load(timeline)
        ),
        "platforms/history": lambda: build_platform_history.card(build_platform_history.load(timeline)),
    }
    if python315 is not None:  # the Python 3.15 projects page (build_python315_page.py), when its data is given
        makers["python-3.15"] = lambda: build_python315_page.card(build_python315_page.load(python315))
        try:
            data = build_python315_page.load(python315)
        except SystemExit:  # the page's own card above says why; without the page there are no project pages
            data = {"projects": []}
        ranks = build_python315_page.load_ranks(coverage) if data["projects"] else {}
        for project in data["projects"]:  # each project's page, python-3.15/p/OWNER/NAME, but those with no card
            if project["repo"] in build_python315_page.NO_CARD:
                continue
            page = build_python315_page.project_url(project).removeprefix(build_python315_page.BASE).strip("/")
            makers[page] = lambda p=project: build_python315_page.project_card(data, p, ranks)
    out: dict[str, dict | str] = {}
    for page, make in makers.items():
        try:
            card = make()
        except (SystemExit, Exception) as error:  # a page's load() exits on a file of another shape
            out[page] = str(error) or type(error).__name__
            continue
        assert card["page"] == page, card["page"]
        out[page] = card
    return out


# --- Checking a drawn card (standard library) ---


def png_size(data: bytes) -> tuple[int, int] | None:
    """A PNG's (width, height) from its IHDR chunk, or None if the bytes aren't a whole PNG file."""
    if len(data) < 57 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    length, kind = struct.unpack(">I4s", data[8:16])
    if kind != b"IHDR" or length != 13:
        return None
    if struct.unpack(">I", data[29:33])[0] != zlib.crc32(data[12:29]):
        return None
    if data[-12:] != b"\x00\x00\x00\x00IEND\xaeB`\x82":
        return None
    return struct.unpack(">II", data[16:24])


def _read(path: Path, root: Path, limit: int) -> bytes:
    """A regular file under root, no bigger than limit; OSError or ValueError otherwise."""
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path.name} is missing or not a regular file")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"{path.name} is outside {root}")
    if path.stat().st_size > limit:
        raise ValueError(f"{path.name} is over {limit:,} bytes")
    return path.read_bytes()


def checked(folder: Path, root: Path, card: dict) -> bytes:
    """The PNG drawn for `card` in folder (og.png, with the card it was drawn from as card.json), once it's known to
    be a 1280x640 PNG drawn from exactly this card; ValueError (or OSError) saying why not otherwise."""
    drawn = json.loads(_read(folder / "card.json", root, MAX_JSON))
    if drawn != json.loads(json.dumps(card)):
        raise ValueError("it was drawn from other numbers than this build's")
    png = _read(folder / "og.png", root, MAX_PNG)
    size = png_size(png)
    if size != (WIDTH, HEIGHT):
        raise ValueError(f"og.png isn't a {WIDTH}x{HEIGHT} PNG" + (f" ({size[0]}x{size[1]})" if size else ""))
    return png


def install(drawn: Path, site: Path, found: dict[str, dict | str]) -> list[str]:
    """Copy each checked card into the site as <site>/<page>/og.png; warn about the rest. The pages installed."""
    done = []
    for page, card in found.items():
        if not page or {"", ".", ".."} & set(page.split("/")):  # never outside the site (the pages' check() refuses these)
            print(f"::warning::share_cards: not using a card for {page!r}, which isn't a page's folder")
            continue
        if isinstance(card, str):
            print(f"::warning::share_cards: no link preview card for {page} ({card}), so it uses the site's og.png")
            continue
        try:
            png = checked(drawn / page, drawn, card)
        except (OSError, ValueError) as error:
            print(f"::warning::share_cards: not using the {page} card ({error}), so it uses the site's og.png")
            continue
        out = site / page
        out.mkdir(parents=True, exist_ok=True)
        (out / "og.png").write_bytes(png)
        done.append(page)
    return done


# --- Drawing (Pillow) ---


def font_paths(directory: Path = FONT_DIR) -> dict[str, Path]:
    """The four DejaVu fonts the cards use, checked to be there."""
    paths = {key: directory / name for key, name in FONTS.items()}
    missing = [path.name for path in paths.values() if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"no {', '.join(missing)} in {directory}")
    return paths


class Canvas:
    """A Pillow image at SCALE times the card's size, drawn in the card's own units; `drawn` lists each text drawn,
    so the tests can read what a card says."""

    def __init__(self, fonts: dict[str, Path]):
        from PIL import Image, ImageDraw, ImageFont

        self._font_type = ImageFont
        self.image = Image.new("RGB", (WIDTH * SCALE, HEIGHT * SCALE), COLOURS["bg"])
        self.draw = ImageDraw.Draw(self.image)
        self.fonts = fonts
        self._cache: dict[tuple[str, int], object] = {}
        self.drawn: list[str] = []
        self.boxes: list[tuple[float, float, float, float]] = []  # each text's (left, top, right, bottom), for the tests

    def font(self, kind: str, size: int):
        if (kind, size) not in self._cache:
            self._cache[kind, size] = self._font_type.truetype(str(self.fonts[kind]), size * SCALE)
        return self._cache[kind, size]

    def width(self, text: str, kind: str, size: int) -> float:
        return self.draw.textlength(text, font=self.font(kind, size)) / SCALE

    def text(self, x: float, y: float, text: str, kind: str, size: int, colour: str, anchor: str = "la") -> None:
        self.draw.text((x * SCALE, y * SCALE), text, font=self.font(kind, size), fill=colour, anchor=anchor)
        self.drawn.append(text)
        box = self.draw.textbbox((x * SCALE, y * SCALE), text, font=self.font(kind, size), anchor=anchor)
        self.boxes.append(tuple(v / SCALE for v in box))

    def rect(self, box: tuple[float, float, float, float], colour: str) -> None:
        self.draw.rectangle([v * SCALE for v in box], fill=colour)

    def line(self, points: list[tuple[float, float]], colour: str, width: float) -> None:
        scaled = [(x * SCALE, y * SCALE) for x, y in points]
        self.draw.line(scaled, fill=colour, width=round(width * SCALE), joint="curve")
        r = width * SCALE / 2  # round caps
        for x, y in (scaled[0], scaled[-1]):
            self.draw.ellipse([x - r, y - r, x + r, y + r], fill=colour)

    def dot(self, x: float, y: float, r: float, colour: str, ring: str | None = None, ring_width: float = 0) -> None:
        if ring:
            outer = r + ring_width
            self.draw.ellipse([(x - outer) * SCALE, (y - outer) * SCALE, (x + outer) * SCALE, (y + outer) * SCALE], fill=ring)
        self.draw.ellipse([(x - r) * SCALE, (y - r) * SCALE, (x + r) * SCALE, (y + r) * SCALE], fill=colour)

    def logo(self, x: float, y: float, size: float) -> None:
        """site/favicon.svg's wheel (a 64-unit box): a navy ring with a gap, the amber piece and the hub."""
        from PIL import Image, ImageDraw

        unit = size * SCALE / 64
        for colour, start, end in ((NAVY, -28.0, 298.0), (AMBER, -53.0, -33.5)):
            mask = Image.new("L", self.image.size, 0)
            pen = ImageDraw.Draw(mask)
            cx, cy = x * SCALE + 32 * unit, y * SCALE + 32 * unit
            pen.pieslice([cx - 28 * unit, cy - 28 * unit, cx + 28 * unit, cy + 28 * unit], start, end, fill=255)
            pen.ellipse([cx - 17 * unit, cy - 17 * unit, cx + 17 * unit, cy + 17 * unit], fill=0)
            self.image.paste(colour, mask=mask)
        cx, cy = x * SCALE + 32 * unit, y * SCALE + 32 * unit
        self.draw.ellipse([cx - 6 * unit, cy - 6 * unit, cx + 6 * unit, cy + 6 * unit], fill=NAVY)

    def finish(self):
        from PIL import Image

        return self.image.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)


def clip(canvas: Canvas, text: str, kind: str, size: int, width: float) -> str:
    """text, or as much of it as fits in width followed by an ellipsis."""
    if canvas.width(text, kind, size) <= width:
        return text
    while text and canvas.width(f"{text}…", kind, size) > width:
        text = text[:-1]
    return f"{text}…"


def wrap(canvas: Canvas, text: str, kind: str, size: int, width: float) -> list[str]:
    """text in lines no wider than width (a word wider than that gets a line of its own, cut short with an ellipsis)."""
    lines: list[str] = []
    for word in text.split():
        word = clip(canvas, word, kind, size, width)
        if lines and canvas.width(f"{lines[-1]} {word}", kind, size) <= width:
            lines[-1] += f" {word}"
        else:
            lines.append(word)
    return lines


def fit(canvas: Canvas, text: str, kind: str, sizes: tuple[int, ...], width: float, most: int) -> tuple[int, list[str]]:
    """The largest of sizes at which text wraps into at most `most` lines (or the smallest size)."""
    for size in sizes:
        lines = wrap(canvas, text, kind, size, width)
        if len(lines) <= most:
            return size, lines
    return sizes[-1], wrap(canvas, text, kind, sizes[-1], width)


MARGIN = 80
BAR = 10  # the navy band along the bottom, as on site/og.png


def _frame(canvas: Canvas, card: dict) -> None:
    """What every card has: the wordmark small in the top left, the page's address at the bottom, the navy band."""
    canvas.logo(MARGIN, 34, 44)
    canvas.text(MARGIN + 56, 56, "wheel", "mono-bold", 30, NAVY, anchor="lm")
    canvas.text(MARGIN + 56 + canvas.width("wheel", "mono-bold", 30), 56, "gap", "mono-bold", 30, AMBER, anchor="lm")
    # A long project page's address (no spaces to wrap at) is drawn smaller to stay inside the margins.
    size = next((s for s in (24, 22, 20) if canvas.width(card["address"], "mono", s) <= WIDTH - 2 * MARGIN), 18)
    address = clip(canvas, card["address"], "mono", size, WIDTH - 2 * MARGIN)
    canvas.text(MARGIN, HEIGHT - BAR - 34, address, "mono", size, COLOURS["muted"], anchor="ls")
    canvas.rect((0, HEIGHT - BAR, WIDTH, HEIGHT), NAVY)


HEADLINE_SIZES = (68, 64, 60, 56, 52, 48)
LINE_SIZES = (32, 30, 28, 26, 24)
ROOM = HEIGHT - BAR - 96 - 118  # between the wordmark and the address


def _text_layout(canvas: Canvas, card: dict) -> tuple[int, list[str], int, list[str], int]:
    """The headline's size and lines, the lines' size and wrapped lines, and the height of it all: the largest headline
    in at most 3 lines, with the lines at 32, or the first smaller pair that fits between the wordmark and the address
    (the lines shrink first; a project's long name or blocker list needs it)."""
    width = WIDTH - 2 * MARGIN
    fallback = None
    for size in HEADLINE_SIZES:
        heads = wrap(canvas, card["headline"], "bold", size, width)
        if len(heads) > 3 and size != HEADLINE_SIZES[-1]:
            continue
        for sub in LINE_SIZES:
            subs = [line for text in card["lines"] for line in wrap(canvas, text, "regular", sub, width)]
            total = 30 + 26 + round(size * 1.16) * len(heads) + (28 + round(sub * 1.44) * len(subs) if subs else 0)
            fallback = (size, heads, sub, subs, total)
            if total <= ROOM:
                return fallback
    return fallback


def _text_card(canvas: Canvas, card: dict) -> None:
    colour = COLOURS[card["colour"]]
    size, lines, sub_size, sub_lines, total = _text_layout(canvas, card)
    subs = [(sub_size, line) for line in sub_lines]
    eyebrow_h, head_lh, sub_lh = 30 + 26, round(size * 1.16), round(sub_size * 1.44)
    y = 118 + max(0, (ROOM - total) // 2)
    canvas.text(MARGIN, y, card["eyebrow"].upper(), "mono-bold", 30, colour)
    y += eyebrow_h
    emphasis = len(card["emphasis"].split()) if card["headline"].startswith(card["emphasis"]) else 0
    word = 0
    for line in lines:
        x = MARGIN
        for i, part in enumerate(line.split()):
            text = part if i == len(line.split()) - 1 else f"{part} "
            canvas.text(x, y, text, "bold", size, colour if word < emphasis else COLOURS["text"])
            x += canvas.width(text, "bold", size)
            word += 1
        y += head_lh
    y += 28
    for sub_size, line in subs:
        canvas.text(MARGIN, y, line, "regular", sub_size, COLOURS["muted"])
        y += sub_lh


def _label_ys(ends: list[tuple[str, float]], gap: float, low: float, high: float) -> dict[str, float]:
    """End-label y for each (key, y of the line's end): at least gap apart, inside [low, high]."""
    order = sorted(ends, key=lambda item: item[1])
    ys: list[float] = []
    for _, y in order:
        ys.append(max(y, low, ys[-1] + gap) if ys else max(y, low))
    if ys and ys[-1] > high:
        ys[-1] = high
        for i in range(len(ys) - 2, -1, -1):
            ys[i] = min(ys[i], ys[i + 1] - gap)
    return {key: y for (key, _), y in zip(order, ys)}


def _chart_card(canvas: Canvas, card: dict) -> None:
    chart = card["chart"]
    size, lines = fit(canvas, card["headline"], "bold", (54, 50, 46, 42), WIDTH - 2 * MARGIN, 1)
    canvas.text(MARGIN, 96, lines[0] if len(lines) == 1 else card["headline"], "bold", size, COLOURS["text"])
    note_size, _ = fit(canvas, chart["note"], "regular", (24, 22, 20), WIDTH - 2 * MARGIN, 1)
    canvas.text(MARGIN, 96 + size + 14, chart["note"], "regular", note_size, COLOURS["muted"])
    left, right, top, bottom = MARGIN + 62, 900, 222, 508

    def x(at: float) -> float:
        return left + (right - left) * at

    def y(value: float) -> float:
        return bottom - (bottom - top) * value / 100

    for tick in (0, 50, 100):
        canvas.line([(left, y(tick)), (right, y(tick))], COLOURS["line"], 2)
        canvas.text(left - 12, y(tick), f"{tick}%", "mono", 22, COLOURS["muted"], anchor="rm")
    years = chart["years"]
    for at, year in years:
        canvas.line([(x(at), top), (x(at), bottom)], COLOURS["line"], 2)
    for at, year in (years[0], years[-1]):
        canvas.text(x(at) + 6, bottom + 30, year, "mono", 22, COLOURS["muted"], anchor="ls")
    ends = []
    for line in chart["lines"]:
        canvas.line([(x(at), y(value)) for at, value in line["points"]], COLOURS[line["key"]], 6)
        ends.append((line["key"], y(line["points"][-1][1])))
    labels = _label_ys(ends, 38, top + 10, bottom)
    for line in chart["lines"]:
        colour = COLOURS[line["key"]]
        end_x, end_y = x(line["points"][-1][0]), y(line["points"][-1][1])
        canvas.dot(end_x, end_y, 7, colour, ring=COLOURS["bg"], ring_width=2)
        label_y = labels[line["key"]]
        canvas.line([(end_x + 14, end_y), (end_x + 30, label_y)], COLOURS["muted"], 2)
        name = f"{line['name']} "
        canvas.text(end_x + 38, label_y, name, "bold", 26, COLOURS["text"], anchor="lm")
        canvas.text(end_x + 38 + canvas.width(name, "bold", 26), label_y, line["end"], "bold", 26, colour, anchor="lm")


def draw(card: dict, fonts: dict[str, Path]):
    """The card as a 1280x640 Pillow image, and the texts drawn on it."""
    canvas = Canvas(fonts)
    _frame(canvas, card)
    (_chart_card if card["chart"] else _text_card)(canvas, card)
    return canvas.finish(), canvas.drawn


def write(out: Path, card: dict, fonts: dict[str, Path]) -> Path:
    """Draw the card to <out>/<page>/og.png and save the card it was drawn from next to it (card.json)."""
    image, _ = draw(card, fonts)
    folder = out / card["page"]
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / "og.png.part"
    image.save(temp, "PNG", optimize=True)
    os.replace(temp, folder / "og.png")
    (folder / "card.json").write_text(json.dumps(card, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return folder / "og.png"


def main(argv: list[str]) -> int:
    args = list(argv)
    fonts_dir = FONT_DIR
    if "--fonts" in args:
        at = args.index("--fonts")
        if at + 1 >= len(args):
            sys.exit("share_cards: --fonts needs a directory")
        fonts_dir = Path(args[at + 1])
        del args[at : at + 2]
    if len(args) in (7, 8, 9) and args[0] == "draw":
        out, data = Path(args[1]), [Path(a) for a in args[2:]]
        found = cards(*data)
        try:
            fonts = font_paths(fonts_dir)
        except FileNotFoundError as error:
            print(f"::warning::share_cards: can't draw the link preview cards: {error}")
            return 1
        failed = 0
        for page, card in found.items():
            if isinstance(card, str):
                print(f"::warning::share_cards: no link preview card for {page}: {card}")
                failed += 1
                continue
            try:
                print(f"share cards: wrote {write(out, card, fonts)}")
            except Exception as error:  # one card that can't be drawn mustn't stop the others
                print(f"::warning::share_cards: couldn't draw the {page} card: {error}")
                failed += 1
        return 1 if failed else 0
    if len(args) in (8, 9, 10) and args[0] == "install":
        drawn, site, data = Path(args[1]), Path(args[2]), [Path(a) for a in args[3:]]
        for page in install(drawn, site, cards(*data)):
            print(f"share cards: installed {site / page / 'og.png'}")
        return 0
    sys.exit(
        "usage: share_cards.py draw OUT FIXES FT_FIXES BUILDS PROOFS TIMELINE [PYTHON315 [COVERAGE]] [--fonts DIR]\n"
        "       share_cards.py install OUT SITE FIXES FT_FIXES BUILDS PROOFS TIMELINE [PYTHON315 [COVERAGE]]"
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
