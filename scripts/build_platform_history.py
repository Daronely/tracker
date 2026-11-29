"""Publish the Platform history page: how many top compiled packages shipped a wheel for each platform, month by
month since 2019, from data/timeline.json (scripts/build_timeline.py, refreshed weekly by timeline.yml).

    python3 scripts/build_platform_history.py data/timeline.json data/coverage.json _site

Writes <site>/platforms/history/index.html and adds it to <site>/sitemap.xml, so run it after build_pages.py, which
writes the sitemap, and before build_platform_pages.py, whose index links the page once it exists. Run after
build_windows_arm.py too: its Windows on ARM section links that page only once it exists. Every number on the
page comes from the timeline; the chart is an inline SVG drawn here. A package links to its page on this site while
it's in the current scan (coverage.json). Plain HTML, no JavaScript, under the site's usual CSP. The JSON is published
as data/timeline.json with the rest of data/. A timeline of another shape stops with an error, so the publish step
can warn and leave the page out.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import math
import sys
from pathlib import Path

if __package__:  # imported as scripts.build_platform_history (the tests)
    from . import build_campaigns, build_pages, build_platform_pages, build_timeline
else:
    import build_campaigns
    import build_pages
    import build_platform_pages
    import build_timeline

BASE = build_pages.BASE_URL
URL = f"{BASE}platforms/history/"
ROOT = "../../"
FREE_THREADED = "Python extension packages that ship a free-threaded build"
# The chart's lines, in the order the page talks about them: key in the timeline, the name at the line's end (and a
# second line under it, for the one whose share isn't of all compiled packages).
LINES = (
    ("intel_mac", "Intel Mac", ""),
    ("apple_silicon", "Apple Silicon", ""),
    ("win_arm64", "Windows on ARM", ""),
    ("linux_aarch64", "Linux ARM", ""),
    ("freethreaded", "Free-threaded builds", "of Python extension packages"),
)

NAME = "Platform history"  # the page's short name: its breadcrumb and its link preview card
NAMES = {key: name for key, name, _ in LINES}
# Where the headline's "since" stats start: the state on this day, the start of the year before each platform took
# off. If the timeline has no point on that day (a test fixture), its first point is used.
WIN_ARM_FROM = "2023-01-01"
LINUX_ARM_FROM = "2020-01-01"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
FULL_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December")  # fmt: skip
NUMBERS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")

# Chart geometry, in SVG user units (the viewBox); CSS scales it to the column's width.
WIDTH, HEIGHT = 662, 320
LEFT, RIGHT, TOP, BOTTOM = 40, 194, 12, 28
LABEL_GAP = 15  # the least vertical distance between two end-label lines

share = build_timeline.share


def month_name(label: str, full: bool = False) -> str:
    """ "2023-01" as "Jan 2023" (or "January 2023")."""
    year, month = label.split("-")[:2]
    return f"{(FULL_MONTHS if full else MONTHS)[int(month) - 1]} {year}"


def as_of(row: dict) -> dt.datetime:
    """The moment a series row describes (its `as_of`), in UTC."""
    return build_timeline.parse_time(row["as_of"])


def day(when: dt.datetime) -> str:
    """A moment's date as "1 Feb 2023"."""
    return f"{when.day} {MONTHS[when.month - 1]} {when.year}"


def since(row: dict) -> str:
    """ "since the start of 2023" for a row as of 1 January, otherwise "since 1 Feb 2023"."""
    when = as_of(row)
    return f"since the start of {when.year}" if (when.month, when.day) == (1, 1) else f"since {day(when)}"


def whole(value: float) -> str:
    """A share rounded half up to a whole percent, as the headline shows it."""
    return f"{math.floor(value + 0.5)}%"


def tenth(value: float | None) -> str:
    return "–" if value is None else f"{math.floor(value * 10 + 0.5) / 10:.1f}%"


def months_between(start: dt.datetime, end: dt.datetime) -> int:
    return (end.year - start.year) * 12 + end.month - start.month


def span_words(months: int) -> str:
    """Roughly how long `months` is, in words: "two years", "just over two years", "under three years", "8 months"."""
    years, rest = divmod(months, 12)
    if years == 0:
        return f"{months} month{'s' * (months != 1)}"
    word = NUMBERS[years] if years < len(NUMBERS) else str(years)
    plural = "s" * (years != 1)
    if rest == 0:
        return f"{word} year{plural}"
    if rest <= 6:
        return f"just over {word} year{plural}"
    nxt = NUMBERS[years + 1] if years + 1 < len(NUMBERS) else str(years + 1)
    return f"under {nxt} years"


def row_on(rows: list[dict], date: str) -> dict:
    """The row as of `date` ("YYYY-MM-DD"), or the first row when there's none."""
    return next((row for row in rows if row["as_of"][:10] == date), rows[0])


def valued(series: list[dict]) -> list[dict]:
    """The rows with at least one compiled package (a share needs a denominator)."""
    return [row for row in series if row["compiled"]]


def stats(series: list[dict]) -> list[dict]:
    """The headline's four callouts, each {key, value, label, sub}, all from the series."""
    rows = valued(series)
    now = rows[-1]
    out = []

    start = row_on(rows, WIN_ARM_FROM)
    out.append({
        "key": "win_arm64",
        "value": f"{whole(share(start, 'win_arm64'))} → {whole(share(now, 'win_arm64'))}",
        "label": "Windows on ARM",
        "sub": since(start),
    })  # fmt: skip

    ft_rows = [row for row in rows if row["extensions"]]
    zero = [row for row in ft_rows if row["freethreaded"] == 0]
    if zero:
        last_zero = zero[-1]
        value = f"0 → {whole(share(now, 'freethreaded'))}"
        sub = f"in {span_words(months_between(as_of(last_zero), as_of(now)))}: none had one on {day(as_of(last_zero))}"
    else:
        value = f"{whole(share(ft_rows[0], 'freethreaded'))} → {whole(share(now, 'freethreaded'))}"
        sub = since(ft_rows[0])
    out.append({"key": "freethreaded", "value": value, "label": FREE_THREADED, "sub": sub})

    peak = max(rows, key=lambda row: share(row, "intel_mac"))  # the first point at the highest share
    out.append({
        "key": "intel_mac",
        "value": f"{whole(share(peak, 'intel_mac'))} → {whole(share(now, 'intel_mac'))}",
        "label": "Intel Mac",
        "sub": f"down from its peak on {day(as_of(peak))}" if peak is not now else "at its peak",
    })  # fmt: skip

    start = row_on(rows, LINUX_ARM_FROM)
    out.append({
        "key": "linux_aarch64",
        "value": f"{whole(share(start, 'linux_aarch64'))} → {whole(share(now, 'linux_aarch64'))}",
        "label": "Linux ARM",
        "sub": since(start),
    })  # fmt: skip
    return out


def _stats_html(items: list[dict], now: dt.datetime) -> str:
    e = html.escape
    cards = "".join(
        f'<li class="h-{e(item["key"])}"><span class="stat-value">{e(item["value"])}</span>'
        f'<span class="stat-label">{e(item["label"])}</span><span class="stat-sub">{e(item["sub"])}</span></li>'
        for item in items
    )
    return (
        '<section aria-labelledby="headline"><h2 id="headline">The shifts</h2>'
        f'<ul class="stats">{cards}</ul>'
        '<p class="note">The share of compiled packages whose newest release shipped a wheel for the platform (for '
        f"free-threaded builds, the share of Python extension packages); the second number is as of {e(day(now))}."
        "</p></section>"
    )


def _label_positions(ends: list[tuple[str, float, int]], low: float, high: float) -> dict[str, float]:
    """End-label y for each (key, y of the line's end, lines of text), each line at least LABEL_GAP below the one
    above it and all inside [low, high]."""
    order = sorted(ends, key=lambda item: item[1])
    placed: list[float] = []
    for i, (_, y, _) in enumerate(order):
        placed.append(max(y, placed[-1] + LABEL_GAP * order[i - 1][2]) if placed else max(y, low))
    if placed:
        bottom = high - LABEL_GAP * (order[-1][2] - 1)
        if placed[-1] > bottom:  # pushed off the bottom: shift up from there
            placed[-1] = bottom
            for i in range(len(placed) - 2, -1, -1):
                placed[i] = min(placed[i], placed[i + 1] - LABEL_GAP * order[i][2])
    return {key: y for (key, _, _), y in zip(order, placed)}


def chart(series: list[dict]) -> str:
    """The inline SVG line chart: one line per LINES entry, each point at its `as_of` date, a 0–100% axis, a gridline
    on 1 January each year, and each line's name and latest share at its end."""
    e = html.escape
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
    first, final = as_of(series[0]), as_of(series[-1])
    origin = dt.datetime(first.year, 1, 1, tzinfo=dt.timezone.utc)  # the axis starts on 1 January of the first year
    span = (final - origin).total_seconds() or 1.0

    def x(when: dt.datetime) -> float:
        return LEFT + plot_w * (when - origin).total_seconds() / span

    def y(value: float) -> float:
        return TOP + plot_h * (1 - value / 100)

    parts = []
    for tick in (0, 25, 50, 75, 100):
        parts.append(f'<line class="grid" x1="{LEFT}" x2="{LEFT + plot_w}" y1="{y(tick):.1f}" y2="{y(tick):.1f}"/>')
        parts.append(f'<text class="axis" x="{LEFT - 6}" y="{y(tick) + 4:.1f}" text-anchor="end">{tick}%</text>')
    for year in range(origin.year, final.year + 1):
        at = x(dt.datetime(year, 1, 1, tzinfo=dt.timezone.utc))
        parts.append(f'<line class="grid" x1="{at:.1f}" x2="{at:.1f}" y1="{TOP}" y2="{TOP + plot_h}"/>')
        if at + 32 <= LEFT + plot_w:  # no year label squeezed against the plot's right edge
            parts.append(f'<text class="axis" x="{at + 3:.1f}" y="{HEIGHT - 8}">{year}</text>')

    rows = valued(series)
    last = rows[-1] if rows else None
    ends = []
    for key, _, sub in LINES:
        path, pen_down = [], False
        for row in series:
            value = share(row, key)
            if value is None:
                pen_down = False
                continue
            path.append(f"{'L' if pen_down else 'M'}{x(as_of(row)):.1f},{y(value):.1f}")
            pen_down = True
        if path and last is not None and share(last, key) is not None:
            parts.append(f'<path class="line h-{key}" d="{" ".join(path)}"/>')
            ends.append((key, y(share(last, key)), 2 if sub else 1))
    end_x = x(as_of(last)) if last else LEFT
    positions = _label_positions(ends, TOP + 4, TOP + plot_h)
    subs = {key: sub for key, _, sub in LINES}
    for key, end_y, _ in ends:
        label_y = positions[key]
        second = (
            f'<tspan class="end-sub" x="{end_x + 13:.1f}" dy="{LABEL_GAP}">{e(subs[key])}</tspan>' if subs[key] else ""
        )
        parts.append(f'<circle class="dot h-{key}" cx="{end_x:.1f}" cy="{end_y:.1f}" r="3"/>')
        parts.append(f'<path class="leader h-{key}" d="M{end_x + 4:.1f},{end_y:.1f} L{end_x + 10:.1f},{label_y:.1f}"/>')
        parts.append(
            f'<text class="end" x="{end_x + 13:.1f}" y="{label_y + 4:.1f}">{e(NAMES[key])} '
            f'<tspan class="end-value">{whole(share(last, key))}</tspan>{second}</text>'
        )

    title = (
        f"Share of compiled packages with a wheel for each platform, and of {FREE_THREADED}, "
        f"{day(first)} to {day(final)}"
    )
    described = []
    if last:
        for key, name, _ in LINES:
            values = [v for v in (share(row, key) for row in rows) if v is not None]
            name = FREE_THREADED if key == "freethreaded" else name
            described.append(f"{name}: {whole(values[0])} to {whole(values[-1])}, highest {whole(max(values))}")
    desc = (
        "Line chart, one line per platform, of the share of compiled packages whose newest release shipped a wheel "
        "for it, and of Python extension packages that ship a free-threaded build, at the start of each month. "
        f"{'; '.join(described)}. The table below has the values on 1 January each year."
    )
    return (
        f'<svg class="history-chart" viewBox="0 0 {WIDTH} {HEIGHT}" role="img" '
        'aria-labelledby="chart-title chart-desc" xmlns="http://www.w3.org/2000/svg">'
        f'<title id="chart-title">{e(title)}</title><desc id="chart-desc">{e(desc)}</desc>' + "".join(parts) + "</svg>"
    )


def yearly(series: list[dict]) -> list[dict]:
    """The first point, the one on 1 January each year, and the latest."""
    rows = [row for i, row in enumerate(series) if i == 0 or row["as_of"][5:10] == "01-01" or i == len(series) - 1]
    return rows


def _yearly_table(series: list[dict]) -> str:
    e = html.escape
    head = "".join(f'<th scope="col">{e(name)}</th>' for key, name, _ in LINES if key != "freethreaded")
    body = "".join(
        f"<tr><td>{e(day(as_of(row)))}</td><td>{row['compiled']:,}</td>"
        + "".join(f"<td>{tenth(share(row, key))}</td>" for key, _, _ in LINES if key != "freethreaded")
        + f"<td>{row['extensions']:,}</td><td>{tenth(share(row, 'freethreaded'))}</td></tr>"
        for row in yearly(series)
    )
    return (
        f"{build_campaigns.table_open('Shares with a wheel on 1 January each year', 'caption-yearly')}"
        f'<thead><tr><th scope="col">As of</th><th scope="col">Compiled packages</th>{head}'
        f'<th scope="col">Python extension packages</th><th scope="col">{e(FREE_THREADED)}</th></tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )


def compact_pythons(labels: list[str]) -> str:
    """["3.8", "3.9", "3.10", "3.11", "3.12"] as "3.8–3.12"; "3.9+" for abi3 (any later 3.x, including the 3.11+ a
    newer abi3 build adds), "3.14t" for free-threaded, "any Python 3" for py3."""
    if not labels:
        return "–"
    plain = [s for s in labels if s.replace(".", "").isdigit()]
    abi3 = [s for s in labels if s.endswith("+") and not s.endswith("t+")]
    other = [s for s in labels if s not in plain and s not in abi3]
    if abi3:  # the oldest abi3 build covers every later non-free-threaded Python
        lowest = min(abi3, key=build_timeline.python_sort_key)
        floor = build_timeline.python_sort_key(lowest)
        plain = [s for s in plain if build_timeline.python_sort_key(s) < floor]
        abi3 = [lowest]
    runs: list[list[str]] = []
    for label in sorted(plain, key=build_timeline.python_sort_key):
        major, minor = map(int, label.split("."))
        if runs and runs[-1][-1].split(".")[0] == str(major) and int(runs[-1][-1].split(".")[1]) == minor - 1:
            runs[-1].append(label)
        else:
            runs.append([label])
    parts = [run[0] if len(run) == 1 else f"{run[0]}–{run[-1]}" for run in runs]
    parts += abi3
    parts += [
        f"any Python {s[2:]}" if s.startswith("py") else s for s in sorted(other, key=build_timeline.python_sort_key)
    ]
    return ", ".join(parts)


def _name(name: str, page_names: set[str]) -> str:
    e = html.escape
    slug = build_pages.canonical(name)
    if build_pages.SAFE_NAME.fullmatch(slug) and slug in page_names:
        return f'<a href="{ROOT}p/{e(slug)}/">{e(name)}</a>'
    return e(name)


def pip_now(row: dict) -> str:
    """What pip on an Intel Mac does with the package today, in a few words (the section's note says it in full)."""
    if row.get("latest_has_any_wheel"):
        return f"Installs {row['latest_version']}'s pure-Python wheel"
    if row["latest_has_sdist"]:
        return f"Builds {row['latest_version']} from source"
    return "Falls back to an older release, or fails"


def _dropped_section(rows: list[dict], page_names: set[str]) -> str:
    e = html.escape
    yes_no = {True: "yes", False: "no"}
    heading = (
        '<section aria-labelledby="dropped"><h2 id="dropped">Intel Mac: packages that stopped shipping wheels</h2>'
    )
    if not rows:
        return f'{heading}<p class="note">No package in the list has stopped shipping Intel Mac wheels.</p></section>'
    sdist = sum(row["latest_has_sdist"] for row in rows)
    apple = sum(row["latest_has_apple_silicon"] for row in rows)
    body = "".join(
        f"<tr><td>{row['rank']:,}</td><td>{_name(row['name'], page_names)}</td>"
        f"<td>{e(row['last_version'])}</td><td>{e(compact_pythons(row['last_pythons']))}</td>"
        f"<td>{e(row['latest_version'])}</td><td>{yes_no[row['latest_has_apple_silicon']]}</td>"
        f"<td>{e(pip_now(row))}</td></tr>"
        for row in rows
    )
    return (
        f"{heading}<p>{len(rows):,} of the packages once shipped a wheel for Intel Macs (macOS on x86_64), and their "
        f"latest release has none. {apple:,} of them still {'ships' if apple == 1 else 'ship'} one for Apple Silicon.</p>"
        f'<p class="note">What pip does now on an Intel Mac: if the latest release has an sdist ({sdist:,} here), pip '
        "builds it from source, which needs a compiler and whatever the package needs to build. If it has no sdist "
        f"({len(rows) - sdist:,} here), pip falls back to an older release with a wheel that fits your Python, or "
        "fails if none fits. The Pythons column says which Pythons the last Intel Mac wheels were built for.</p>"
        f"{build_campaigns.table_open('Packages that stopped shipping Intel Mac wheels', 'caption-dropped')}"
        '<thead><tr><th scope="col">Rank</th><th scope="col">Package</th><th scope="col">Last release with an Intel '
        'Mac wheel</th><th scope="col">Pythons it covers</th><th scope="col">Latest release</th>'
        '<th scope="col">Apple Silicon wheel</th><th scope="col">pip on an Intel Mac now</th></tr></thead>'
        f"<tbody>{body}</tbody></table></div></section>"
    )


def _gained_section(gained: dict, page_names: set[str]) -> str:
    e = html.escape
    rows = gained["win_arm64"]
    since = gained["since"][:7]
    heading = (f'<section aria-labelledby="gained"><h2 id="gained">Windows on ARM: packages that added wheels since '
               f"{e(month_name(since, full=True).split()[0])}</h2>")  # fmt: skip
    one = len(rows) == 1
    intro = (f"<p>{len(rows):,} package{'' if one else 's'} that already had a release by 1 {e(month_name(since, full=True))}, "
             f"with no Windows on ARM (win_arm64) wheel in it, now {'has' if one else 'have'} one in "
             f"{'its' if one else 'their'} latest release. Projects first released since then aren't counted.</p>")  # fmt: skip
    if not rows:
        return f"{heading}{intro}</section>"
    body = "".join(
        f"<tr><td>{row['rank']:,}</td><td>{_name(row['name'], page_names)}</td>"
        f"<td>{e(row['first_version'])}</td><td>{e(month_name(row['month']))}</td></tr>"
        for row in rows
    )
    return (
        f"{heading}{intro}"
        f"{build_campaigns.table_open(f'Packages that added Windows on ARM wheels since {month_name(since)}', 'caption-gained')}"
        '<thead><tr><th scope="col">Rank</th><th scope="col">Package</th><th scope="col">First release with one</th>'
        '<th scope="col">Uploaded</th></tr></thead>'
        f"<tbody>{body}</tbody></table></div></section>"
    )


def _missing_section(rows: list[dict], dropped: list[dict], page_names: set[str], fixes: bool = False) -> str:
    """fixes: link the Windows on ARM fixes page (build_windows_arm.py), which the publish step builds first."""
    e = html.escape
    yes_no = {True: "yes", False: "no"}
    heading = '<section aria-labelledby="missing"><h2 id="missing">No Windows on ARM wheel in the latest release</h2>'
    lost = ""
    if dropped:
        listed = ", ".join(
            f"{_name(row['name'], page_names)} (last {e(row['last_version'])}, latest {e(row['latest_version'])})"
            for row in dropped
        )
        lost = (
            f"<p>{len(dropped):,} compiled package{'s' * (len(dropped) != 1)} shipped a Windows on ARM wheel in an "
            f"earlier release and {'have' if len(dropped) != 1 else 'has'} none in the latest: {listed}.</p>"
        )
    if not rows:
        return f'{heading}<p class="note">Every compiled package in the list ships a Windows on ARM wheel.</p>{lost}</section>'
    body = "".join(
        f"<tr><td>{row['rank']:,}</td><td>{_name(row['name'], page_names)}</td><td>{e(row['latest_version'])}</td>"
        f"<td>{yes_no[row['has_win_amd64']]}</td><td>{yes_no[row['has_sdist']]}</td>"
        f"<td>{'dropped (last: ' + e(row['last_win_arm64']) + ')' if row['last_win_arm64'] else '–'}</td></tr>"
        for row in rows
    )
    return (
        f"{heading}<p>The {len(rows):,} highest-ranked compiled packages whose latest release has no win_arm64 wheel; "
        "&ldquo;dropped&rdquo; marks those with one in an earlier release. With an sdist, pip on Windows on ARM tries "
        "to build it from source.</p>"
        f"{build_campaigns.table_open('Top compiled packages with no Windows on ARM wheel in the latest release', 'caption-missing')}"
        '<thead><tr><th scope="col">Rank</th><th scope="col">Package</th><th scope="col">Latest release</th>'
        '<th scope="col">Windows x64 wheel</th><th scope="col">sdist</th><th scope="col">Earlier Windows on ARM '
        "wheel</th></tr></thead>"
        f"<tbody>{body}</tbody></table></div>{lost}"
        + (
            f'<p><a href="{ROOT}platforms/windows-arm/">Windows on ARM: where the top Python packages stand</a>: for the top packages '
            "that already ship Windows x64 wheels, how each builds them and the change that adds win_arm64.</p>"
            if fixes
            else ""
        )
        + f'<p><a href="{ROOT}platforms/win-arm64/">Windows ARM64 today</a>, from the nightly scan.</p></section>'
    )


def _method_section(timeline: dict, top: int) -> str:
    e = html.escape
    fetched = str(timeline.get("fetched") or timeline["generated"])[:10]
    return (
        '<section aria-labelledby="method"><h2 id="method">How this is measured</h2><ul>'
        f"<li>The packages are the {timeline['packages']:,} in today's top {top:,} on PyPI that aren't pure Python, "
        "with each one's release history from PyPI's JSON API. Projects that fell out of the top list, or never "
        "made it, aren't counted, so the past is seen through today's survivors.</li>"
        "<li>Each point is the state at 00:00 UTC on the first day of a month (the last one, when the data was "
        f"fetched on {e(fetched)}), and the chart places it on that date. It takes each package's newest final "
        "release at that moment, with only the files uploaded by then: no pre- or dev releases, and no yanked "
        "files.</li>"
        "<li>A package counts only if that release has at least one wheel that isn't for every platform (it's "
        "compiled), so the number of packages counted grows over time.</li>"
        "<li>&ldquo;A wheel for the platform&rdquo; means a wheel for any CPython version. Intel Mac counts macOS "
        "x86_64 and universal2 wheels, Apple Silicon arm64 and universal2, Linux ARM manylinux aarch64 (not "
        "musllinux), and Windows on ARM win_arm64.</li>"
        f"<li>Free-threaded builds are counted among <strong>{e(FREE_THREADED.split(' that ')[0])}</strong> only: "
        "compiled packages with at least one wheel built for a CPython ABI (cp3XX, cp3XXt, abi3 or abi3t). A package "
        "counts as shipping a free-threaded build if one of its wheels is for a free-threaded ABI (cp313t, cp314t, "
        "abi3t and so on), on any platform. Wheels with ABI <code>none</code>, such as ruff's or ninja's, hold "
        "executables or shared libraries rather than extension modules, and install on free-threaded Python as they "
        "are, so they're left out of this share.</li>"
        f'<li>The data is <a href="{ROOT}data/timeline.json">data/timeline.json</a> (<code>"schema": 1</code>): '
        "<code>series</code> has, per <code>month</code> and <code>as_of</code>, the <code>compiled</code> and "
        "<code>extensions</code> counts and how many have a wheel for each of <code>"
        + "</code>, <code>".join(e(key) for key in build_timeline.KEYS)
        + "</code> (<code>freethreaded</code> out of <code>extensions</code>, the rest out of <code>compiled</code>); "
        "<code>dropped.intel_mac</code>, <code>dropped.win_arm64</code>, <code>gained.win_arm64</code> and "
        "<code>missing.win_arm64</code> are the lists above, and <code>method</code> repeats these rules. It is "
        'refreshed weekly by <a href="https://github.com/wheelgap/tracker/blob/main/scripts/build_timeline.py">'
        "scripts/build_timeline.py</a>, and it's CC0.</li>"
        "</ul></section>"
    )


def title(timeline: dict) -> str:
    series = timeline["series"]
    return f"Python's platform shifts, {series[0]['month'][:4]}–{as_of(series[-1]).year}"


# The link preview card's lines: the headline's four shifts (stats()), with the name each has at its end.
CARD_LINES = (
    ("linux_aarch64", "Linux ARM"),
    ("intel_mac", "Intel Mac"),
    ("freethreaded", "Free-threaded"),
    ("win_arm64", "Windows on ARM"),
)


def card(timeline: dict) -> dict:
    """The page's link preview card (build_platform_pages.share_card()): the chart's headline lines, simplified, each
    point as (fraction of the way along the time axis, share), and each line's latest share as the chart labels it."""
    series = timeline["series"]
    rows = valued(series)
    if not rows:
        raise ValueError("the timeline has no month with a compiled package")
    first, final, last = as_of(series[0]), as_of(series[-1]), rows[-1]
    origin = dt.datetime(first.year, 1, 1, tzinfo=dt.timezone.utc)  # as chart(): the axis starts on 1 January
    span = (final - origin).total_seconds() or 1.0

    def at(when: dt.datetime) -> float:
        return round((when - origin).total_seconds() / span, 4)

    lines = []
    for key, name in CARD_LINES:
        points = [[at(as_of(row)), round(value, 2)] for row in series if (value := share(row, key)) is not None]
        if points and share(last, key) is not None:
            lines.append({"key": key, "name": name, "end": whole(share(last, key)), "points": points})
    years = [[at(dt.datetime(year, 1, 1, tzinfo=dt.timezone.utc)), str(year)] for year in range(first.year, final.year + 1)]
    chart = {
        "lines": lines, "years": years, "from": day(first), "to": day(final),
        "note": "Share of top compiled Python packages with a wheel (free-threaded: of extension packages)",
    }  # fmt: skip
    return build_platform_pages.share_card(URL, NAME, title(timeline), [], "win_arm64", chart=chart)


CHECK = build_platform_pages.check_box(
    ROOT, "t=win-arm64&py=3.14t", "Windows on ARM or free-threaded Python",
    "uvx wheelgap requirements.txt -p 3.14,3.14t -t all",
)


def page(
    timeline: dict, page_names: set[str], top: int, fixes: bool = False, free_threaded: bool = False,
    preview: dict | None = None,
) -> str:
    """fixes, free_threaded: link the Windows on ARM and free-threaded pages, which the publish step builds first.
    preview: the page's link preview card (card()), when share_cards.py put its image in the site."""
    e = html.escape
    series = timeline["series"]
    rows = valued(series)
    if not rows:
        raise ValueError("the timeline has no month with a compiled package")
    now = as_of(rows[-1])
    lede = (
        f"Month by month since {month_name(series[0]['month'], full=True)}, how many of today's top compiled Python "
        "packages shipped a wheel for each platform, rebuilt from PyPI's own release data."
    )
    fetched = str(timeline.get("fetched") or timeline["generated"])[:10]
    meta = f'<p class="meta">From PyPI release data fetched {e(fetched)}, for {timeline["packages"]:,} packages.</p>'
    content = (
        CHECK
        + _stats_html(stats(series), now)
        + '<section aria-labelledby="chart"><h2 id="chart">Share with a wheel, by month</h2>'
        + '<div class="chart-scroll" tabindex="0" role="region" aria-label="Chart, scrolls sideways">'
        + chart(series)
        + "</div>"
        + '<p class="note">Each point is the state on the first day of a month, out of the compiled packages then '
        + f"({rows[0]['compiled']:,} on {e(day(as_of(rows[0])))}, {rows[-1]['compiled']:,} on {e(day(now))}). The "
        + f"free-threaded line is the share of {e(FREE_THREADED)}, out of the Python extension packages "
        + f"({rows[-1]['extensions']:,} on {e(day(now))}). Windows x64 and Linux x86_64, in the data file too, stay "
        + f"near the top: {tenth(share(rows[-1], 'win_amd64'))} and {tenth(share(rows[-1], 'linux_x86_64'))} on "
        + f"{e(day(now))}.</p>"
        + (
            f'<p><a href="{ROOT}platforms/free-threaded/">Free-threaded Python: where the top packages stand</a>: for '
            "the top packages that ship a CPython 3.14 wheel but no free-threaded 3.14t one, how each builds them, the "
            "change that adds cp314t, and whether importing it keeps the GIL off.</p>"
            if free_threaded
            else ""
        )
        + f'<details class="history-table"><summary>The chart as a table</summary>{_yearly_table(series)}</details></section>'
        + _dropped_section(timeline["dropped"]["intel_mac"], page_names)
        + _gained_section(timeline["gained"], page_names)
        + _missing_section(timeline["missing"]["win_arm64"], timeline["dropped"]["win_arm64"], page_names, fixes)
        + _method_section(timeline, top)
        + f'<p><a href="{ROOT}platforms/">Wheel coverage by platform today</a></p>'
    )
    return build_platform_pages._page(title(timeline), lede, meta, content, URL, ROOT, card=preview, crumb=NAME)


def load(timeline_path: Path) -> dict:
    """The timeline, as build(), build_free_threaded.py and share_cards.py read it; one of another shape stops with an
    error."""
    timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
    problems = build_timeline.check(timeline)
    if problems:
        sys.exit(f"build_platform_history: {timeline_path}: " + "; ".join(problems))
    return timeline


def build(timeline_path: Path, coverage_path: Path, site: Path) -> Path:
    timeline = load(timeline_path)
    scan = json.loads(coverage_path.read_text(encoding="utf-8"))
    packages = scan.get("packages", [])
    page_names = {build_pages.canonical(p["name"]) for p in packages if isinstance(p.get("name"), str)}
    out = site / "platforms" / "history"
    out.mkdir(parents=True, exist_ok=True)
    path = out / "index.html"
    # The size of the download ranking the scan took, counting names PyPI no longer has (drop_missing_names.py).
    dropped = scan.get("dropped_names") or {}
    top = len(packages) + (dropped.get("count", 0) if isinstance(dropped.get("count"), int) else 0)
    # The Windows on ARM fixes page is linked only if build_windows_arm.py, run before this, wrote it.
    fixes = (site / "platforms" / "windows-arm" / "index.html").is_file()
    # The same for the free-threaded page (build_free_threaded.py).
    free_threaded = (site / "platforms" / "free-threaded" / "index.html").is_file()
    # The page's own link preview, if share_cards.py put its image in the site (it checks the image was drawn from
    # this card); otherwise the site's og.png.
    preview = card(timeline) if (out / "og.png").is_file() else None
    path.write_text(page(timeline, page_names, top, fixes, free_threaded, preview), encoding="utf-8")
    build_campaigns.add_to_sitemap(site, [URL])
    return path


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit("usage: build_platform_history.py TIMELINE COVERAGE SITE")
    written = build(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
    print(f"platform history: wrote {written}")
