"""Package pages carry schema.org structured data for search engines (#100)."""

import json
import re

from scripts import build_pages

TARGETS = [
    {"label": "3.13 linux-x86_64", "python": "3.13", "platform": "linux-x86_64"},
    {"label": "3.13 musl-aarch64", "python": "3.13", "platform": "musl-aarch64"},
]


def scan(name="numpy", version="2.3.1"):
    package = {"rank": 1, "name": name, "version": version, "downloads": 1, "pure": False, "error": None,
               "results": ["wheel", "source"]}
    return {"schema": 1, "generated": "2026-11-16T03:20:00+00:00", "wheelgap": "0.11.0", "targets": TARGETS,
            "summary": {}, "packages": [package]}


def blocks(page):
    return re.findall(r'<script type="application/ld\+json">\n(.*?)\n  </script>', page, re.S)


def build(data):
    return build_pages.page(data["packages"][0], data, "3.13")


def test_fields_and_valid_json():
    page = build(scan())
    (block,) = blocks(page)
    data = json.loads(block)
    assert data == {
        "@context": "https://schema.org",
        "@type": "SoftwareSourceCode",
        "name": "numpy",
        "url": "https://wheelgap.github.io/tracker/p/numpy/",
        "sameAs": "https://pypi.org/project/numpy/",
        "programmingLanguage": "Python",
        "description": data["description"],
        "version": "2.3.1",
    }
    # The same sentence as the meta description.
    meta = re.search(r'<meta name="description" content="([^"]*)">', page).group(1)
    assert meta == data["description"].replace("&", "&amp;")
    assert "numpy 2.3.1 has a prebuilt wheel for 1 of 2 platforms" in data["description"]


def test_open_graph_and_twitter_card_tags():
    page = build(scan())

    def meta(prefix, key):
        match = re.search(rf'<meta {prefix}="{key}" content="([^"]*)">', page)
        assert match, key
        return match.group(1)

    assert meta("property", "og:type") == "website"
    # The fixture builds from source on one platform, so the title is the error people search for.
    assert meta("property", "og:title") == "Failed building wheel for numpy? Where pip builds it from source, and the fix"
    assert meta("property", "og:url") == "https://wheelgap.github.io/tracker/p/numpy/"
    assert meta("property", "og:image") == "https://wheelgap.github.io/tracker/og.png"
    assert meta("property", "og:image:width") == "1280"
    assert meta("property", "og:image:height") == "640"
    assert "5,000 most downloaded PyPI packages" in meta("property", "og:image:alt")
    assert meta("name", "twitter:card") == "summary_large_image"


def test_open_graph_values_are_escaped():
    page = build(scan(name='evil"&<x>'))
    assert 'evil&quot;&amp;&lt;x&gt;' in page
    assert 'content="evil"&' not in page


def test_a_script_end_tag_in_the_name_cannot_end_the_block():
    name = "evil</script><script>alert(1)</script>&x"
    page = build(scan(name=name))
    assert "</script><script>alert" not in page
    assert page.count("</script>") == 1  # only the block's own end tag
    (block,) = blocks(page)
    assert "<" not in block and ">" not in block and "&" not in block
    data = json.loads(block)
    assert data["name"] == name
    assert data["sameAs"] == f"https://pypi.org/project/{build_pages.canonical(name)}/"


def test_same_as_uses_the_canonical_name_like_url():
    data = json.loads(blocks(build(scan(name="Foo_Bar.baz")))[0])
    assert data["url"] == "https://wheelgap.github.io/tracker/p/foo-bar-baz/"
    assert data["sameAs"] == "https://pypi.org/project/foo-bar-baz/"


def test_no_version_leaves_the_key_out():
    page = build(scan(version=None))
    assert "version" not in json.loads(blocks(page)[0])


def test_unicode_stays_readable_and_parses():
    text = build_pages.json_ld("café", "1.0", "https://example.com/", "Ünïcode — fine")
    assert "café" in text  # not \\u-escaped beyond < > &
    (block,) = blocks(text)
    data = json.loads(block)
    assert data["name"] == "café" and data["description"] == "Ünïcode — fine"


def test_page_has_no_executable_script():
    # The JSON-LD block is data, not script: every <script> tag on the page is one.
    page = build(scan())
    tags = re.findall(r"<script\b[^>]*>", page, re.I)
    assert tags
    assert len(tags) == page.lower().count("<script")
    assert all(tag == '<script type="application/ld+json">' for tag in tags)


def test_one_heading_and_the_badge_folded():
    page = build(scan())
    # The h1 keeps its wording (it's the page's SEO title too); the release is a line in the card, not a second heading.
    assert page.count("<h1>") == 1 and "<h1>" in page
    assert 'class="card-title"' not in page
    assert '<strong class="card-release">' in page
    assert '<details class="fold">\n      <summary><h2>Badge for your README</h2></summary>' in page
    assert 'class="eyebrow"' not in page


def test_title_and_answer_follow_the_error_people_search_for():
    def page(results, platforms):
        data = scan()
        data["targets"] = [{"label": f"3.13 {pl}", "python": "3.13", "platform": pl} for pl in platforms]
        data["packages"][0]["results"] = results
        return build(data)

    built = page(["wheel", "source"], ["linux-x86_64", "win-arm64"])
    assert "<h1>Failed building wheel for numpy?</h1>" in built
    assert "--from-log - -p 3.13 -t win-arm64" in built

    none_to_build = page(["wheel", "missing"], ["linux-x86_64", "win-arm64"])
    assert "<h1>No matching distribution found for numpy?</h1>" in none_to_build
    assert "uvx wheelgap requirements.txt -p 3.13 -t win-arm64" in none_to_build
    assert "--from-log" not in none_to_build

    covered = page(["wheel", "wheel"], ["linux-x86_64", "win-arm64"])
    assert "<h1>numpy wheel coverage</h1>" in covered
    assert "why-it-fails" not in covered


def _page(results, labels, name="numpy", version="2.3.1"):
    data = scan(name, version)
    data["targets"] = [{"label": label, "python": label.split()[0], "platform": label.split()[1]} for label in labels]
    data["packages"][0]["results"] = results
    return build(data)


def test_the_example_command_names_a_python_and_platform_with_the_error():
    # linux-x86_64's gap is free-threaded only; 3.13's own gap is on win-arm64, so that's the command.
    built = _page(["source", "wheel", "source"], ["3.13t linux-x86_64", "3.13 linux-x86_64", "3.13 win-arm64"])
    assert "--from-log - -p 3.13 -t win-arm64" in built
    assert "Windows ARM64" in built and "Linux x86_64 (the table" not in built


def test_gaps_only_on_free_threaded_or_pyodide_keep_the_coverage_title():
    free_threaded = _page(["source", "wheel"], ["3.13t linux-x86_64", "3.13 linux-x86_64"])
    assert "<h1>numpy wheel coverage</h1>" in free_threaded and "why-it-fails" not in free_threaded
    pyodide = _page(["source", "wheel"], ["3.13 pyodide", "3.13 linux-x86_64"])
    assert "<h1>numpy wheel coverage</h1>" in pyodide and "why-it-fails" not in pyodide


def test_no_matching_distribution_mentions_the_fallback_to_an_older_release():
    built = _page(["wheel", "missing"], ["3.13 linux-x86_64", "3.13 win-arm64"])
    assert "falls back to an older release" in built
    assert "numpy==2.3.1 pinned" in built


def test_the_answer_escapes_the_package_name_once():
    built = _page(["wheel", "source"], ["3.13 linux-x86_64", "3.13 win-arm64"], name="a&b<x>", version="1&2")
    assert "<h1>Failed building wheel for a&amp;b&lt;x&gt;?</h1>" in built
    assert "Failed building wheel for a&amp;b&lt;x&gt;&quot;" in built
    assert "&amp;amp;" not in built and "<x>" not in built
