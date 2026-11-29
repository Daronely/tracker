"""Offline tests for the platform history: build_timeline.py's tag rules, monthly snapshots and lists, and the page
build_platform_history.py writes from them. No network: fetch() gets a fake opener."""

import contextlib
import datetime as dt
import html
import io
import json
import re
import tempfile
import unittest
import urllib.error
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from scripts import build_campaigns, build_platform_history, build_platform_pages, build_timeline
from table_checks import check_tables

ROOT = Path(__file__).resolve().parent.parent
UTC = dt.timezone.utc
NOW = dt.datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def flags(filename):
    return build_timeline.file_flags(filename)


def f(filename, when, yanked=False):
    """One file of a slim project: `when` is "YYYY-MM-DD" or "YYYY-MM-DDTHH:MM:SS"."""
    kind = "bdist_wheel" if filename.endswith(".whl") else "sdist"
    stamp = when if "T" in when else when + "T12:00:00"
    return {"filename": filename, "upload_time": stamp + ".000000Z", "yanked": yanked, "packagetype": kind}


def project(name, releases):
    return {"name": name, "releases": releases}


class TagTests(unittest.TestCase):
    def test_universal2_counts_for_both_macs(self):
        self.assertEqual(
            flags("a-1.0-cp312-cp312-macosx_10_9_universal2.whl"),
            {"compiled", "extension", "intel_mac", "apple_silicon"},
        )
        self.assertEqual(flags("a-1.0-cp312-cp312-macosx_10_9_x86_64.whl"), {"compiled", "extension", "intel_mac"})
        self.assertEqual(flags("a-1.0-cp312-cp312-macosx_11_0_arm64.whl"), {"compiled", "extension", "apple_silicon"})

    def test_free_threaded_abis(self):
        self.assertEqual(
            flags("a-1.0-cp313-cp313t-manylinux_2_17_x86_64.whl"),
            {"compiled", "extension", "linux_x86_64", "freethreaded"},
        )
        self.assertIn("freethreaded", flags("a-1.0-cp315-abi3t-win_amd64.whl"))
        self.assertNotIn("freethreaded", flags("a-1.0-cp313-cp313-win_amd64.whl"))
        self.assertNotIn("freethreaded", flags("a-1.0-cp39-abi3-win_amd64.whl"))
        self.assertNotIn("freethreaded", flags("a-1.0-py3-none-any.whl"))  # pure: no platform, no ABI

    def test_abi_none_platform_wheels_are_compiled_but_not_extensions(self):
        # ruff, ninja, CUDA libraries: an executable or a shared library, which free-threaded Python installs as is.
        self.assertEqual(flags("ruff-0.14.0-py3-none-manylinux_2_17_x86_64.whl"), {"compiled", "linux_x86_64"})
        self.assertEqual(flags("ninja-1.13.0-py3-none-win_arm64.whl"), {"compiled", "win_arm64"})
        for name in ("a-1.0-cp38-cp38-win_amd64.whl", "a-1.0-cp37-cp37m-win_amd64.whl", "a-1.0-cp39-abi3-win_amd64.whl",
                     "a-1.0-cp315-abi3t-win_amd64.whl", "a-1.0-cp314-cp314t-win_amd64.whl"):  # fmt: skip
            self.assertIn("extension", flags(name), name)

    def test_abi3_and_its_pythons(self):
        self.assertEqual(flags("a-1.0-cp39-abi3-win_arm64.whl"), {"compiled", "extension", "win_arm64"})
        self.assertEqual(build_timeline.python_label("cp39", "abi3"), "3.9+")
        self.assertEqual(build_timeline.python_label("cp315", "abi3t"), "3.15t+")
        self.assertEqual(build_timeline.python_label("cp313", "cp313t"), "3.13t")
        self.assertEqual(build_timeline.python_label("cp27", "cp27mu"), "2.7")
        self.assertEqual(build_timeline.python_label("py3", "none"), "py3")
        self.assertIsNone(build_timeline.python_label("pp310", "pypy310_pp73"))

    def test_musllinux_is_not_manylinux(self):
        self.assertEqual(flags("a-1.0-cp312-cp312-musllinux_1_2_aarch64.whl"), {"compiled", "extension"})
        self.assertEqual(flags("a-1.0-cp312-cp312-musllinux_1_2_x86_64.whl"), {"compiled", "extension", "musl_x86_64"})
        both = "a-1.0-cp312-cp312-manylinux2014_aarch64.manylinux_2_17_aarch64.whl"
        self.assertEqual(flags(both), {"compiled", "extension", "linux_aarch64"})
        self.assertEqual(flags("a-1.0-cp312-cp312-manylinux1_x86_64.whl"), {"compiled", "extension", "linux_x86_64"})

    def test_windows(self):
        self.assertEqual(flags("a-1.0-cp312-cp312-win_arm64.whl"), {"compiled", "extension", "win_arm64"})
        self.assertEqual(flags("a-1.0-cp312-cp312-win_amd64.whl"), {"compiled", "extension", "win_amd64"})
        self.assertEqual(flags("a-1.0-cp312-cp312-win32.whl"), {"compiled", "extension"})

    def test_pure_sdist_and_invalid_names(self):
        self.assertEqual(flags("a-1.0-py3-none-any.whl"), {"any"})
        self.assertEqual(flags("a-1.0.tar.gz"), set())
        self.assertEqual(flags("not a wheel.whl"), set())


class SnapshotTests(unittest.TestCase):
    def snapshot(self, releases, when):
        found = build_timeline.at(build_timeline.releases(project("a", releases)), when)
        return (found[0]["version"], found[1]) if found else None

    def test_a_wheel_uploaded_after_the_boundary_does_not_count(self):
        releases = {"1.0": [f("a-1.0.tar.gz", "2024-01-20"), f("a-1.0-cp312-cp312-win_arm64.whl", "2024-02-01T00:00:00"),
                            f("a-1.0-cp312-cp312-win_amd64.whl", "2024-01-31T23:59:59")]}  # fmt: skip
        version, january = self.snapshot(releases, dt.datetime(2024, 2, 1, tzinfo=UTC))
        self.assertEqual(version, "1.0")
        self.assertEqual(january, {"compiled", "extension", "win_amd64"})
        self.assertIn("win_arm64", self.snapshot(releases, dt.datetime(2024, 3, 1, tzinfo=UTC))[1])

    def test_a_release_counts_only_once_its_first_file_is_up(self):
        releases = {"1.0": [f("a-1.0-cp312-cp312-win_amd64.whl", "2023-05-01")],
                    "2.0": [f("a-2.0-cp312-cp312-win_arm64.whl", "2024-01-15")]}  # fmt: skip
        self.assertEqual(self.snapshot(releases, dt.datetime(2024, 1, 1, tzinfo=UTC))[0], "1.0")
        self.assertEqual(self.snapshot(releases, dt.datetime(2024, 2, 1, tzinfo=UTC))[0], "2.0")
        self.assertIsNone(self.snapshot(releases, dt.datetime(2023, 5, 1, tzinfo=UTC)))

    def test_yanked_files_are_excluded(self):
        releases = {"1.0": [f("a-1.0-cp312-cp312-win_amd64.whl", "2023-05-01")],
                    "2.0": [f("a-2.0-cp312-cp312-win_arm64.whl", "2024-01-15", yanked=True)],
                    "1.1": [f("a-1.1.tar.gz", "2024-01-10"),
                            f("a-1.1-cp312-cp312-win_arm64.whl", "2024-01-10", yanked=True)]}  # fmt: skip
        version, found = self.snapshot(releases, NOW)
        self.assertEqual(version, "1.1")  # 2.0 has nothing left, so it isn't a release
        self.assertEqual(found, set())  # 1.1's only wheel is yanked: an sdist alone isn't compiled

    def test_pre_and_dev_releases_are_ignored(self):
        releases = {"1.0": [f("a-1.0-cp312-cp312-win_amd64.whl", "2023-05-01")],
                    "2.0rc1": [f("a-2.0rc1-cp312-cp312-win_arm64.whl", "2024-01-15")],
                    "2.0.dev3": [f("a-2.0.dev3-cp312-cp312-win_arm64.whl", "2024-01-16")],
                    "1.0.post1": [f("a-1.0.post1-cp312-cp312-win_amd64.whl", "2024-01-17")],
                    "garbage!": [f("a-x-cp312-cp312-win_arm64.whl", "2024-01-18")]}  # fmt: skip
        version, found = self.snapshot(releases, NOW)
        self.assertEqual(version, "1.0.post1")  # a post release is final
        self.assertNotIn("win_arm64", found)

    def test_months_run_to_now_and_end_each_month(self):
        months = build_timeline.months(NOW)
        self.assertEqual(months[0], ("2019-01", dt.datetime(2019, 2, 1, tzinfo=UTC)))
        self.assertEqual(months[11], ("2019-12", dt.datetime(2020, 1, 1, tzinfo=UTC)))
        self.assertEqual(months[-1], ("2026-11", NOW))  # the current month: as of now
        self.assertEqual(len(months), 95)
        self.assertEqual(build_timeline.months_back(NOW, 3), dt.datetime(2026, 8, 1, tzinfo=UTC))
        self.assertEqual(build_timeline.months_back(dt.datetime(2026, 2, 3, tzinfo=UTC), 3),
                         dt.datetime(2025, 11, 1, tzinfo=UTC))  # fmt: skip


def fixture_projects():
    """Eight packages: one that dropped Intel Mac (with an sdist), one that dropped it with no sdist, one that gained
    win_arm64 in October, one that has had it since 2023, one that never had it, a tool with ABI-none wheels only, one
    that dropped win_arm64, and one first released in October with a win_arm64 wheel."""
    return {
        "dropper": project("Dropper", {
            "1.0": [f("dropper-1.0.tar.gz", "2023-03-01"),
                    f("dropper-1.0-cp311-cp311-macosx_10_9_x86_64.whl", "2023-03-01"),
                    f("dropper-1.0-cp312-cp312-macosx_10_9_universal2.whl", "2023-03-01"),
                    f("dropper-1.0-cp39-abi3-win_amd64.whl", "2023-03-01")],
            "2.0": [f("dropper-2.0.tar.gz", "2026-06-01"), f("dropper-2.0-cp312-cp312-macosx_11_0_arm64.whl", "2026-06-01")],
        }),
        "wheels-only": project("wheels-only", {
            "1.0": [f("wheels_only-1.0-cp310-cp310-macosx_10_9_x86_64.whl", "2022-01-05"),
                    f("wheels_only-1.0-cp311-cp311-macosx_10_9_x86_64.whl", "2022-01-05")],
            "3.0": [f("wheels_only-3.0-cp312-cp312-manylinux_2_17_x86_64.whl", "2026-01-05")],
        }),
        "newcomer": project("newcomer", {
            "1.0": [f("newcomer-1.0-cp312-cp312-win_amd64.whl", "2025-01-01")],
            "1.1": [f("newcomer-1.1.tar.gz", "2026-10-02"), f("newcomer-1.1-cp312-cp312-win_arm64.whl", "2026-10-03"),
                    f("newcomer-1.1-cp313-cp313t-win_arm64.whl", "2026-10-03")],
        }),
        "veteran": project("veteran", {
            "1.0": [f("veteran-1.0-cp311-cp311-win_arm64.whl", "2023-06-01")],
        }),
        "never": project("never", {
            "1.0": [f("never-1.0.tar.gz", "2020-01-01"), f("never-1.0-cp38-cp38-manylinux1_x86_64.whl", "2020-01-01")],
        }),
        "tool": project("tool", {
            "1.0": [f("tool-1.0-py3-none-manylinux_2_17_x86_64.whl", "2024-03-01"),
                    f("tool-1.0-py3-none-win_arm64.whl", "2024-03-01")],
        }),
        "lostarm": project("lostarm", {
            "1.0": [f("lostarm-1.0-cp312-cp312-win_arm64.whl", "2025-02-01"),
                    f("lostarm-1.0-cp312-cp312-win_amd64.whl", "2025-02-01")],
            "2.0": [f("lostarm-2.0.tar.gz", "2026-09-01"), f("lostarm-2.0-cp312-cp312-win_amd64.whl", "2026-09-01")],
        }),
        "fresh": project("fresh", {
            "1.0": [f("fresh-1.0-cp312-cp312-win_arm64.whl", "2026-10-10")],
        }),
    }  # fmt: skip


PACKAGES = [{"rank": 3, "name": "dropper"}, {"rank": 7, "name": "wheels-only"}, {"rank": 1, "name": "newcomer"},
            {"rank": 9, "name": "veteran"}, {"rank": 4, "name": "never"}, {"rank": 5, "name": "tool"},
            {"rank": 6, "name": "lostarm"}, {"rank": 8, "name": "fresh"}]  # fmt: skip


class ComputeTests(unittest.TestCase):
    def setUp(self):
        self.result = build_timeline.compute(PACKAGES, fixture_projects(), NOW)

    def test_series_counts(self):
        series = {row["month"]: row for row in self.result["series"]}
        self.assertEqual(self.result["packages"], 8)
        self.assertEqual(series["2019-12"]["compiled"], 0)
        self.assertEqual(series["2020-01"]["compiled"], 1)  # never, uploaded 2020-01-01
        last = series["2026-11"]
        self.assertEqual(last["as_of"], "2026-11-28T12:00:00+00:00")
        self.assertEqual((last["compiled"], last["extensions"]), (8, 7))  # tool's wheels aren't extensions
        self.assertEqual(
            (last["intel_mac"], last["apple_silicon"], last["win_arm64"], last["freethreaded"]), (0, 1, 4, 1)
        )
        self.assertAlmostEqual(build_timeline.share(last, "freethreaded"), 100 / 7)  # of the extensions
        self.assertAlmostEqual(build_timeline.share(last, "win_arm64"), 50.0)  # of the compiled
        self.assertIsNone(build_timeline.share(series["2019-12"], "win_arm64"))
        self.assertEqual(series["2023-06"]["intel_mac"], 2)  # dropper 1.0 and wheels-only 1.0
        self.assertEqual(series["2023-06"]["apple_silicon"], 1)  # universal2
        self.assertEqual(series["2026-09"]["win_arm64"], 2)  # veteran and tool, before newcomer 1.1 and fresh
        self.assertEqual(series["2026-08"]["win_arm64"], 3)  # and lostarm 1.0, until 2.0 on 1 September

    def test_dropped_intel_mac(self):
        dropped = self.result["dropped"]["intel_mac"]
        self.assertEqual([row["name"] for row in dropped], ["dropper", "wheels-only"])  # by rank
        self.assertEqual(dropped[0], {
            "name": "dropper", "rank": 3, "last_version": "1.0", "last_pythons": ["3.11", "3.12"],
            "latest_version": "2.0", "latest_has_sdist": True, "latest_has_apple_silicon": True,
            "latest_has_any_wheel": False,
        })  # fmt: skip
        self.assertEqual(dropped[1]["last_pythons"], ["3.10", "3.11"])
        self.assertFalse(dropped[1]["latest_has_sdist"])
        self.assertFalse(dropped[1]["latest_has_apple_silicon"])

    def test_gained_and_missing_win_arm64(self):
        # fresh has a win_arm64 wheel but no release on 1 August: a new project isn't a gain.
        self.assertEqual(self.result["gained"], {
            "since": "2026-08-01",
            "win_arm64": [{"name": "newcomer", "rank": 1, "first_version": "1.1", "month": "2026-10"}],
        })  # fmt: skip
        missing = self.result["missing"]["win_arm64"]
        self.assertEqual([row["name"] for row in missing], ["dropper", "never", "lostarm", "wheels-only"])
        self.assertEqual(missing[0], {"name": "dropper", "rank": 3, "latest_version": "2.0", "has_sdist": True,
                                      "has_win_amd64": False, "last_win_arm64": None})  # fmt: skip
        self.assertEqual(missing[2]["last_win_arm64"], "1.0")

    def test_dropped_win_arm64(self):
        self.assertEqual(self.result["dropped"]["win_arm64"], [{
            "name": "lostarm", "rank": 6, "last_version": "1.0", "last_pythons": ["3.12"], "latest_version": "2.0",
            "latest_has_sdist": True, "latest_has_win_amd64": True, "latest_has_any_wheel": False,
        }])  # fmt: skip

    def test_missing_keeps_the_top_50(self):
        projects = {f"p{i}": project(f"p{i}", {"1.0": [f(f"p{i}-1.0-cp312-cp312-win_amd64.whl", "2024-01-01")]})
                    for i in range(60)}  # fmt: skip
        packages = [{"rank": i + 1, "name": f"p{i}"} for i in range(60)]
        missing = build_timeline.compute(packages, projects, NOW)["missing"]["win_arm64"]
        self.assertEqual(len(missing), build_timeline.MISSING_SHOWN)
        self.assertEqual(missing[-1]["rank"], 50)


class FreeThreadedCandidateTests(unittest.TestCase):
    def test_one_config_away_freethreaded(self):
        def wheels(*names):
            return {"1.0": [f(n, "2026-10-01") for n in names]}

        projects = {
            "plain": project("plain", wheels("plain-1.0-cp314-cp314-manylinux_2_28_x86_64.whl")),
            "both": project("both", wheels("both-1.0-cp314-cp314-win_amd64.whl", "both-1.0-cp314-cp314t-win_amd64.whl")),
            "stable": project("stable", wheels("stable-1.0-cp39-abi3-macosx_11_0_arm64.whl")),
            "stablet": project("stablet", wheels("stablet-1.0-cp39-abi3-win_amd64.whl",
                                                   "stablet-1.0-cp315-abi3t-win_amd64.whl")),
            "old": project("old", wheels("old-1.0-cp313-cp313-win_amd64.whl", "old-1.0-cp313-cp313t-win_amd64.whl")),
            "futureabi3": project("futureabi3", wheels("futureabi3-1.0-cp315-abi3-win_amd64.whl")),
            "only313t": project("only313t", wheels("only313t-1.0-cp314-cp314-win_amd64.whl",
                                                     "only313t-1.0-cp313-cp313t-win_amd64.whl")),
            "tool": project("tool", wheels("tool-1.0-py3-none-win_amd64.whl")),
        }  # fmt: skip
        packages = [{"rank": i + 1, "name": n} for i, n in enumerate(projects)]
        away = build_timeline.compute(packages, projects, NOW)["one_config_away"]["freethreaded"]
        # cp314 or an abi3 that 3.14 installs, and no cp314t or abi3t: cp313t doesn't count for 3.14.
        self.assertEqual([r["name"] for r in away], ["plain", "stable", "only313t"])
        self.assertEqual(away[0], {"name": "plain", "rank": 1, "latest_version": "1.0"})
        timeline = json.loads((ROOT / "data" / "timeline.json").read_text(encoding="utf-8"))
        timeline["one_config_away"]["freethreaded"] = [{"name": "x"}]
        self.assertEqual(build_timeline.check(timeline), ["one_config_away.freethreaded has another shape"])


def write_coverage(path: Path, names: list[tuple[int, str, bool]], dropped_names: int = 0) -> None:
    scan = {"schema": 1, "generated": "2026-11-28T03:00:00+00:00",
            "packages": [{"rank": r, "name": n, "pure": pure, "error": None} for r, n, pure in names]}  # fmt: skip
    if dropped_names:
        scan["dropped_names"] = {"count": dropped_names, "names": ["gone"]}
    path.write_text(json.dumps(scan), encoding="utf-8")


class BuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.coverage = self.root / "coverage.json"
        rows = [(row["rank"], row["name"], False) for row in PACKAGES] + [(2, "purelib", True)]
        write_coverage(self.coverage, rows, dropped_names=1)
        for name, data in fixture_projects().items():
            (self.cache / f"{name}.json").write_text(json.dumps({**data, "fetched": "2026-11-28T11:00:00+00:00"}))
        self.out = self.root / "timeline.json"

    def test_build_writes_a_valid_timeline(self):
        timeline = build_timeline.build(self.coverage, self.cache, self.out, NOW)
        written = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(written, timeline)
        self.assertEqual(build_timeline.check(written), [])
        self.assertEqual(written["schema"], 1)
        self.assertEqual(written["generated"], "2026-11-28T12:00:00+00:00")
        self.assertEqual(written["fetched"], "2026-11-28T11:00:00+00:00")
        self.assertEqual(written["source"], "https://pypi.org/pypi/<name>/json")
        self.assertIn("survivorship", written["method"])
        self.assertEqual(build_timeline.check_file(self.out), 0)

    def test_build_refuses_when_too_many_packages_have_no_data(self):
        (self.cache / "never.json").unlink()
        with self.assertRaises(SystemExit):
            build_timeline.build(self.coverage, self.cache, self.out, NOW)
        self.assertFalse(self.out.exists())

    def test_check_finds_wrong_shapes(self):
        timeline = build_timeline.build(self.coverage, self.cache, self.out, NOW)
        self.assertEqual(build_timeline.check([]), ["not a JSON object"])
        broken = json.loads(json.dumps(timeline))
        broken["series"][0]["win_arm64"] = 99
        broken["dropped"]["intel_mac"][0]["rank"] = "3"
        broken["schema"] = 2
        problems = build_timeline.check(broken)
        self.assertEqual(len(problems), 3, problems)
        broken = json.loads(json.dumps(timeline))
        broken["series"][-1]["freethreaded"] = broken["series"][-1]["extensions"] + 1
        self.assertEqual(build_timeline.check(broken), ["a series count is outside 0..its denominator"])
        broken = json.loads(json.dumps(timeline))
        del broken["series"][-1]["extensions"]
        del broken["dropped"]["win_arm64"]
        self.assertEqual(len(build_timeline.check(broken)), 2)
        broken = json.loads(json.dumps(timeline))
        broken["series"].reverse()
        self.assertIn("series months aren't unique YYYY-MM, oldest first", build_timeline.check(broken))
        self.out.write_text("{not json", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(build_timeline.check_file(self.out), 1)

    def test_check_against_the_committed_file(self):
        timeline = build_timeline.build(self.coverage, self.cache, self.out, NOW)
        self.assertEqual(build_timeline.check_against(timeline, timeline), [])
        fail_closed = ["the committed timeline can't be read to compare against"]
        self.assertEqual(build_timeline.check_against(timeline, None), fail_closed)
        self.assertEqual(build_timeline.check_against(timeline, {"schema": 1}), fail_closed)

        def changed(edit):
            copy = json.loads(json.dumps(timeline))
            edit(copy)
            self.assertEqual(build_timeline.check(copy), [])
            return copy

        # An all-zero file with two months passes the shape check, but not this one.
        zeros = changed(lambda t: t.update(series=[
            {**row, "compiled": 0, "extensions": 0, **dict.fromkeys(build_timeline.KEYS, 0)} for row in t["series"][-2:]
        ]))  # fmt: skip
        problems = build_timeline.check_against(zeros, timeline)
        self.assertIn(f"only 2 months, expected at least {build_timeline.MIN_MONTHS}", problems)
        self.assertTrue(any("compiled packages, under 90%" in p for p in problems), problems)

        more = changed(lambda t: t["series"][-1].update(compiled=100))
        self.assertTrue(any(p.startswith("the latest month has 8 compiled") for p in build_timeline.check_against(
            timeline, more)))  # fmt: skip
        self.assertEqual(build_timeline.check_against(timeline, changed(lambda t: t.update(packages=100))),
                         ["8 packages, under 95% of the committed 100"])  # fmt: skip
        # win_arm64 in 2026-10: 4 of 8 (50%) here, 2 of 8 (25%) in the "committed" file: 25 points.
        moved = changed(lambda t: next(r for r in t["series"] if r["month"] == "2026-10").update(win_arm64=2))
        self.assertEqual(build_timeline.check_against(timeline, moved),
                         ["win_arm64 in 2026-10 moved +25.0 points from the committed file"])  # fmt: skip
        one_package = changed(lambda t: next(r for r in t["series"] if r["month"] == "2026-10").update(win_arm64=3))
        self.assertEqual(build_timeline.check_against(timeline, one_package), [])  # 12.5 points is allowed

        committed = self.root / "committed.json"
        committed.write_text(json.dumps(timeline), encoding="utf-8")
        self.assertEqual(build_timeline.main(["check", str(self.out), "--against", str(committed)]), 0)
        self.out.write_text(json.dumps(zeros), encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(build_timeline.main(["check", str(self.out), "--against", str(committed)]), 1)
            self.assertEqual(build_timeline.main(["check", str(self.out), "--against", str(self.root / "none")]), 1)
        self.assertIn("only 2 months", err.getvalue())
        self.assertIn("can't be read to compare against", err.getvalue())

    def test_fetch_slims_and_skips_what_it_has(self):
        body = {"info": {"name": "Newcomer"}, "releases": {"1.1": [
            {"filename": "newcomer-1.1-cp312-cp312-win_arm64.whl", "upload_time_iso_8601": "2026-10-03T12:00:00.000000Z",
             "yanked": False, "packagetype": "bdist_wheel", "digests": {"sha256": "x"}, "size": 1}]}}  # fmt: skip
        calls = []

        def opener(request, timeout):
            calls.append(request.full_url)
            self.assertIn("wheelgap-tracker", request.get_header("User-agent"))
            if "missing" in request.full_url:
                raise urllib.error.HTTPError(request.full_url, 404, "Not Found", None, None)
            return contextlib.nullcontext(io.BytesIO(json.dumps(body).encode()))

        fresh = self.root / "fresh"
        fresh.mkdir()
        with mock.patch.object(build_timeline.time, "sleep"):
            self.assertEqual(build_timeline.fetch_one("newcomer", fresh, opener), ("newcomer", "ok"))
            self.assertEqual(build_timeline.fetch_one("newcomer", fresh, opener), ("newcomer", "cached"))
            self.assertEqual(build_timeline.fetch_one("missing", fresh, opener), ("missing", "failed: HTTP 404"))
        self.assertEqual(
            calls, ["https://pypi.org/pypi/newcomer/json", "https://pypi.org/pypi/missing/json"]
        )  # no retry
        slim = json.loads((fresh / "newcomer.json").read_text(encoding="utf-8"))
        self.assertEqual(slim["releases"], {"1.1": [{"filename": "newcomer-1.1-cp312-cp312-win_arm64.whl",
                                                     "upload_time": "2026-10-03T12:00:00.000000Z", "yanked": False,
                                                     "packagetype": "bdist_wheel"}]})  # fmt: skip
        self.assertEqual(slim["name"], "Newcomer")
        self.assertIn("fetched", slim)

    def test_wanted_packages_skip_pure_errors_and_unsafe_names(self):
        scan = {"packages": [{"rank": 1, "name": "ok", "pure": False, "error": None},
                             {"rank": 2, "name": "pure", "pure": True, "error": None},
                             {"rank": 3, "name": "broken", "pure": False, "error": "lookup failed"},
                             {"rank": 4, "name": "../evil", "pure": False, "error": None}]}  # fmt: skip
        self.assertEqual(build_timeline.wanted_packages(scan), [{"rank": 1, "name": "ok"}])

    def site(self):
        site = self.root / "_site"
        site.mkdir(exist_ok=True)
        (site / "sitemap.xml").write_text(
            '<?xml version="1.0"?><urlset><url><loc>https://wheelgap.github.io/tracker/</loc></url></urlset>',
            encoding="utf-8",
        )
        return site

    def test_page_renders_without_external_resources(self):
        build_timeline.build(self.coverage, self.cache, self.out, NOW)
        site = self.site()
        path = build_platform_history.build(self.out, self.coverage, site)
        page = path.read_text(encoding="utf-8")
        self.assertEqual(path, site / "platforms" / "history" / "index.html")
        self.assertIn("<title>Python&#x27;s platform shifts, 2019–2026</title>", page)
        self.assertIn(f'http-equiv="Content-Security-Policy" content="{html.escape(build_campaigns.CSP)}"', page)
        self.assertIn('<link rel="canonical" href="https://wheelgap.github.io/tracker/platforms/history/">', page)
        self.assertIn('<a href="/tracker/platforms/" aria-current="true">Platforms</a>', page)
        self.assertNotIn("<script", page)
        self.assertNotIn("<img", page)
        self.assertNotIn("<iframe", page)
        # Every stylesheet, icon or other loaded resource is on this site; only links and metadata name other hosts.
        for tag in re.findall(r"<(?:link|script|img|source|use|image)\b[^>]*>", page):
            if 'rel="canonical"' in tag:
                continue
            self.assertNotRegex(tag, r'(?:href|src)="(?:https?:)?//', tag)
        self.assertNotIn("url(", page)
        check_tables(page)
        sitemap = (site / "sitemap.xml").read_text(encoding="utf-8")
        self.assertEqual(sitemap.count("<loc>https://wheelgap.github.io/tracker/platforms/history/</loc>"), 1)
        build_platform_history.build(self.out, self.coverage, site)  # a second run doesn't list it twice
        self.assertEqual((site / "sitemap.xml").read_text(encoding="utf-8").count("platforms/history/<"), 1)

    def test_svg_is_well_formed_and_labelled(self):
        build_timeline.build(self.coverage, self.cache, self.out, NOW)
        page = build_platform_history.build(self.out, self.coverage, self.site()).read_text(encoding="utf-8")
        # The chart, not the logo or the menu button's icon.
        svg = re.search(r'<svg\b(?![^>]*class="wg-m(?:ark|enu-icon)").*?</svg>', page, re.S).group(0)
        root = ET.fromstring(svg)  # raises if it isn't well-formed XML
        ns = "{http://www.w3.org/2000/svg}"
        self.assertEqual(root.get("role"), "img")
        self.assertEqual(root.get("aria-labelledby"), "chart-title chart-desc")
        title = root.find(f"{ns}title").text
        self.assertTrue(title.startswith("Share of compiled packages with a wheel"))
        self.assertIn(build_platform_history.FREE_THREADED, title)
        self.assertIn(build_platform_history.FREE_THREADED, root.find(f"{ns}desc").text)
        lines = [p for p in root.iter(f"{ns}path") if "line" in p.get("class").split()]
        self.assertEqual(
            [p.get("class") for p in lines], [f"line h-{key}" for key, _, _ in build_platform_history.LINES]
        )
        ends = ["".join(t.itertext()) for t in root.iter(f"{ns}text") if t.get("class") == "end"]
        self.assertIn("Windows on ARM 50%", ends)  # 4 of the 8 compiled on 28 Nov 2026
        self.assertIn("Free-threaded builds 14%of Python extension packages", ends)  # 1 of the 7 extension packages
        # Year gridlines and points both sit at their dates: the 2021 line is at the point as of 1 January 2021.
        verticals = {}
        for line in root.iter(f"{ns}line"):
            if line.get("x1") == line.get("x2"):
                verticals[len(verticals) + 2019] = line.get("x1")
        self.assertEqual(sorted(verticals), list(range(2019, 2027)))
        self.assertEqual(verticals[2019], str(float(build_platform_history.LEFT)))
        xs = {point.split(",")[0].lstrip("ML") for point in lines[0].get("d").split()}
        self.assertIn(verticals[2021], xs)
        self.assertIn(verticals[2026], xs)
        years = [t.text for t in root.iter(f"{ns}text") if t.get("class") == "axis" and t.text.isdigit()]
        self.assertEqual(years[:2], ["2019", "2020"])
        self.assertIn("100%", [t.text for t in root.iter(f"{ns}text")])
        ys = sorted(float(t.get("y")) for t in root.iter(f"{ns}text") if t.get("class") == "end")
        self.assertTrue(all(b - a >= build_platform_history.LABEL_GAP - 0.01 for a, b in zip(ys, ys[1:])), ys)
        self.assertIn('<details class="history-table"><summary>The chart as a table</summary>', page)
        self.assertIn("<td>1 Feb 2019</td>", page)  # the first point
        self.assertIn("<td>1 Jan 2020</td>", page)
        self.assertIn("<td>28 Nov 2026</td>", page)  # the latest
        self.assertNotIn("<td>1 Feb 2020</td>", page)
        self.assertIn(f'<th scope="col">{build_platform_history.FREE_THREADED}</th>', page)

    def test_page_content_comes_from_the_data(self):
        build_timeline.build(self.coverage, self.cache, self.out, NOW)
        page = build_platform_history.build(self.out, self.coverage, self.site()).read_text(encoding="utf-8")
        self.assertIn("Intel Mac: packages that stopped shipping wheels", page)
        self.assertIn('<a href="../../p/dropper/">dropper</a>', page)
        self.assertIn("<td>3.11–3.12</td>", page)
        self.assertIn("Builds 2.0 from source", page)
        self.assertIn("Falls back to an older release, or fails", page)
        self.assertIn(
            "pip falls back to an older release with a wheel that fits your Python, or fails if none fits", page
        )
        self.assertIn("Windows on ARM: packages that added wheels since August</h2>", page)
        self.assertIn("<td>1.1</td><td>Oct 2026</td>", page)
        self.assertIn("<p>1 package that already had a release by 1 August 2026, with no Windows on ARM", page)
        self.assertIn("Projects first released since then aren't counted.", page)
        self.assertIn("1 of them still ships one for Apple Silicon", page)
        self.assertIn('<h2 id="missing">No Windows on ARM wheel in the latest release</h2>', page)
        self.assertIn("<td>dropped (last: 1.0)</td>", page)
        self.assertIn(
            "1 compiled package shipped a Windows on ARM wheel in an earlier release and has none in the latest: "
            '<a href="../../p/lostarm/">lostarm</a> (last 1.0, latest 2.0).',
            page,
        )
        self.assertIn("the 8 in today's top 10 on PyPI", page)  # 8 compiled + 1 pure + 1 name PyPI no longer has
        self.assertIn("Free-threaded builds are counted among <strong>Python extension packages</strong> only", page)
        self.assertIn(f'<span class="stat-label">{build_platform_history.FREE_THREADED}</span>', page)
        self.assertIn('<a href="../../data/timeline.json">data/timeline.json</a>', page)
        self.assertIn("survivors", page)
        self.assertIn("for any CPython version", page)

    def test_stats_are_computed(self):
        def row(month, as_of, compiled, extensions, **counts):
            return {"month": month, "as_of": as_of + "T00:00:00+00:00", "compiled": compiled, "extensions": extensions,
                    **dict.fromkeys(build_timeline.KEYS, 0), **counts}  # fmt: skip

        series = [
            row("2018-12", "2019-01-01", 0, 0),
            row("2019-12", "2020-01-01", 100, 80, intel_mac=80, linux_aarch64=1),
            row("2021-05", "2021-06-01", 100, 80, intel_mac=92, linux_aarch64=10),
            row("2022-12", "2023-01-01", 200, 150, intel_mac=170, win_arm64=4, linux_aarch64=100),
            row("2024-07", "2024-08-01", 200, 150, intel_mac=170, win_arm64=10, linux_aarch64=150),
            row("2026-11", "2026-11-28", 400, 300, intel_mac=310, win_arm64=196, linux_aarch64=364, freethreaded=153),
        ]
        stats = {s["key"]: s for s in build_platform_history.stats(series)}
        self.assertEqual(stats["win_arm64"]["value"], "2% → 49%")
        self.assertEqual(stats["win_arm64"]["sub"], "since the start of 2023")
        self.assertEqual(stats["intel_mac"]["value"], "92% → 78%")  # 77.5 rounds half up
        self.assertEqual(stats["intel_mac"]["sub"], "down from its peak on 1 Jun 2021")
        self.assertEqual(stats["linux_aarch64"]["value"], "1% → 91%")
        self.assertEqual(stats["linux_aarch64"]["sub"], "since the start of 2020")
        self.assertEqual(stats["freethreaded"]["value"], "0 → 51%")  # 153 of the 300 extension packages
        self.assertEqual(stats["freethreaded"]["label"], build_platform_history.FREE_THREADED)
        self.assertEqual(stats["freethreaded"]["sub"], "in just over two years: none had one on 1 Aug 2024")
        self.assertEqual(build_platform_history.span_words(24), "two years")
        self.assertEqual(build_platform_history.span_words(31), "under three years")
        self.assertEqual(build_platform_history.span_words(5), "5 months")

    def test_compact_pythons(self):
        compact = build_platform_history.compact_pythons
        self.assertEqual(compact(["3.8", "3.9", "3.10", "3.11", "3.12"]), "3.8–3.12")
        self.assertEqual(compact(["3.9+", "3.11+", "3.14t"]), "3.9+, 3.14t")
        self.assertEqual(compact(["3.7", "3.8+"]), "3.7, 3.8+")
        self.assertEqual(compact(["2.7", "3.4", "3.5"]), "2.7, 3.4–3.5")
        self.assertEqual(compact(["py2", "py3"]), "any Python 2, any Python 3")
        self.assertEqual(compact([]), "–")

    def test_malformed_timeline_stops_the_page(self):
        self.out.write_text(json.dumps({"schema": 1}), encoding="utf-8")
        site = self.site()
        with self.assertRaises(SystemExit):
            build_platform_history.build(self.out, self.coverage, site)
        self.assertFalse((site / "platforms" / "history").exists())


class CommittedDataTests(unittest.TestCase):
    def test_committed_timeline_passes_the_check(self):
        timeline = json.loads((ROOT / "data" / "timeline.json").read_text(encoding="utf-8"))
        self.assertEqual(build_timeline.check(timeline), [])
        self.assertEqual(timeline["series"][0]["month"], "2019-01")

    def test_committed_timeline_renders(self):
        with tempfile.TemporaryDirectory() as temp:
            site = Path(temp)
            page = build_platform_history.build(ROOT / "data" / "timeline.json", ROOT / "data" / "coverage.json", site)
            check_tables(page.read_text(encoding="utf-8"))

    def test_platforms_index_links_the_page_only_once_it_exists(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            self.assertEqual(build_platform_pages._history_link(out), "")
            (out / "history").mkdir()
            (out / "history" / "index.html").write_text("", encoding="utf-8")
            self.assertIn('<a href="history/">', build_platform_pages._history_link(out))

    def test_publish_builds_the_page_from_the_committed_file_before_the_platform_pages(self):
        for name in (".github/workflows/scan.yml", "README.md"):
            with self.subTest(name):
                text = (ROOT / name).read_text(encoding="utf-8")
                made = text.index(
                    "python3 scripts/build_platform_history.py data/timeline.json data/coverage.json _site"
                )
                self.assertLess(made, text.index("python3 scripts/build_platform_pages.py "))
        scan = (ROOT / ".github/workflows/scan.yml").read_text(encoding="utf-8")
        self.assertNotIn("build_timeline.py", scan)  # the nightly build never fetches
        self.assertIn("::warning::build_platform_history failed", scan)
        self.assertIn('<a href="platforms/history/">', (ROOT / "site/index.html").read_text(encoding="utf-8"))

    def test_weekly_workflow_is_pinned_and_minimal(self):
        workflow = (ROOT / ".github/workflows/timeline.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "41 5 * * 1"', workflow)
        self.assertIn("permissions:\n  contents: read\n", workflow)
        for uses in re.findall(r"uses: (\S+)", workflow):
            self.assertRegex(uses, r"@[0-9a-f]{40}$")
        build_job = workflow.split("\n  build:\n", 1)[1].split("\n  commit:\n", 1)[0]
        self.assertNotIn("contents: write", build_job)
        self.assertIn("persist-credentials: false", build_job)
        self.assertIn(
            "python3 scripts/build_timeline.py check timeline/timeline.json --against data/timeline.json", workflow
        )
        self.assertIn("git add data/timeline.json\n", workflow)


if __name__ == "__main__":
    unittest.main()
