"""How wide a line of a link preview card is, without Pillow, so a page's card data can pick words that fit on one line
of the card: share_cards.py's install step has only the standard library and must work out the same card as its draw
step. The widths are DejaVu Sans's and DejaVu Sans Bold's (the fonts share_cards.py draws with) for printable ASCII,
per 1000 units of the font size; Pillow lays text out without kerning, so a line is the sum of its characters.
tests/test_share_cards.py checks them against the fonts."""

from __future__ import annotations

CHARS = "".join(chr(c) for c in range(32, 127))
_REGULAR = (
    318, 401, 460, 838, 636, 950, 780, 275, 390, 390, 500, 838, 318, 361, 318, 337, 636, 636, 636, 636, 636, 636, 636,
    636, 636, 636, 337, 337, 838, 838, 838, 531, 1000, 684, 686, 698, 770, 632, 575, 775, 752, 295, 295, 656, 557, 863,
    748, 787, 603, 787, 695, 635, 611, 732, 684, 989, 685, 611, 685, 390, 337, 390, 838, 500, 500, 613, 635, 550, 635,
    615, 352, 635, 634, 278, 278, 579, 278, 974, 634, 612, 635, 635, 411, 521, 392, 634, 592, 818, 592, 592, 525, 636,
    337, 636, 838,
)  # fmt: skip
_BOLD = (
    348, 456, 521, 838, 696, 1002, 872, 306, 457, 457, 523, 838, 380, 415, 380, 365, 696, 696, 696, 696, 696, 696, 696,
    696, 696, 696, 400, 400, 838, 838, 838, 580, 1000, 774, 762, 734, 830, 683, 683, 821, 837, 372, 372, 775, 637, 995,
    837, 850, 733, 850, 770, 720, 682, 812, 774, 1103, 771, 724, 725, 457, 365, 457, 838, 500, 500, 675, 716, 593, 716,
    678, 435, 716, 712, 343, 343, 665, 343, 1042, 712, 687, 716, 716, 493, 595, 478, 712, 652, 924, 645, 652, 582, 712,
    365, 712, 838,
)  # fmt: skip
ADVANCE = {"regular": dict(zip(CHARS, _REGULAR)), "bold": dict(zip(CHARS, _BOLD))}
OTHER = 1200  # any other character: wider than every one above, so a guess errs towards not fitting
SLACK = 0.98  # and a line counts as fitting only with 2% to spare


def width(text: str, kind: str, size: float) -> float:
    return sum(ADVANCE[kind].get(c, OTHER) for c in text) * size / 1000


def fits(text: str, kind: str, size: float, room: float) -> bool:
    return width(text, kind, size) <= room * SLACK


def wrap(text: str, kind: str, size: float, room: float) -> list[str]:
    """text in lines that fit in room, as share_cards.wrap() breaks them (a word too wide gets a line of its own)."""
    lines: list[str] = []
    for word in text.split():
        if lines and fits(f"{lines[-1]} {word}", kind, size, room):
            lines[-1] += f" {word}"
        else:
            lines.append(word)
    return lines
