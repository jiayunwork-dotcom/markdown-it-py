"""Tests for the versioned publish policy and the review/publish workflow.

The CommonMark fixture tests run the full repository spec fixtures
(``tests/test_cmark_spec/commonmark.json`` and the
``tests/test_port/fixtures/commonmark_spec.md`` fixture file) through
``review_for_publish`` -> ``publish_review``.
"""

from __future__ import annotations

import json
from pathlib import Path
import threading
from typing import Any

import pytest

from markdown_it import MarkdownIt, PublishReview
from markdown_it.token import Token
from markdown_it.utils import read_fixture_file

TESTS_DIR = Path(__file__).parents[1]
CMARK_JSON = TESTS_DIR / "test_cmark_spec" / "commonmark.json"
CMARK_FIXTURE_MD = TESTS_DIR / "test_port" / "fixtures" / "commonmark_spec.md"

SPEC_ENTRIES: list[dict[str, Any]] = json.loads(CMARK_JSON.read_text(encoding="utf-8"))
FIXTURE_CASES = read_fixture_file(CMARK_FIXTURE_MD)


def _apply_spec_quirks(example: int, output: str) -> str:
    """Apply the same port-specific normalisations as test_cmark_spec."""
    if example == 596:
        # this doesn't have any bearing on the output
        output = output.replace("mailto", "MAILTO")
    if example in [218, 239, 240]:
        # this doesn't have any bearing on the output
        output = output.replace(
            "<blockquote></blockquote>", "<blockquote>\n</blockquote>"
        )
    return output


class BlockingHighlight:
    """Highlight callback that blocks until ``release`` is set."""

    def __init__(self, output: str = "<pre><code>highlighted</code></pre>") -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.output = output
        self.calls = 0

    def __call__(self, content: str, lang: str, attrs: str) -> str:
        self.calls += 1
        self.entered.set()
        assert self.release.wait(5), "highlight callback was not released"
        return self.output


class FlakyHighlight:
    """Highlight callback that raises on its first ``fail_times`` calls."""

    def __init__(self, fail_times: int = 1) -> None:
        self.calls = 0
        self.fail_times = fail_times
        self.error = RuntimeError("highlight callback failed")

    def __call__(self, content: str, lang: str, attrs: str) -> str:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise self.error
        return f"<pre><code>highlighted: {content}</code></pre>"


# ---------------------------------------------------------------------------
# Policy versioning and validation
# ---------------------------------------------------------------------------


def test_initial_policy_is_version_zero_with_html_and_highlight_off() -> None:
    md = MarkdownIt()
    review = md.review_for_publish("before <span>x</span> after\n")
    assert isinstance(review, PublishReview)
    assert review.revision == 0
    # Raw inline HTML is not parsed under the initial policy.
    inline = next(token for token in review.tokens if token.type == "inline")
    assert all(child.type != "html_inline" for child in inline.children or [])
    html = md.publish_review(review)
    assert "<span>x</span>" not in html
    assert "&lt;span&gt;x&lt;/span&gt;" in html


def test_set_policy_advances_version_even_when_switches_unchanged() -> None:
    md = MarkdownIt()
    assert md.set_publish_policy(0, html=False, highlight=False) == 1
    assert md.set_publish_policy(1, html=False, highlight=False) == 2
    assert md.set_publish_policy(2, html=True, highlight=True) == 3
    assert md.set_publish_policy(3, html=True, highlight=True) == 4


@pytest.mark.parametrize(
    "bad_expected",
    [True, False, 0.0, 1.0, "0", "1", None, [], {}, object()],
)
def test_set_policy_rejects_non_boolean_integer_expected(bad_expected: Any) -> None:
    md = MarkdownIt()
    with pytest.raises(ValueError):
        md.set_publish_policy(bad_expected, html=False, highlight=False)
    # The rejected call left version 0 in place and the policy usable.
    assert md.set_publish_policy(0, html=False, highlight=False) == 1


@pytest.mark.parametrize("bad_html", [0, 1, 1.0, "true", None, object()])
def test_set_policy_rejects_non_bool_html(bad_html: Any) -> None:
    md = MarkdownIt()
    with pytest.raises(ValueError):
        md.set_publish_policy(0, html=bad_html, highlight=False)
    assert md.set_publish_policy(0, html=False, highlight=False) == 1


@pytest.mark.parametrize("bad_highlight", [0, 1, 1.0, "yes", None, object()])
def test_set_policy_rejects_non_bool_highlight(bad_highlight: Any) -> None:
    md = MarkdownIt()
    with pytest.raises(ValueError):
        md.set_publish_policy(0, html=False, highlight=bad_highlight)
    assert md.set_publish_policy(0, html=False, highlight=False) == 1


def test_stale_expected_leaves_policy_unchanged() -> None:
    md = MarkdownIt()
    assert md.set_publish_policy(0, html=True, highlight=False) == 1

    with pytest.raises(ValueError):
        md.set_publish_policy(0, html=False, highlight=False)
    with pytest.raises(ValueError):
        md.set_publish_policy(99, html=False, highlight=False)

    # The failed calls neither advanced the version nor changed the switches:
    # a review at revision 1 still parses raw HTML.
    review = md.review_for_publish("<p>raw <b>html</b></p>\n")
    assert review.revision == 1
    assert "<p>raw <b>html</b></p>" in md.publish_review(review)

    # A call carrying the current version still succeeds.
    assert md.set_publish_policy(1, html=False, highlight=False) == 2
    review2 = md.review_for_publish("<p>raw</p>\n")
    assert review2.revision == 2
    assert "<p>raw</p>" not in md.publish_review(review2)


def test_type_validation_happens_before_version_check() -> None:
    # `True` compares equal to the initial version 0 but must be rejected as
    # a boolean rather than accepted as the expected integer.
    md = MarkdownIt()
    with pytest.raises(ValueError):
        md.set_publish_policy(True, html=False, highlight=False)
    assert md.set_publish_policy(0, html=False, highlight=False) == 1


# ---------------------------------------------------------------------------
# Review parsing under the policy switches
# ---------------------------------------------------------------------------


def test_review_revision_is_version_at_call_start() -> None:
    md = MarkdownIt()
    first = md.review_for_publish("one\n")
    assert first.revision == 0
    md.set_publish_policy(0, html=True, highlight=False)
    second = md.review_for_publish("two\n")
    assert second.revision == 1
    # The first review keeps the revision it started with.
    assert first.revision == 0


def test_block_html_follows_policy_html_switch() -> None:
    text = "<div>raw block</div>\n"

    closed_md = MarkdownIt()
    closed = closed_md.review_for_publish(text)
    assert not any(t.type == "html_block" for t in closed.tokens)
    closed_html = closed_md.publish_review(closed)
    assert "<div>raw block</div>" not in closed_html
    assert "&lt;div&gt;raw block&lt;/div&gt;" in closed_html

    open_md = MarkdownIt()
    open_md.set_publish_policy(0, html=True, highlight=False)
    opened = open_md.review_for_publish(text)
    assert opened.revision == 1
    assert any(t.type == "html_block" for t in opened.tokens)
    assert open_md.publish_review(opened) == "<div>raw block</div>\n"


def test_inline_html_follows_policy_html_switch() -> None:
    text = 'before <span class="x">hi</span> after\n'

    closed_md = MarkdownIt()
    closed = closed_md.review_for_publish(text)
    inline = next(t for t in closed.tokens if t.type == "inline")
    assert all(c.type != "html_inline" for c in inline.children or [])
    assert (
        closed_md.publish_review(closed)
        == "<p>before &lt;span class=&quot;x&quot;&gt;hi&lt;/span&gt; after</p>\n"
    )

    open_md = MarkdownIt()
    open_md.set_publish_policy(0, html=True, highlight=False)
    opened = open_md.review_for_publish(text)
    inline = next(t for t in opened.tokens if t.type == "inline")
    assert [c.type for c in inline.children or []].count("html_inline") == 2
    assert open_md.publish_review(opened) == (
        '<p>before <span class="x">hi</span> after</p>\n'
    )


def test_review_tokens_match_instance_options_with_policy_html_value() -> None:
    text = "<div>\n\n# Heading\n\n[a]: /url\n\n[a]\n\n```\n<code>\n```\n"

    # Policy v0 forces html off, exactly like an instance configured with
    # html=False (all other options come from the commonmark preset).
    policy_md = MarkdownIt("commonmark")
    html_off_md = MarkdownIt("commonmark", {"html": False})
    review = policy_md.review_for_publish(text)
    assert review.revision == 0
    assert [t.as_dict() for t in review.tokens] == [
        t.as_dict() for t in html_off_md.parse(text)
    ]
    assert policy_md.publish_review(review) == html_off_md.render(text)

    # A policy revision with html on matches the plain commonmark instance.
    policy_on_md = MarkdownIt("commonmark")
    commonmark_md = MarkdownIt("commonmark")
    policy_on_md.set_publish_policy(0, html=True, highlight=False)
    review_on = policy_on_md.review_for_publish(text)
    assert review_on.revision == 1
    assert [t.as_dict() for t in review_on.tokens] == [
        t.as_dict() for t in commonmark_md.parse(text)
    ]
    assert policy_on_md.publish_review(review_on) == commonmark_md.render(text)


def test_mutating_review_tokens_or_children_cannot_change_published_html() -> None:
    md = MarkdownIt("commonmark")
    md.set_publish_policy(0, html=True, highlight=False)
    text = "# Title\n\n**bold** and <em>html</em>\n\n- item\n"
    expected = md.render(text)

    review = md.review_for_publish(text)

    # Mutate the top-level list and top-level tokens.
    review.tokens.append(Token(type="html_block", tag="", nesting=0, content="EVIL"))
    review.tokens[0].content = "MUTATED"
    review.tokens[0].attrs["class"] = "mutated"

    # Mutate nested inline tokens, their attributes and the child list.
    inline = next(token for token in review.tokens if token.type == "inline")
    assert inline.children is not None
    inline.children[0].content = "MUTATED CHILD"
    inline.children.append(Token(type="text", tag="", nesting=0, content="evil"))
    for child in inline.children:
        child.attrs["data-x"] = "y"

    assert md.publish_review(review) == expected


def test_review_tokens_are_independent_per_review() -> None:
    md = MarkdownIt()
    first = md.review_for_publish("first\n")
    second = md.review_for_publish("second\n")
    first.tokens.clear()
    first.tokens.append(Token(type="text", tag="", nesting=0, content="x"))
    assert second.tokens and second.tokens[0].type == "paragraph_open"
    assert md.publish_review(second) == "<p>second</p>\n"


# ---------------------------------------------------------------------------
# Publishing: highlight gating
# ---------------------------------------------------------------------------


def test_highlight_disabled_skips_instance_callback_and_escapes() -> None:
    calls: list[tuple[str, str, str]] = []

    def highlight(content: str, lang: str, attrs: str) -> str:
        calls.append((content, lang, attrs))
        return f"<span>{content}</span>"

    md = MarkdownIt("commonmark", {"highlight": highlight})
    # Initial policy version 0 has highlight off even though a callback exists.
    review = md.review_for_publish("```python extra\nx = 1\n```\n")
    html = md.publish_review(review)
    assert calls == []
    assert html == ('<pre><code class="language-python">x = 1\n</code></pre>\n')


def test_highlight_enabled_uses_instance_callback_with_library_arguments() -> None:
    calls: list[tuple[str, str, str]] = []

    def highlight(content: str, lang: str, attrs: str) -> str:
        calls.append((content, lang, attrs))
        return f'<span class="hl">{content}</span>'

    md = MarkdownIt("commonmark", {"highlight": highlight})
    assert md.set_publish_policy(0, html=False, highlight=True) == 1
    review = md.review_for_publish("```python extra\nx = 1\n```\n")
    html = md.publish_review(review)

    assert calls == [("x = 1\n", "python", "extra")]
    assert html == (
        '<pre><code class="language-python">'
        '<span class="hl">x = 1\n</span></code></pre>\n'
    )
    # The same callback configuration drives a normal render identically.
    assert html == md.render("```python extra\nx = 1\n```\n")


def test_highlight_callback_returning_empty_falls_back_to_escaping() -> None:
    md = MarkdownIt("commonmark", {"highlight": lambda content, lang, attrs: ""})
    md.set_publish_policy(0, html=False, highlight=True)
    review = md.review_for_publish("```\n<a>&</a>\n```\n")
    assert md.publish_review(review) == (
        "<pre><code>&lt;a&gt;&amp;&lt;/a&gt;\n</code></pre>\n"
    )


def test_highlight_callback_returning_pre_skips_internal_wrapper() -> None:
    md = MarkdownIt(
        "commonmark",
        {"highlight": lambda content, lang, attrs: f'<pre class="x">{content}</pre>'},
    )
    md.set_publish_policy(0, html=False, highlight=True)
    review = md.review_for_publish("```py\ncode\n```\n")
    assert md.publish_review(review) == '<pre class="x">code\n</pre>\n'


def test_highlight_exception_propagates_unchanged_and_review_can_retry() -> None:
    highlighter = FlakyHighlight(fail_times=1)
    md = MarkdownIt("commonmark", {"highlight": highlighter})
    md.set_publish_policy(0, html=False, highlight=True)
    review = md.review_for_publish("```\ncode\n```\n")

    with pytest.raises(RuntimeError) as exc_info:
        md.publish_review(review)
    assert exc_info.value is highlighter.error
    assert type(exc_info.value) is RuntimeError
    assert highlighter.calls == 1

    # The failed publication did not advance the policy version...
    assert md.review_for_publish("other\n").revision == 1
    # ...and the undelivered review can be retried.
    html = md.publish_review(review)
    assert highlighter.calls == 2
    assert "highlighted: code\n" in html

    # The successful attempt delivered the review exactly once.
    with pytest.raises(ValueError):
        md.publish_review(review)


# ---------------------------------------------------------------------------
# Review identity and lifecycle
# ---------------------------------------------------------------------------


def test_review_from_another_instance_is_rejected() -> None:
    md1 = MarkdownIt()
    md2 = MarkdownIt()

    review2 = md2.review_for_publish("from two\n")
    with pytest.raises(ValueError):
        md1.publish_review(review2)
    # The owning instance can still publish it; the rejected call did not
    # consume the review.
    assert md2.publish_review(review2) == "<p>from two</p>\n"

    review1 = md1.review_for_publish("from one\n")
    with pytest.raises(ValueError):
        md2.publish_review(review1)
    assert md1.publish_review(review1) == "<p>from one</p>\n"


def test_delivered_review_is_rejected_on_second_publish() -> None:
    md = MarkdownIt()
    review = md.review_for_publish("hello\n")
    assert md.publish_review(review) == "<p>hello</p>\n"
    with pytest.raises(ValueError):
        md.publish_review(review)


def test_expired_review_is_rejected_after_policy_change() -> None:
    md = MarkdownIt()
    old_review = md.review_for_publish("a <b>b</b>\n")
    assert old_review.revision == 0

    # Any successful policy call, even with identical switches, supersedes v0.
    assert md.set_publish_policy(0, html=False, highlight=False) == 1

    with pytest.raises(ValueError):
        md.publish_review(old_review)

    # Opening HTML at the next revision yields a fresh, publishable review.
    assert md.set_publish_policy(1, html=True, highlight=False) == 2
    new_review = md.review_for_publish("a <b>b</b>\n")
    assert new_review.revision == 2
    assert md.publish_review(new_review) == "<p>a <b>b</b></p>\n"


def test_publish_review_rejects_non_review_objects() -> None:
    md = MarkdownIt()
    with pytest.raises(TypeError):
        md.publish_review(["not", "a", "review"])  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        md.publish_review(None)  # type: ignore[arg-type]


def test_review_for_publish_requires_string() -> None:
    md = MarkdownIt()
    with pytest.raises(TypeError):
        md.review_for_publish(123)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Concurrency and ordering
# ---------------------------------------------------------------------------


def test_policy_change_while_highlight_is_blocking_still_succeeds_and_kills_review() -> (
    None
):
    blocker = BlockingHighlight()
    md = MarkdownIt("commonmark", {"highlight": blocker})
    assert md.set_publish_policy(0, html=False, highlight=True) == 1
    review = md.review_for_publish("```py\ncode\n```\n")

    outcome: dict[str, Any] = {}

    def publish() -> None:
        try:
            outcome["html"] = md.publish_review(review)
        except Exception as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=publish)
    thread.start()
    assert blocker.entered.wait(5)

    # The policy lock must not be held during rendering: this returns while
    # the highlight callback is still blocked.
    assert md.set_publish_policy(1, html=False, highlight=False) == 2

    blocker.release.set()
    thread.join(5)
    assert not thread.is_alive()

    # The policy change was ordered before delivery completed, so the review
    # fails even though rendering finished normally.
    assert "html" not in outcome
    assert isinstance(outcome["error"], ValueError)

    # The expired review is never deliverable.
    with pytest.raises(ValueError):
        md.publish_review(review)


def test_concurrent_publish_of_same_review_delivers_at_most_one_html() -> None:
    md = MarkdownIt()
    md.set_publish_policy(0, html=True, highlight=False)
    review = md.review_for_publish("Hello **world**\n")

    thread_count = 4
    barrier = threading.Barrier(thread_count)
    htmls: list[str] = []
    errors: list[ValueError] = []
    results_lock = threading.Lock()

    def worker() -> None:
        barrier.wait(5)
        try:
            html = md.publish_review(review)
        except ValueError as exc:
            with results_lock:
                errors.append(exc)
        else:
            with results_lock:
                htmls.append(html)

    threads = [threading.Thread(target=worker) for _ in range(thread_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)

    assert all(not thread.is_alive() for thread in threads)
    assert len(htmls) == 1
    assert htmls[0] == "<p>Hello <strong>world</strong></p>\n"
    assert len(errors) == thread_count - 1


def test_concurrent_publish_of_same_blocking_review_renders_once() -> None:
    blocker = BlockingHighlight(output="<pre>ONLY ONCE</pre>")
    md = MarkdownIt("commonmark", {"highlight": blocker})
    md.set_publish_policy(0, html=False, highlight=True)
    review = md.review_for_publish("```\ncode\n```\n")

    thread_count = 4
    barrier = threading.Barrier(thread_count)
    outcomes: list[tuple[str, str]] = []
    outcomes_lock = threading.Lock()

    def worker() -> None:
        barrier.wait(5)
        try:
            html = md.publish_review(review)
        except ValueError as exc:
            with outcomes_lock:
                outcomes.append(("error", str(exc)))
        else:
            with outcomes_lock:
                outcomes.append(("ok", html))

    threads = [threading.Thread(target=worker) for _ in range(thread_count)]
    for thread in threads:
        thread.start()

    # Wait until the single claim winner is inside the blocking callback.
    assert blocker.entered.wait(5)
    blocker.release.set()
    for thread in threads:
        thread.join(5)

    assert all(not thread.is_alive() for thread in threads)
    assert blocker.calls == 1
    oks = [value for kind, value in outcomes if kind == "ok"]
    assert len(oks) == 1
    assert "ONLY ONCE" in oks[0]
    assert sum(1 for kind, _ in outcomes if kind == "error") == thread_count - 1


def test_concurrent_publish_of_distinct_reviews_all_succeed() -> None:
    md = MarkdownIt()
    md.set_publish_policy(0, html=True, highlight=False)
    reviews = [md.review_for_publish(f"Paragraph number {i}\n") for i in range(8)]
    results: dict[int, str] = {}
    errors: list[Exception] = []

    def worker(index: int, review: PublishReview) -> None:
        try:
            results[index] = md.publish_review(review)
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(i, review))
        for i, review in enumerate(reviews)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)

    assert not errors
    assert all(not thread.is_alive() for thread in threads)
    assert results == {i: f"<p>Paragraph number {i}</p>\n" for i in range(8)}


# ---------------------------------------------------------------------------
# Original API stays on the instance configuration
# ---------------------------------------------------------------------------


def test_parse_render_and_render_section_keep_instance_configuration() -> None:
    md = MarkdownIt("commonmark", {"section_references": True})

    # The publish policy starts closed, but the instance itself keeps the
    # commonmark preset's html=True option.
    assert md.options["html"] is True
    review = md.review_for_publish("<b>policy</b>\n")
    assert review.revision == 0
    assert "&lt;b&gt;policy&lt;/b&gt;" in md.publish_review(review)

    assert md.render("<b>instance</b>\n") == "<p><b>instance</b></p>\n"
    tokens = md.parse("<div>instance html block</div>\n")
    assert any(token.type == "html_block" for token in tokens)

    env: dict[str, Any] = {}
    assert md.renderSection("## Heading\n\nText\n", 0, env) == (
        "<h2>Heading</h2>\n<p>Text</p>\n"
    )
    assert env["section_references"]

    # Changing the publish policy must not touch the instance options or the
    # behaviour of the original methods.
    md.set_publish_policy(0, html=True, highlight=True)
    assert md.options["html"] is True
    assert md.options["highlight"] is None
    assert md.render("<i>still instance config</i>\n") == (
        "<p><i>still instance config</i></p>\n"
    )


def test_policy_workflow_usage_flow() -> None:
    """End-to-end usage: review, publish, tighten policy, re-review."""
    md = MarkdownIt("commonmark")
    source = "## Release notes\n\nHello **world**.\n\n```python\nprint('hi')\n```\n"

    # Version 0: safe default policy (no raw HTML, no highlight callback).
    review = md.review_for_publish(source)
    assert review.revision == 0
    first_html = md.publish_review(review)
    assert "<h2>Release notes</h2>" in first_html
    assert "<strong>world</strong>" in first_html
    assert "print('hi')" in first_html

    # The on-duty editor tightens (here: re-asserts the safe switches and
    # enables HTML review + highlighting for a trusted channel).
    md.set_publish_policy(0, html=True, highlight=False)
    with pytest.raises(ValueError):
        md.publish_review(review)  # the old review is stale

    new_review = md.review_for_publish(source)
    assert new_review.revision == 1
    second_html = md.publish_review(new_review)
    assert second_html == md.render(source)


# ---------------------------------------------------------------------------
# CommonMark fixture-driven coverage
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "entry", SPEC_ENTRIES, ids=[f"example-{e['example']}" for e in SPEC_ENTRIES]
)
def test_commonmark_json_fixture_review_publish_matches_spec(
    entry: dict[str, Any],
) -> None:
    """Every CommonMark 0.31.2 spec example passes through review/publish."""
    md = MarkdownIt("commonmark")
    assert md.set_publish_policy(0, html=True, highlight=False) == 1

    review = md.review_for_publish(entry["markdown"])
    assert review.revision == 1
    output = md.publish_review(review)
    # Same port-specific normalisations as tests/test_cmark_spec/test_spec.py.
    output = _apply_spec_quirks(entry["example"], output)

    assert output == entry["html"]


@pytest.mark.parametrize(
    "line,title,source,expected",
    FIXTURE_CASES,
    ids=[f"fixture-line-{case[0]}" for case in FIXTURE_CASES],
)
def test_commonmark_spec_md_fixture_review_publish(
    line: int, title: str, source: str, expected: str
) -> None:
    """The repository's ``commonmark_spec.md`` fixture via the review API."""
    md = MarkdownIt("commonmark")
    md.set_publish_policy(0, html=True, highlight=False)
    review = md.review_for_publish(source)
    output = md.publish_review(review)
    # The port emits an empty blockquote as <blockquote></blockquote>; the
    # stored spec HTML uses a newline (examples 218/239/240).
    output = output.replace("<blockquote></blockquote>", "<blockquote>\n</blockquote>")
    assert output.rstrip() == expected.rstrip()


@pytest.mark.parametrize(
    "line,title,source,expected",
    FIXTURE_CASES,
    ids=[f"closed-line-{case[0]}" for case in FIXTURE_CASES],
)
def test_closed_policy_fixture_matches_html_disabled_instance(
    line: int, title: str, source: str, expected: str
) -> None:
    """Policy v0 (html off) renders exactly like an html=False instance."""
    policy_md = MarkdownIt("commonmark")
    html_off_md = MarkdownIt("commonmark", {"html": False})

    review = policy_md.review_for_publish(source)
    assert review.revision == 0
    assert policy_md.publish_review(review) == html_off_md.render(source)
