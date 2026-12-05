"""Tests for the ``section_references`` option and ``MarkdownIt.renderSection``."""

import copy

import pytest

from markdown_it import MarkdownIt


def make_md() -> MarkdownIt:
    return MarkdownIt("commonmark", {"section_references": True})


def test_sections_split_at_top_level_h2():
    md = make_md()
    env = {}
    md.render("intro\n\n## One\n\ntext\n\n## Two\n\ntext\n", env)
    assert [s["start"] for s in env["section_references"]] == [0, 2, 6]
    assert [s["end"] for s in env["section_references"]] == [2, 6, 9]


def test_no_leading_section_when_document_starts_with_h2():
    md = make_md()
    env = {}
    md.render("## One\n\ntext\n", env)
    assert [(s["start"], s["end"]) for s in env["section_references"]] == [(0, 3)]


def test_setext_h2_starts_section_at_first_line():
    md = make_md()
    env = {}
    md.render("Title\n---\n\ntext\n", env)
    assert [(s["start"], s["end"]) for s in env["section_references"]] == [(0, 4)]


def test_nested_h2_is_not_a_boundary():
    md = make_md()
    env = {}
    md.render("> ## quoted\n\n- ## listed\n\ntext\n", env)
    assert [(s["start"], s["end"]) for s in env["section_references"]] == [(0, 5)]


def test_h1_h3_are_not_boundaries():
    md = make_md()
    env = {}
    md.render("# One\n\n### Three\n\ntext\n", env)
    assert [(s["start"], s["end"]) for s in env["section_references"]] == [(0, 5)]


def test_no_heading_single_section():
    md = make_md()
    env = {}
    md.render("just text\n", env)
    assert env["section_references"] == [{"start": 0, "end": 1, "definitions": []}]


def test_empty_document_is_one_section():
    md = make_md()
    env = {}
    assert md.render("", env) == ""
    assert env["section_references"] == [{"start": 0, "end": 0, "definitions": []}]


def test_trailing_newline_does_not_add_a_line():
    md = make_md()
    env = {}
    md.render("## A\ntext\n", env)
    assert [(s["start"], s["end"]) for s in env["section_references"]] == [(0, 2)]


def test_crlf_counts_as_one_newline():
    md = make_md()
    env = {}
    html = md.render("## A\r\n\r\n[x]\r\n\r\n[x]: /a\r\n", env)
    assert html == '<h2>A</h2>\n<p><a href="/a">x</a></p>\n'
    assert env["section_references"] == [
        {
            "start": 0,
            "end": 5,
            "definitions": [
                {"label": "X", "href": "/a", "start": 4, "end": 5, "selected": True}
            ],
        }
    ]


def test_references_resolve_within_own_section_only():
    md = make_md()
    env = {}
    html = md.render(
        "[a] [b]\n"
        "\n"
        "[a]: /intro-a\n"
        "\n"
        "## One\n"
        "\n"
        "[a] [b] ![i]\n"
        "\n"
        "[a]: /one-a\n"
        "[b]: /one-b\n"
        "[i]: /one-i.png\n"
        "\n"
        "## Two\n"
        "\n"
        "[a] [b] ![i]\n"
        "\n"
        "[a]: /two-a\n",
        env,
    )
    assert html == (
        '<p><a href="/intro-a">a</a> [b]</p>\n'
        "<h2>One</h2>\n"
        '<p><a href="/one-a">a</a> <a href="/one-b">b</a> '
        '<img src="/one-i.png" alt="i" /></p>\n'
        "<h2>Two</h2>\n"
        '<p><a href="/two-a">a</a> [b] ![i]</p>\n'
    )


def test_reference_in_heading_uses_own_section():
    md = make_md()
    env = {}
    html = md.render("## [a] and [b]\n\n[a]: /here\n\n## [a]\n\n[b]: /there\n", env)
    assert html == (
        '<h2><a href="/here">a</a> and [b]</h2>\n<h2>[a]</h2>\n'
    )


def test_definition_after_use_is_found():
    md = make_md()
    env = {}
    html = md.render("## S\n\n[later]\n\n[later]: /url\n", env)
    assert html == '<h2>S</h2>\n<p><a href="/url">later</a></p>\n'


def test_first_definition_in_section_wins_and_duplicates_are_hidden():
    md = make_md()
    env = {}
    html = md.render("[a]: /first\n[a]: /second\n\n[a]\n", env)
    # the duplicate definition is consumed, not rendered as body text
    assert html == '<p><a href="/first">a</a></p>\n'
    definitions = env["section_references"][0]["definitions"]
    assert [(d["href"], d["selected"]) for d in definitions] == [
        ("/first", True),
        ("/second", False),
    ]


def test_same_label_independent_per_section():
    md = make_md()
    env = {}
    html = md.render("## A\n\n[x]\n\n[x]: /a\n\n## B\n\n[x]\n\n[x]: /b\n", env)
    assert '<a href="/a">x</a>' in html
    assert '<a href="/b">x</a>' in html
    sections = env["section_references"]
    assert sections[0]["definitions"][0]["selected"] is True
    assert sections[1]["definitions"][0]["selected"] is True


def test_label_normalization():
    md = make_md()
    env = {}
    # surrounding whitespace is stripped, inner whitespace collapsed,
    # and matching is unicode case-folded
    html = md.render("[  A\t B  ] [ẞ] [ss]\n\n[a b]: /x\n[SS]: /y\n", env)
    assert '<a href="/x">  A\t B  </a>' in html
    assert html.count('href="/y"') == 2


def test_undefined_reference_renders_as_text():
    md = make_md()
    env = {}
    html = md.render("[missing] and ![gone]\n", env)
    assert html == "<p>[missing] and ![gone]</p>\n"
    assert env["section_references"][0]["definitions"] == []


def test_invalid_definition_is_not_listed():
    md = make_md()
    env = {}
    html = md.render("[a]: <bad destination\n\n[a]\n", env)
    assert "<p>[a]: &lt;bad destination</p>" in html
    assert env["section_references"][0]["definitions"] == []


def test_definition_in_blockquote_belongs_to_its_section():
    md = make_md()
    env = {}
    html = md.render("## A\n\n> [x]: /quoted\n> [x]\n\n## B\n\n[x]\n", env)
    assert '<a href="/quoted">x</a>' in html
    assert html.rstrip().endswith("<p>[x]</p>")
    (definition,) = env["section_references"][0]["definitions"]
    assert (definition["start"], definition["end"]) == (2, 3)


def test_review_table_contents():
    md = make_md()
    env = {}
    md.render(
        'intro\n\n[a]: /a "title"\n\n## S\n\n[b]: /b\n[c]: /c\n[c]: /c2\n', env
    )
    assert env["section_references"] == [
        {
            "start": 0,
            "end": 4,
            "definitions": [
                {"label": "A", "href": "/a", "start": 2, "end": 3, "selected": True}
            ],
        },
        {
            "start": 4,
            "end": 9,
            "definitions": [
                {"label": "B", "href": "/b", "start": 6, "end": 7, "selected": True},
                {"label": "C", "href": "/c", "start": 7, "end": 8, "selected": True},
                {"label": "C", "href": "/c2", "start": 8, "end": 9, "selected": False},
            ],
        },
    ]


def test_env_replaced_on_every_run():
    md = make_md()
    env = {}
    md.render("[a]: /1\n\n[a]\n", env)
    first = env["section_references"]
    snapshot = copy.deepcopy(first)
    md.render("## H\n\n[b]: /2\n\n[b]\n", env)
    second = env["section_references"]
    assert first is not second
    assert first == snapshot  # the old review list is not mutated
    assert len(second) == 1
    assert [d["label"] for d in second[0]["definitions"]] == ["B"]
    # no internal bookkeeping keys are left behind
    assert set(env) == {"section_references"}


def test_legacy_reference_keys_not_read_not_written():
    md = make_md()
    env = {"references": {"A": {"title": "", "href": "/pre", "map": [0, 1]}}}
    html = md.render("[a]\n\n[a]: /here\n", env)
    # the pre-seeded "references" entry is neither used nor extended
    assert html == '<p><a href="/here">a</a></p>\n'
    assert env["references"] == {"A": {"title": "", "href": "/pre", "map": [0, 1]}}
    assert "duplicate_refs" not in env


def test_option_disabled_keeps_legacy_behaviour():
    md = MarkdownIt("commonmark")
    env = {}
    html = md.render("[a]: /1\n[a]: /2\n\n[a]\n", env)
    assert html == '<p><a href="/1">a</a></p>\n'
    assert "section_references" not in env
    assert env["references"] == {"A": {"title": "", "href": "/1", "map": [0, 1]}}
    assert env["duplicate_refs"] == [
        {"title": "", "href": "/2", "label": "A", "map": [1, 2]}
    ]


def test_option_false_keeps_legacy_behaviour():
    md = MarkdownIt("commonmark", {"section_references": False})
    env = {}
    md.render("[a]: /1\n\n[a]\n", env)
    assert "section_references" not in env
    assert "references" in env


def test_token_maps_still_point_to_source_lines():
    md = make_md()
    env = {}
    tokens = md.parse("## A\n\ntext\n\n## B\n\nmore\n", env)
    assert [(t.type, t.map) for t in tokens] == [
        ("heading_open", [0, 1]),
        ("inline", [0, 1]),
        ("heading_close", None),
        ("paragraph_open", [2, 3]),
        ("inline", [2, 3]),
        ("paragraph_close", None),
        ("heading_open", [4, 5]),
        ("inline", [4, 5]),
        ("heading_close", None),
        ("paragraph_open", [6, 7]),
        ("inline", [6, 7]),
        ("paragraph_close", None),
    ]


def test_parse_inline_does_not_crash():
    md = make_md()
    env = {}
    assert md.renderInline("[a]", env) == "[a]"


def test_render_section_returns_section_html_of_full_render():
    md = make_md()
    text = (
        "intro [a]\n\n[a]: /intro\n\n## One\n\npara *one*\n\n## Two\n\npara **two**\n"
    )
    env = {}
    full = md.render(text, env)
    parts = [
        md.renderSection(text, section["start"], env)
        for section in env["section_references"]
    ]
    assert parts == [
        "<p>intro <a href=\"/intro\">a</a></p>\n",
        "<h2>One</h2>\n<p>para <em>one</em></p>\n",
        "<h2>Two</h2>\n<p>para <strong>two</strong></p>\n",
    ]
    assert "".join(parts) == full


def test_render_section_env_gets_full_review_table():
    md = make_md()
    text = "## A\n\n[x]\n\n[x]: /a\n\n## B\n\n[y]\n\n[y]: /b\n"
    env = {}
    md.renderSection(text, 6, env)
    assert [s["start"] for s in env["section_references"]] == [0, 6]
    assert [d["label"] for d in env["section_references"][0]["definitions"]] == ["X"]
    assert [d["label"] for d in env["section_references"][1]["definitions"]] == ["Y"]


def test_render_section_env_defaults_to_none():
    md = make_md()
    assert md.renderSection("## H\n\ntext\n", 0) == "<h2>H</h2>\n<p>text</p>\n"


def test_render_section_empty_document():
    md = make_md()
    assert md.renderSection("", 0) == ""


def test_render_section_errors():
    md = make_md()
    text = "## A\n\ntext\n"
    env = {"section_references": "sentinel"}
    for start in (True, False, 0.0, "0", None, 1, 2, -1, 100):
        with pytest.raises(ValueError):
            md.renderSection(text, start, env)  # type: ignore[arg-type]
    # env is left unchanged on failure
    assert env == {"section_references": "sentinel"}


def test_render_section_requires_option():
    md = MarkdownIt("commonmark")
    env = {}
    with pytest.raises(ValueError):
        md.renderSection("## A\n", 0, env)
    assert env == {}
