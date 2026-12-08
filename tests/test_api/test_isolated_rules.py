"""Tests for thread-local isolated rule layers.

``MarkdownIt.reset_rules(isolated=True)`` snapshots the rules visible in the
calling thread and keeps every ``enable``/``disable`` change inside that
thread's layer.  The layer is restored on both normal and exceptional exit,
nests per thread, and is invisible to other threads sharing the parser.
"""

from __future__ import annotations

import threading
from typing import cast

import pytest

from markdown_it import MarkdownIt
from markdown_it.rules_core.state_core import StateCore

HTML_SOURCE = "<div>raw html</div>\n"
HTML_ESCAPED = "&lt;div&gt;raw html&lt;/div&gt;"


def test_isolated_block_scopes_enable_and_disable() -> None:
    md = MarkdownIt()
    global_rules = md.get_active_rules()

    with md.reset_rules(isolated=True):
        md.disable(["html_block", "html_inline", "emphasis"])
        active = md.get_active_rules()
        assert "html_block" not in active["block"]
        assert "html_inline" not in active["inline"]
        assert "emphasis" not in active["inline"]
        # ruler2 carries the matching emphasis post-processing rule
        assert "emphasis" not in active["inline2"]

        assert HTML_ESCAPED in md.render(HTML_SOURCE)
        assert "<strong>" not in md.render("**bold**")

    # the shared parser is untouched after the outermost layer exits
    assert md.get_active_rules() == global_rules
    assert "<div>raw html</div>" in md.render(HTML_SOURCE)
    assert "<strong>bold</strong>" in md.render("**bold**")


def test_isolated_block_restores_rules_when_body_raises() -> None:
    md = MarkdownIt()
    before = md.get_active_rules()

    with pytest.raises(RuntimeError, match="boom"), md.reset_rules(isolated=True):
        md.disable(["html_block", "emphasis"])
        raise RuntimeError("boom")

    assert md.get_active_rules() == before
    assert "<div>raw html</div>" in md.render(HTML_SOURCE)
    assert "<strong>x</strong>" in md.render("**x**")


def test_get_active_rules_reports_all_four_chains() -> None:
    md = MarkdownIt()
    with md.reset_rules(isolated=True):
        md.disable(
            ["normalize", "html_block", "html_inline", "emphasis", "strikethrough"]
        )
        active = md.get_active_rules()
        assert set(active) == {"core", "block", "inline", "inline2"}
        assert "normalize" not in active["core"]
        assert "html_block" not in active["block"]
        assert "html_inline" not in active["inline"]
        assert "emphasis" not in active["inline"]
        # strikethrough was already disabled by the commonmark preset in
        # ruler and ruler2; disabling it again must not change the structure
        assert isinstance(active["inline2"], list)


def test_parse_and_parse_inline_follow_the_isolated_chains() -> None:
    md = MarkdownIt()

    def inline_child_types(source: str) -> list[str]:
        tokens = md.parse(source)
        inline_token = next(t for t in tokens if t.type == "inline")
        return [t.type for t in (inline_token.children or [])]

    with md.reset_rules(isolated=True):
        md.disable(["html_block", "html_inline", "emphasis"])

        # the block parse runs the isolated inline chain for paragraph content
        assert "strong_open" not in inline_child_types("**x**\n")

        inline_tokens = md.parseInline("**x**")
        children = inline_tokens[0].children or []
        assert [t.type for t in children] == ["text"]
        assert children[0].content == "**x**"

        html_tokens = md.parse(HTML_SOURCE)
        assert not any(t.type == "html_block" for t in html_tokens)

    # after the layer is popped the global chains are back in effect
    assert "strong_open" in inline_child_types("**x**\n")
    assert any(t.type == "html_block" for t in md.parse(HTML_SOURCE))


def test_block_paragraph_alias_chain_uses_the_layer() -> None:
    md = MarkdownIt()
    source = "paragraph text\n# ATX heading\n"

    assert "<p>paragraph text</p>" in md.render(source)
    assert "<h1>ATX heading</h1>" in md.render(source)
    # the heading rule participates in the 'paragraph' terminator alias chain
    assert any(fn.__name__ == "heading" for fn in md.block.ruler.getRules("paragraph"))

    with md.reset_rules(isolated=True):
        md.disable("heading")
        # the alias chain seen by the paragraph rule drops the heading callback
        assert not [
            fn
            for fn in md.block.ruler.getRules("paragraph")
            if fn.__name__ == "heading"
        ]
        output = md.render(source)
        assert "<h1>" not in output
        # without the terminator the paragraph swallows the heading line
        assert "# ATX heading" in output

    assert "<h1>ATX heading</h1>" in md.render(source)
    assert any(fn.__name__ == "heading" for fn in md.block.ruler.getRules("paragraph"))


def test_inline_delimiter_finalization_chain_uses_the_layer() -> None:
    md = MarkdownIt()

    with md.reset_rules(isolated=True):
        md.disable("emphasis")
        # the ruler2 chain performs emphasis/strikethrough delimiter closing
        chain = md.inline.ruler2.getRules("")
        assert len(chain) == len(md.get_active_rules()["inline2"])
        assert "emphasis" not in md.get_active_rules()["inline2"]
        output = md.render("**bold** *italic*")
        assert "<strong>" not in output
        assert "<em>" not in output

    assert "<strong>bold</strong>" in md.render("**bold**")
    assert "<em>italic</em>" in md.render("*italic*")


@pytest.mark.parametrize("inner_mode", ["isolated=True", "default", "isolated=False"])
def test_nested_layers_inherit_and_restore(inner_mode: str) -> None:
    md = MarkdownIt()
    global_rules = md.get_active_rules()

    with md.reset_rules(isolated=True):
        md.disable("html_block")
        assert "html_block" not in md.get_active_rules()["block"]
        assert "html_inline" in md.get_active_rules()["inline"]

        if inner_mode == "isolated=True":
            inner_cm = md.reset_rules(isolated=True)
        elif inner_mode == "isolated=False":
            inner_cm = md.reset_rules(isolated=False)
        else:
            inner_cm = md.reset_rules()
        with inner_cm:
            # the inner layer inherits the outer layer's current rules
            md.enable("html_block")
            md.disable("html_inline")
            assert "html_block" in md.get_active_rules()["block"]
            assert "html_inline" not in md.get_active_rules()["inline"]
            inner_output = md.render(HTML_SOURCE)
            assert "<div>raw html</div>" in inner_output  # block rule back on
            assert "&lt;b&gt;y&lt;/b&gt;" in md.render("<b>y</b>\n")  # inline HTML off

        # exiting the inner layer returns to the outer layer's view
        outer_active = md.get_active_rules()
        assert "html_block" not in outer_active["block"]
        assert "html_inline" in outer_active["inline"]
        assert "<p><div>raw html</div></p>" in md.render(HTML_SOURCE)

    # exiting the outermost layer reveals the untouched global rules
    assert md.get_active_rules() == global_rules
    assert "<div>raw html</div>" in md.render(HTML_SOURCE)


def test_nested_layer_exception_restores_outer_layer() -> None:
    md = MarkdownIt()

    with md.reset_rules(isolated=True):
        md.disable("html_block")
        with pytest.raises(ValueError, match="inner failure"), md.reset_rules():
            md.disable("html_inline")
            raise ValueError("inner failure")

        # the inner layer was popped by the exception; the outer layer is intact
        active = md.get_active_rules()
        assert "html_block" not in active["block"]
        assert "html_inline" in active["inline"]

    assert "html_block" in md.get_active_rules()["block"]


def test_plain_reset_rules_outside_isolation_keeps_global_behavior() -> None:
    md = MarkdownIt("zero")
    with md.reset_rules():
        md.disable("inline")
        assert md.get_active_rules() == {
            "block": ["paragraph"],
            "core": ["normalize", "block", "text_join"],
            "inline": ["text"],
            "inline2": ["balance_pairs", "fragments_join"],
        }
    assert md.get_active_rules() == {
        "block": ["paragraph"],
        "core": ["normalize", "block", "inline", "text_join"],
        "inline": ["text"],
        "inline2": ["balance_pairs", "fragments_join"],
    }


def test_custom_callback_keeps_same_md_and_registration_order() -> None:
    md = MarkdownIt()
    observations: list[tuple[bool, list[str]]] = []

    def recorder(state: StateCore) -> None:
        observations.append((state.md is md, list(state.md.get_active_rules()["core"])))

    # all callbacks are registered before any isolation block is entered
    md.core.ruler.push("test_isolation_recorder", recorder)
    core_order_before = md.core.ruler.get_all_rules()

    with md.reset_rules(isolated=True):
        md.disable("inline")
        md.parse("hello")

    assert observations
    for same_md, core_active in observations:
        assert same_md is True
        assert "inline" not in core_active
        assert "test_isolation_recorder" in core_active

    # rule order and callbacks are unchanged after the block
    assert md.core.ruler.get_all_rules() == core_order_before
    assert "inline" in md.get_active_rules()["core"]
    assert md.core.ruler.getRules("")[-1].__name__ == "recorder"


def test_concurrent_isolated_blocks_are_thread_local() -> None:
    md = MarkdownIt()
    barrier = threading.Barrier(3)
    outcomes: dict[str, str] = {}
    errors: list[BaseException] = []

    def worker(name: str, names: list[str], source: str) -> None:
        try:
            with md.reset_rules(isolated=True):
                md.disable(names)
                barrier.wait(timeout=5)
                outcomes[name] = md.render(source)
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(
            target=worker,
            args=("html", ["html_block", "html_inline"], HTML_SOURCE),
        ),
        threading.Thread(
            target=worker,
            args=("emphasis", ["emphasis"], "**bold**\n"),
        ),
        threading.Thread(
            target=worker,
            args=("heading", ["heading"], "# title\n"),
        ),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert not errors, errors
    assert all(not thread.is_alive() for thread in threads)

    assert HTML_ESCAPED in outcomes["html"]
    assert "<div>raw html</div>" not in outcomes["html"]
    assert "<strong>" not in outcomes["emphasis"]
    assert "**bold**" in outcomes["emphasis"]
    assert "<h1>" not in outcomes["heading"]
    assert "# title" in outcomes["heading"]

    # the global configuration is unaffected by every thread's layer
    assert "<div>raw html</div>" in md.render(HTML_SOURCE)
    assert "<strong>bold</strong>" in md.render("**bold**\n")
    assert "<h1>title</h1>" in md.render("# title\n")


def test_parse_while_another_thread_is_parked_in_callback() -> None:
    md = MarkdownIt()
    entered = threading.Event()
    release = threading.Event()
    gate = threading.Event()

    def blocking_callback(state: StateCore) -> None:
        # Park only the first invocation (thread A); later parsers run through.
        if not gate.is_set():
            gate.set()
            entered.set()
            release.wait(timeout=5)

    md.core.ruler.push("blocking_test_callback", blocking_callback)

    a_result: dict[str, str] = {}
    a_errors: list[BaseException] = []

    def run_thread_a() -> None:
        try:
            with md.reset_rules(isolated=True):
                md.disable("emphasis")
                a_result["output"] = md.render("**A**\n")
        except BaseException as exc:
            a_errors.append(exc)

    thread_a = threading.Thread(target=run_thread_a)
    thread_a.start()
    assert entered.wait(timeout=5), "parked callback was never entered"

    # the shared parser still serves a plain (non-isolated) parse ...
    global_output = md.render(HTML_SOURCE)
    assert "<div>raw html</div>" in global_output

    # ... and the calling thread can open its own isolation block ...
    with md.reset_rules(isolated=True):
        md.disable(["html_block", "html_inline"])
        isolated_output = md.render(HTML_SOURCE)
    assert HTML_ESCAPED in isolated_output

    # ... as can yet another thread.
    d_result: dict[str, str] = {}

    def run_thread_d() -> None:
        with md.reset_rules(isolated=True):
            md.disable("html_inline")
            d_result["output"] = md.render("<i>D</i>\n")

    thread_d = threading.Thread(target=run_thread_d)
    thread_d.start()
    thread_d.join(timeout=5)
    assert not thread_d.is_alive()
    assert "&lt;i&gt;D&lt;/i&gt;" in d_result["output"]

    release.set()
    thread_a.join(timeout=5)
    assert not thread_a.is_alive(), "thread A did not finish after release"
    assert not a_errors, a_errors
    assert "<strong>" not in a_result["output"]
    assert "**A**" in a_result["output"]


def test_global_rule_changes_do_not_perturb_open_layer() -> None:
    md = MarkdownIt()
    ready = threading.Event()
    finish = threading.Event()
    layer_outputs: dict[str, str] = {}

    def layer_thread() -> None:
        with md.reset_rules(isolated=True):
            md.disable(["html_block", "html_inline"])
            ready.set()
            assert finish.wait(timeout=5)
            # snapshot taken at entry: emphasis still enabled, HTML disabled
            layer_outputs["html"] = md.render(HTML_SOURCE)
            layer_outputs["emphasis"] = md.render("**layer**\n")

    thread = threading.Thread(target=layer_thread)
    thread.start()
    assert ready.wait(timeout=5)

    # a thread without an isolation block toggles the global rules
    md.disable("emphasis")
    global_output = md.render("**global**\n")
    assert "<strong>" not in global_output

    finish.set()
    thread.join(timeout=5)
    assert not thread.is_alive()

    # the already-open layer kept its own rule set ...
    assert HTML_ESCAPED in layer_outputs["html"]
    assert "<strong>layer</strong>" in layer_outputs["emphasis"]

    # ... and after the outermost layer exits the current thread sees the
    # latest global rules immediately
    assert "emphasis" not in md.get_active_rules()["inline"]
    assert "<strong>" not in md.render("**now**\n")


def test_different_instances_keep_separate_layers() -> None:
    md_one = MarkdownIt()
    md_two = MarkdownIt()

    with md_one.reset_rules(isolated=True):
        md_one.disable("emphasis")
        assert "<strong>" not in md_one.render("**x**\n")
        assert "<strong>x</strong>" in md_two.render("**x**\n")

    assert "<strong>x</strong>" in md_one.render("**x**\n")
    assert "<strong>x</strong>" in md_two.render("**x**\n")


def test_shared_parser_usage_example() -> None:
    """The documented pattern: shared md, per-thread temporary rule changes."""
    md = MarkdownIt()

    def render_without_raw_html(text: str) -> str:
        with md.reset_rules(isolated=True):
            md.disable(["html_block", "html_inline"])
            return cast(str, md.render(text))

    assert md.render(HTML_SOURCE) == "<div>raw html</div>\n"
    assert render_without_raw_html(HTML_SOURCE) == (
        "<p>&lt;div&gt;raw html&lt;/div&gt;</p>\n"
    )
    # the shared parser is restored for every other caller
    assert md.render(HTML_SOURCE) == "<div>raw html</div>\n"

    outputs: dict[int, str] = {}

    def worker(index: int) -> None:
        outputs[index] = render_without_raw_html(HTML_SOURCE)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert all(
        output == "<p>&lt;div&gt;raw html&lt;/div&gt;</p>\n"
        for output in outputs.values()
    )
    assert md.render(HTML_SOURCE) == "<div>raw html</div>\n"
