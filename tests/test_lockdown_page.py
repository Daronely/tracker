"""The Lockdown page: scripts/lockdown_projects.py (wheelgap lockdown on well-known projects' uv.lock, faked here, so
no network), scripts/check_lockdown.py (the commit job's shape check) and scripts/build_lockdown_page.py (the page)."""

import json
import re
from pathlib import Path

import pytest

from scripts import build_campaigns, build_install_builds, build_lockdown_page, build_platform_pages
from scripts import check_lockdown, lockdown_projects
from table_checks import check_tables

ROOT = Path(__file__).resolve().parent.parent
TARGETS = ["linux-x86_64", "linux-aarch64", "macos-arm64", "win-amd64"]
CONFIG = {
    "python": "3.13",
    "targets": TARGETS,
    "projects": [
        {"repo": "owner/complete", "lockfile": "uv.lock"},
        {"repo": "owner/split", "lockfile": "uv.lock"},
        {"repo": "owner/broken", "lockfile": "uv.lock"},
    ],
}
SHA = "a" * 40


def report(allowed=(), split=(), unknown=(), packages=10):
    """A `wheelgap lockdown --json` report, cut down to what lockdown_projects.py reads."""
    names = sorted(a["name"] for a in allowed)
    settings = "no-build = true\n" + (
        f"no-binary-package = [{', '.join(json.dumps(n) for n in names)}]\n" if names else ""
    )
    return {
        "version": "0.17.0",
        "summary": {"packages": packages, "with_gaps": len(allowed) + len(split)},
        "lockdown": {
            "complete": not split and not unknown,
            "installer": "uv",
            "file": "pyproject.toml",
            "table": "[tool.uv]",
            "shared": False,
            "settings": settings,
            "targets": TARGETS,
            "allowed": list(allowed),
            "split": list(split),
            "unknown": list(unknown),
            "missing": [],
            "direct": [],
            "uncovered": None,
            "narrowed": False,
        },
    }


SPLIT = {
    "name": "snowflake-connector-python",
    "version": "4.8.0",
    "builds_on": ["macos-arm64"],
    "wheel_on": ["linux-x86_64", "linux-aarch64", "win-amd64"],
    "fix": {
        "macos-arm64": {
            "kind": "upgrade", "version": "4.8.1", "prerelease": False, "exclude_newer": None,
            "how": "In the project folder, run uv lock --upgrade-package snowflake-connector-python, then uv sync.",
            "how_parts": [], "constraint": None, "edits": [], "gap_wheel": None,
        }
    },
}  # fmt: skip
REPORTS = {
    "owner/complete": report(
        allowed=[
            {"name": "jieba", "version": "0.42.1", "builds_on": TARGETS},
            {"name": "evdev", "version": "1.9.2", "builds_on": ["linux-x86_64", "linux-aarch64"]},
            {"name": "pydantic-docs", "version": "2.0", "source": "git"},
        ],
        packages=166,
    ),
    "owner/split": report(allowed=[{"name": "pysher", "version": "1.0.8", "builds_on": TARGETS}], split=[SPLIT], packages=492),
}


class Fake:
    """GitHub and raw.githubusercontent.com answers, and a wheelgap run, for the repos in REPORTS. Any other repo's
    wheelgap run fails, as a broken lockfile would."""

    def __init__(self, reports=REPORTS):
        self.reports = reports
        self.urls = []
        self.runs = []

    def get(self, url, limit, headers):
        self.urls.append(url)
        if m := re.fullmatch(r"https://api\.github\.com/repos/([^/]+/[^/]+)", url):
            return json.dumps({"default_branch": "main", "full_name": m.group(1)}).encode()
        if re.fullmatch(r"https://api\.github\.com/repos/[^/]+/[^/]+/commits/main", url):
            return json.dumps({"sha": SHA}).encode()
        if url.startswith(f"https://raw.githubusercontent.com/") and f"/{SHA}/" in url:
            return url.encode()  # the file's contents: here, where it came from
        raise lockdown_projects.ProjectError(f"unexpected URL {url}")

    def run(self, folder, python, targets, timeout):
        lock = (folder / "uv.lock").read_text()
        repo = lock.split("raw.githubusercontent.com/", 1)[1].rsplit(f"/{SHA}/", 1)[0]
        self.runs.append((repo, python, targets, (folder / "pyproject.toml").is_file()))
        if repo not in self.reports:
            raise lockdown_projects.ProjectError("wheelgap exited 2: couldn't read uv.lock")
        return self.reports[repo]


def collect(previous=None, fake=None):
    fake = fake or Fake()
    return (*lockdown_projects.collect(CONFIG, previous, get=fake.get, run=fake.run), fake)


# The JSON writer


def test_the_file_has_the_shape_check_lockdown_expects():
    data, checked, fake = collect()
    assert checked == 2
    assert check_lockdown.problems(data) == []
    assert set(data) == check_lockdown.KEYS
    assert (data["schema"], data["wheelgap"], data["python"], data["targets"]) == (1, "0.17.0", "3.13", TARGETS)
    complete, split, broken = data["projects"]
    assert all(set(p) == check_lockdown.PROJECT_KEYS for p in data["projects"])
    assert complete["repo"] == "owner/complete" and complete["sha"] == SHA and complete["branch"] == "main"
    assert (complete["packages"], complete["complete"], complete["error"]) == (166, True, None)
    assert [a["name"] for a in complete["allowed"]] == ["jieba", "evdev", "pydantic-docs"]
    assert complete["allowed"][2] == {"name": "pydantic-docs", "version": "2.0", "builds_on": [], "source": "git"}
    assert complete["settings"].startswith("no-build = true\nno-binary-package = [")
    assert split["complete"] is False
    assert split["split"] == [{
        "name": "snowflake-connector-python", "version": "4.8.0", "builds_on": ["macos-arm64"],
        "wheel_on": ["linux-x86_64", "linux-aarch64", "win-amd64"], "source": None,
        "way_out": [{"target": "macos-arm64", "kind": "upgrade", "version": "4.8.1", "wheel": None, "reason": None,
                     "how": SPLIT["fix"]["macos-arm64"]["how"]}],
    }]  # fmt: skip
    # The files are read at the commit the API named, and the pyproject.toml beside the lockfile comes too.
    assert f"https://raw.githubusercontent.com/owner/complete/{SHA}/uv.lock" in fake.urls
    assert f"https://raw.githubusercontent.com/owner/complete/{SHA}/pyproject.toml" in fake.urls
    assert fake.runs[0] == ("owner/complete", "3.13", TARGETS, True)


def test_write_is_whole_json(tmp_path):
    data, _, _ = collect()
    out = tmp_path / "sub" / "lockdown.json"
    lockdown_projects.write(data, out)
    assert json.loads(out.read_text(encoding="utf-8")) == data
    assert check_lockdown.check_file(out) == []
    assert [p.name for p in out.parent.iterdir()] == ["lockdown.json"]  # no temporary file left


def test_a_failing_project_does_not_stop_the_rest():
    data, checked, fake = collect()
    assert checked == 2
    assert [r[0] for r in fake.runs] == ["owner/complete", "owner/split", "owner/broken"]
    broken = data["projects"][2]
    assert broken["error"] == "wheelgap exited 2: couldn't read uv.lock"
    assert broken["sha"] is None and broken["packages"] is None and broken["allowed"] == []
    assert check_lockdown.problems(data) == []


def test_a_fetch_failure_or_a_surprise_is_an_error_too():
    class Failing(Fake):
        def get(self, url, limit, headers):
            if "owner/complete" in url:
                raise lockdown_projects.ProjectError("api.github.com answered HTTP 404")
            return super().get(url, limit, headers)

        def run(self, folder, python, targets, timeout):
            if "owner/split" in (folder / "uv.lock").read_text():
                raise RuntimeError("boom\x1b[31m")
            return super().run(folder, python, targets, timeout)

    data, checked, _ = collect(fake=Failing({**REPORTS, "owner/broken": report()}))
    assert checked == 1
    assert data["projects"][0]["error"] == "api.github.com answered HTTP 404"
    assert data["projects"][1]["error"] == "RuntimeError: boom [31m"  # control characters dropped
    assert data["projects"][2]["error"] is None
    assert check_lockdown.problems(data) == []


def test_a_failing_project_keeps_its_last_good_result():
    previous, _, _ = collect()
    previous["projects"][0]["generated"] = "2026-12-03T03:00:00+00:00"
    data, checked, _ = collect(previous, Fake({"owner/split": REPORTS["owner/split"]}))
    assert checked == 1
    kept = data["projects"][0]
    assert kept["error"] == "wheelgap exited 2: couldn't read uv.lock"
    assert kept["generated"] == "2026-12-03T03:00:00+00:00" and kept["packages"] == 166 and kept["sha"] == SHA
    assert check_lockdown.problems(data) == []
    # Not across a change of Python or targets: those results would answer another question.
    data, _, _ = collect(dict(previous, python="3.14"), Fake({"owner/split": REPORTS["owner/split"]}))
    assert data["projects"][0]["sha"] is None


def test_nothing_is_written_when_no_project_could_be_checked(tmp_path, monkeypatch):
    config = tmp_path / "projects.toml"
    config.write_text('python = "3.13"\ntargets = ["linux-x86_64"]\n[[project]]\nrepo = "a/b"\nlockfile = "uv.lock"\n')
    out = tmp_path / "lockdown.json"
    out.write_text("previous", encoding="utf-8")

    def fail(url, limit, headers):
        raise lockdown_projects.ProjectError("couldn't reach api.github.com: offline")

    monkeypatch.setattr(lockdown_projects, "fetch", fail)
    assert lockdown_projects.main([str(config), str(out)]) == 1
    assert out.read_text(encoding="utf-8") == "previous"


def test_wheelgap_runs_without_the_token(tmp_path, monkeypatch):
    seen = {}

    def run(command, **kwargs):
        seen.update(kwargs, command=command)
        return type("P", (), {"returncode": 1, "stdout": json.dumps(report()), "stderr": ""})()

    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    monkeypatch.setattr(lockdown_projects.subprocess, "run", run)
    lockdown_projects.run_wheelgap(tmp_path, "3.13", TARGETS, 10)
    assert "GITHUB_TOKEN" not in seen["env"]
    assert seen["cwd"] == tmp_path and seen["timeout"] == 10
    assert seen["command"][1:] == ["-m", "wheelgap", "lockdown", "uv.lock", "-p", "3.13", "-t", ",".join(TARGETS),
                                   "--json", "--color", "never"]  # fmt: skip


def test_the_committed_config_and_data():
    config = lockdown_projects.load_config(ROOT / "data" / "lockdown_projects.toml")
    assert config["python"] == "3.13" and config["targets"] == TARGETS
    assert len(config["projects"]) == 8
    assert all(p["lockfile"] == "uv.lock" for p in config["projects"])
    data = json.loads((ROOT / "data" / "lockdown.json").read_text(encoding="utf-8"))
    assert check_lockdown.problems(data) == []
    assert [p["repo"] for p in data["projects"]] == [p["repo"] for p in config["projects"]]


def test_load_config_refuses_other_shapes(tmp_path):
    path = tmp_path / "projects.toml"
    for body in (
        'python = "3.13"\ntargets = ["linux-x86_64"]\n',
        'python = "3.13"\ntargets = ["linux-x86_64"]\n[[project]]\nrepo = "../x"\nlockfile = "uv.lock"\n',
        'python = "3.13"\ntargets = ["linux-x86_64"]\n[[project]]\nrepo = "a/b"\nlockfile = "../uv.lock"\n',
        'python = "3.13"\ntargets = ["linux-x86_64"]\n[[project]]\nrepo = "a/.."\nlockfile = "uv.lock"\n',
        'python = "3.13"\ntargets = ["linux-x86_64"]\n[[project]]\nrepo = "a/b"\nlockfile = "uv.lock"\n[[project]]\nrepo = "A/b"\nlockfile = "uv.lock"\n',
    ):
        path.write_text(body, encoding="utf-8")
        with pytest.raises(ValueError):
            lockdown_projects.load_config(path)


# The shape check


def test_check_lockdown_refuses_other_shapes():
    data, _, _ = collect()
    assert check_lockdown.problems([]) == ["not a JSON object"]
    assert "keys ['extra'] missing or unexpected" in check_lockdown.problems({**data, "extra": 1})
    bad = json.loads(json.dumps(data))
    bad["projects"][0]["allowed"][0]["name"] = "<script>"
    assert any("allowed entry" in p for p in check_lockdown.problems(bad))
    bad = json.loads(json.dumps(data))
    bad["projects"][1]["complete"] = True
    assert "owner/split: complete, with split or unknown packages" in check_lockdown.problems(bad)
    bad = json.loads(json.dumps(data))
    bad["projects"][1]["split"][0]["builds_on"] = ["solaris"]
    assert any("split entry" in p for p in check_lockdown.problems(bad))
    bad = json.loads(json.dumps(data))
    for p in bad["projects"]:
        p.update(branch=None, sha=None, packages=None, file=None, table=None, complete=None, settings=None,
                 allowed=[], split=[], error="failed")  # fmt: skip
    assert "no project was checked" in check_lockdown.problems(bad)


def test_check_lockdown_cli(tmp_path):
    data, _, _ = collect()
    good = tmp_path / "good.json"
    good.write_text(json.dumps(data), encoding="utf-8")
    assert check_lockdown.main([str(good)]) == 0
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert check_lockdown.main([str(bad)]) == 1


# The page


def test_page_shows_complete_split_and_failed_projects():
    data, _, _ = collect()
    out = build_lockdown_page.page(data)
    assert check_tables(out) == ["Each project's locked packages and the ones that must build from source"]
    row = out.split('<a href="https://github.com/owner/complete">owner/complete</a>', 1)[1].split("</tr>", 1)[0]
    assert "<td>166</td>" in row
    assert "<strong>3</strong>: jieba, evdev (Linux x86_64, Linux ARM64 only), pydantic-docs (git)" in row
    assert "<td>Complete</td>" in row
    row = out.split('<a href="https://github.com/owner/split">owner/split</a>', 1)[1].split("</tr>", 1)[0]
    assert "Not complete. Split: snowflake-connector-python builds on macOS Apple silicon: upgrade to 4.8.1" in row
    row = out.split('<a href="https://github.com/owner/broken">owner/broken</a>', 1)[1].split("</tr>", 1)[0]
    assert "<td>–</td><td>–</td><td>Couldn't check: wheelgap exited 2: couldn&#x27;t read uv.lock</td>" in row
    # The settings block of each checked project, folded; none for one that was never checked.
    assert out.count('<details class="fold"') == 2
    assert "<pre><code>no-build = true\nno-binary-package = [&quot;evdev&quot;, &quot;jieba&quot;" in out
    assert "uv lock --upgrade-package snowflake-connector-python" in out
    assert build_lockdown_page.UV_CHECK in out and "On 3 Dec 2026" in out
    assert "<pre><code>uvx wheelgap@latest lockdown uv.lock</code></pre>" in out
    assert "2 well-known projects" in out and "1 can refuse every other build today" in out
    assert build_campaigns.FOOTER in out and "<script" not in out
    assert f'<link rel="canonical" href="{build_lockdown_page.URL}">' in out


def test_page_marks_a_result_kept_from_an_earlier_night():
    data, _, _ = collect()
    data["projects"][0]["error"] = "api.github.com answered HTTP 502"
    data["projects"][0]["generated"] = "2026-12-03T03:00:00+00:00"
    out = build_lockdown_page.page(data)
    assert "Complete (as of 2026-12-03; the latest check failed: api.github.com answered HTTP 502)" in out


def test_page_escapes_everything_from_the_data():
    data, _, _ = collect()
    hostile = '<img src=x onerror="alert(1)">'
    p = data["projects"][1]
    p["repo"] = 'x/"><script>alert(1)</script>'
    p["split"][0]["name"] = hostile
    p["split"][0]["way_out"][0]["how"] = hostile
    p["settings"] = f"no-build = true\n{hostile}\n"
    data["projects"][2]["error"] = hostile
    out = build_lockdown_page.page(data)
    assert "<script" not in out and "<img" not in out
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in out
    assert 'href="https://github.com/x/&quot;&gt;&lt;script&gt;' in out


def test_build_writes_the_page_and_the_sitemap(tmp_path):
    data, _, _ = collect()
    src = tmp_path / "lockdown.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    site = tmp_path / "site"
    path = build_lockdown_page.build(src, site)
    assert path == site / "lockdown" / "index.html"
    assert "<title>Refusing install-time builds on popular Python projects</title>" in path.read_text(encoding="utf-8")
    build_lockdown_page.build(src, site)  # a second run doesn't list it twice
    assert (site / "sitemap.xml").read_text(encoding="utf-8").count(f"<loc>{build_lockdown_page.URL}</loc>") == 1
    src.write_text(json.dumps({**data, "schema": 2}), encoding="utf-8")
    with pytest.raises(SystemExit):
        build_lockdown_page.build(src, site)


def test_other_pages_link_it_once_built(tmp_path):
    platforms = tmp_path / "platforms"
    platforms.mkdir()
    assert "lockdown/" not in build_platform_pages._history_link(platforms)
    (tmp_path / "lockdown").mkdir()
    (tmp_path / "lockdown" / "index.html").write_text("", encoding="utf-8")
    assert '<a href="../lockdown/">' in build_platform_pages._history_link(platforms)
    coverage = {
        "generated": "2026-12-01T00:00:00+00:00", "wheelgap": "0.17.0",
        "targets": [{"label": "3.14 linux-x86_64", "python": "3.14", "platform": "linux-x86_64"}], "packages": [],
    }  # fmt: skip
    assert "lockdown/" not in build_install_builds.page(coverage, set())
    assert '<a href="../../lockdown/">' in build_install_builds.page(coverage, set(), lockdown=True)
    assert '<a href="lockdown/">' in (ROOT / "site" / "index.html").read_text(encoding="utf-8")


def test_the_workflow_refreshes_commits_and_publishes_it():
    workflow = (ROOT / ".github" / "workflows" / "scan.yml").read_text(encoding="utf-8")
    job = workflow.split("\n  lockdown:\n", 1)[1].split("\n  commit:\n", 1)[0]
    assert "contents: read" in job and "contents: write" not in job and "continue-on-error: true" in job
    assert 'uv run --no-project --with "$WHEELGAP" python scripts/lockdown_projects.py' in job
    assert "--previous data/lockdown.json" in job
    commit = workflow.split("\n  commit:\n", 1)[1].split("\n  cards:\n", 1)[0]
    assert "needs: [scan, pip-check, lockdown]" in commit
    assert "if python3 scripts/check_lockdown.py lockdown/lockdown.json; then" in commit
    step = workflow.split("- name: Assemble the site", 1)[1].split("\n      - ", 1)[0]
    built = step.index("if ! python3 scripts/build_lockdown_page.py data/lockdown.json _site; then")
    assert built < step.index("scripts/build_install_builds.py") and built < step.index("scripts/build_platform_pages.py")
    assert step.index("scripts/build_pages.py") < built
    assert "::warning::build_lockdown_page failed" in step
