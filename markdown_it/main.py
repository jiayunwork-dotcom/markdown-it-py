from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Mapping, MutableMapping
from contextlib import contextmanager
import copy
import threading
from typing import Any, Literal, cast, overload

from . import helpers, presets, section_references
from .common import normalize_url, utils
from .parser_block import ParserBlock
from .parser_core import ParserCore
from .parser_inline import ParserInline
from .publish import (
    STATE_AVAILABLE,
    STATE_DELIVERED,
    STATE_IN_FLIGHT,
    PublishReview,
)
from .renderer import RendererHTML, RendererProtocol
from .rules_core.state_core import StateCore
from .token import Token
from .utils import EnvType, OptionsDict, OptionsType, PresetType

try:
    import linkify_it
except ModuleNotFoundError:
    linkify_it = None


_PRESETS: dict[str, PresetType] = {
    "default": presets.default.make(),
    "js-default": presets.js_default.make(),
    "zero": presets.zero.make(),
    "commonmark": presets.commonmark.make(),
    "gfm-like": presets.gfm_like.make(),
    "gfm-like2": presets.gfm_like2.make(),
}


class MarkdownIt:
    def __init__(
        self,
        config: str | PresetType = "commonmark",
        options_update: Mapping[str, Any] | None = None,
        *,
        renderer_cls: Callable[[MarkdownIt], RendererProtocol] = RendererHTML,
    ):
        """Main parser class

        :param config: name of configuration to load or a pre-defined dictionary
        :param options_update: dictionary that will be merged into ``config["options"]``
        :param renderer_cls: the class to load as the renderer:
            ``self.renderer = renderer_cls(self)
        """
        # add modules
        self.utils = utils
        self.helpers = helpers

        # initialise classes
        self.inline = ParserInline()
        self.block = ParserBlock()
        self.core = ParserCore()
        self.renderer = renderer_cls(self)
        self.linkify = linkify_it.LinkifyIt() if linkify_it else None

        # set the configuration
        if options_update and not isinstance(options_update, Mapping):
            # catch signature change where renderer_cls was not used as a key-word
            raise TypeError(
                f"options_update should be a mapping: {options_update}"
                "\n(Perhaps you intended this to be the renderer_cls?)"
            )
        self.configure(config, options_update=options_update)

        # Versioned publish policy and the review/publish workflow.
        # The lock guards the policy version and switches together with the
        # per-review delivery state. It is never held while rendering, so a
        # blocked highlight callback cannot delay a policy update.
        self._publish_lock = threading.Lock()
        # The initial policy is version 0 with raw HTML and highlighting off,
        # independently of the parser preset's own ``html`` option.
        self._publish_revision = 0
        self._publish_html = False
        self._publish_highlight = False

    def __repr__(self) -> str:
        return f"{self.__class__.__module__}.{self.__class__.__name__}()"

    @overload
    def __getitem__(self, name: Literal["inline"]) -> ParserInline: ...

    @overload
    def __getitem__(self, name: Literal["block"]) -> ParserBlock: ...

    @overload
    def __getitem__(self, name: Literal["core"]) -> ParserCore: ...

    @overload
    def __getitem__(self, name: Literal["renderer"]) -> RendererProtocol: ...

    @overload
    def __getitem__(self, name: str) -> Any: ...

    def __getitem__(self, name: str) -> Any:
        return {
            "inline": self.inline,
            "block": self.block,
            "core": self.core,
            "renderer": self.renderer,
        }[name]

    def set(self, options: OptionsType) -> None:
        """Set parser options (in the same format as in constructor).
        Probably, you will never need it, but you can change options after constructor call.

        __Note:__ To achieve the best possible performance, don't modify a
        `markdown-it` instance options on the fly. If you need multiple configurations
        it's best to create multiple instances and initialize each with separate config.
        """
        self.options = OptionsDict(options)

    def configure(
        self, presets: str | PresetType, options_update: Mapping[str, Any] | None = None
    ) -> MarkdownIt:
        """Batch load of all options and component settings.
        This is an internal method, and you probably will not need it.
        But if you will - see available presets and data structure
        [here](https://github.com/markdown-it/markdown-it/tree/master/lib/presets)

        We strongly recommend to use presets instead of direct config loads.
        That will give better compatibility with next versions.
        """
        if isinstance(presets, str):
            if presets not in _PRESETS:
                raise KeyError(f"Wrong `markdown-it` preset '{presets}', check name")
            config = _PRESETS[presets]
        else:
            config = presets

        if not config:
            raise ValueError("Wrong `markdown-it` config, can't be empty")

        options = config.get("options", {}) or {}
        if options_update:
            options = {**options, **options_update}  # type: ignore

        self.set(options)

        if "components" in config:
            for name, component in config["components"].items():
                rules = component.get("rules", None)
                if rules:
                    self[name].ruler.enableOnly(rules)
                rules2 = component.get("rules2", None)
                if rules2:
                    self[name].ruler2.enableOnly(rules2)

        return self

    def get_all_rules(self) -> dict[str, list[str]]:
        """Return the names of all active rules."""
        rules = {
            chain: self[chain].ruler.get_all_rules()
            for chain in ["core", "block", "inline"]
        }
        rules["inline2"] = self.inline.ruler2.get_all_rules()
        return rules

    def get_active_rules(self) -> dict[str, list[str]]:
        """Return the names of all active rules."""
        rules = {
            chain: self[chain].ruler.get_active_rules()
            for chain in ["core", "block", "inline"]
        }
        rules["inline2"] = self.inline.ruler2.get_active_rules()
        return rules

    def enable(
        self, names: str | Iterable[str], ignoreInvalid: bool = False
    ) -> MarkdownIt:
        """Enable list of rules. (chainable)

        :param names: rule name or iterable of rule names to enable.
        :param ignoreInvalid: set `true` to ignore errors when rule not found.

        It will automatically find appropriate components,
        containing rules with given names. If rule not found, and `ignoreInvalid`
        not set - throws exception.

        Example::

            md = MarkdownIt().enable(['sub', 'sup']).disable('smartquotes')

        """
        result = []

        names = [names] if isinstance(names, str) else list(names)

        for chain in ["core", "block", "inline"]:
            result.extend(self[chain].ruler.enable(names, True))
        result.extend(self.inline.ruler2.enable(names, True))

        missed = [name for name in names if name not in result]
        if missed and not ignoreInvalid:
            raise ValueError(f"MarkdownIt. Failed to enable unknown rule(s): {missed}")

        return self

    def disable(
        self, names: str | Iterable[str], ignoreInvalid: bool = False
    ) -> MarkdownIt:
        """The same as [[MarkdownIt.enable]], but turn specified rules off. (chainable)

        :param names: rule name or iterable of rule names to disable.
        :param ignoreInvalid: set `true` to ignore errors when rule not found.

        """
        result = []

        names = [names] if isinstance(names, str) else list(names)

        for chain in ["core", "block", "inline"]:
            result.extend(self[chain].ruler.disable(names, True))
        result.extend(self.inline.ruler2.disable(names, True))

        missed = [name for name in names if name not in result]
        if missed and not ignoreInvalid:
            raise ValueError(f"MarkdownIt. Failed to disable unknown rule(s): {missed}")
        return self

    @contextmanager
    def reset_rules(self) -> Generator[None, None, None]:
        """A context manager, that will reset the current enabled rules on exit."""
        chain_rules = self.get_active_rules()
        yield
        for chain, rules in chain_rules.items():
            if chain != "inline2":
                self[chain].ruler.enableOnly(rules)
        self.inline.ruler2.enableOnly(chain_rules["inline2"])

    def add_render_rule(
        self, name: str, function: Callable[..., Any], fmt: str = "html"
    ) -> None:
        """Add a rule for rendering a particular Token type.

        Only applied when ``renderer.__output__ == fmt``

        :param name: must equal the ``type`` of the token(s) this should render
            (e.g. ``"heading_open"``, ``"fence"``); it is not an arbitrary label.
            If it does not match any token type actually produced by the active
            rules, ``function`` will silently never be called.
        """
        if self.renderer.__output__ == fmt:
            self.renderer.rules[name] = function.__get__(self.renderer)  # type: ignore

    def use(
        self, plugin: Callable[..., None], *params: Any, **options: Any
    ) -> MarkdownIt:
        """Load specified plugin with given params into current parser instance. (chainable)

        It's just a sugar to call `plugin(md, params)` with curring.

        Example::

            def func(tokens, idx):
                tokens[idx].content = tokens[idx].content.replace('foo', 'bar')
            md = MarkdownIt().use(plugin, 'foo_replace', 'text', func)

        """
        plugin(self, *params, **options)
        return self

    def parse(self, src: str, env: EnvType | None = None) -> list[Token]:
        """Parse the source string to a token stream

        :param src: source string
        :param env: environment sandbox

        Parse input string and return list of block tokens (special token type
        "inline" will contain list of inline tokens).

        `env` is used to pass data between "distributed" rules and return additional
        metadata like reference info, needed for the renderer. It also can be used to
        inject data in specific cases. Usually, you will be ok to pass `{}`,
        and then pass updated object to renderer.
        """
        env = {} if env is None else env
        if not isinstance(env, MutableMapping):
            raise TypeError(f"Input data should be a MutableMapping, not {type(env)}")
        if not isinstance(src, str):
            raise TypeError(f"Input data should be a string, not {type(src)}")
        state = StateCore(src, self, env)
        if self.options.get("section_references", False):
            section_references.cleanup(env)
            try:
                self.core.process(state)
                if section_references.SECTIONS_KEY not in env:
                    # e.g. if the core "block" rule was disabled or replaced
                    section_references.prepare_sections(state)
            finally:
                section_references.cleanup(env)
        else:
            self.core.process(state)
        return state.tokens

    def render(self, src: str, env: EnvType | None = None) -> Any:
        """Render markdown string into html. It does all magic for you :).

        :param src: source string
        :param env: environment sandbox
        :returns: The output of the loaded renderer

        `env` can be used to inject additional metadata (`{}` by default).
        But you will not need it with high probability. See also comment
        in [[MarkdownIt.parse]].
        """
        env = {} if env is None else env
        return self.renderer.render(self.parse(src, env), self.options, env)

    def renderSection(self, src: str, start: int, env: EnvType | None = None) -> Any:
        """Render a single section of the source string to the output format.

        :param src: source string
        :param start: zero-based number of the first line of the section
        :param env: environment sandbox
        :returns: The output of the loaded renderer, for the tokens of the
            section starting at line ``start``

        Requires the ``section_references`` option to be enabled. The document
        is parsed in full (exactly as with [[MarkdownIt.render]], so token line
        numbers and reference resolution are unaffected), and ``env`` receives
        the whole-document review table under ``env["section_references"]``,
        but only the HTML of the requested section is produced. This allows a
        document to be reviewed section by section and then published one
        section at a time::

            md = MarkdownIt("commonmark", {"section_references": True})
            env = {}
            md.parse(text, env)  # review env["section_references"]
            html = md.renderSection(text, env["section_references"][0]["start"], env)

        :raises ValueError: if the ``section_references`` option is not
            enabled, if ``start`` is a boolean or not an integer, or if no
            section starts at line ``start`` (``env`` is left unchanged).
        """
        if not self.options.get("section_references", False):
            raise ValueError("renderSection requires the 'section_references' option")
        if isinstance(start, bool) or not isinstance(start, int):
            raise ValueError(f"start should be an integer line number, not {start!r}")
        env = {} if env is None else env
        if not isinstance(env, MutableMapping):
            raise TypeError(f"Input data should be a MutableMapping, not {type(env)}")
        if not isinstance(src, str):
            raise TypeError(f"Input data should be a string, not {type(src)}")
        # Parse with a scratch env, so that a failed lookup leaves `env`
        # untouched, then publish the whole-document review table to `env`.
        parse_env: EnvType = {}
        tokens = self.parse(src, parse_env)
        sections = parse_env.get(section_references.SECTIONS_KEY) or []
        section = next((s for s in sections if s["start"] == start), None)
        if section is None:
            raise ValueError(f"No section starts at line {start}")
        env.update(parse_env)
        # Keep the tokens of the requested section. Closing tokens carry no
        # line map, so they inherit the position of the last mapped token
        # (a top-level block never spans a section boundary).
        section_tokens: list[Token] = []
        line: int | None = None
        for token in tokens:
            if token.map is not None:
                line = token.map[0]
            if line is not None and section["start"] <= line < section["end"]:
                section_tokens.append(token)
        return self.renderer.render(section_tokens, self.options, env)

    def set_publish_policy(self, expected: int, *, html: bool, highlight: bool) -> int:
        """Replace the publish policy and advance its version.

        The policy starts at version ``0`` with both raw HTML (block and
        inline) and the highlight callback disabled. Each successful call
        increments the version by one and returns the new version, even if
        both switches keep their previous values.

        :param expected: the policy version the caller expects to be
            current. It must equal the current version and must be a
            non-boolean integer (``bool`` is rejected even though it is an
            ``int`` subclass).
        :param html: whether ``review_for_publish`` parses block-level and
            inline raw HTML, using the same rules as the instance's ``html``
            option.
        :param highlight: whether ``publish_review`` uses the instance
            configured highlight callback. When ``False``, fenced code is
            escaped with the library's default rules and the callback is not
            called.
        :return: the new policy version.
        :raises ValueError: if an argument has the wrong type or ``expected``
            is not the current version. The policy (version and switches) is
            left unchanged.
        """
        if isinstance(expected, bool) or not isinstance(expected, int):
            raise ValueError(
                "set_publish_policy: 'expected' must be a non-boolean integer "
                f"version, got {expected!r}"
            )
        if not isinstance(html, bool) or not isinstance(highlight, bool):
            raise ValueError(
                "set_publish_policy: 'html' and 'highlight' must be booleans, "
                f"got html={html!r}, highlight={highlight!r}"
            )

        with self._publish_lock:
            if expected != self._publish_revision:
                raise ValueError(
                    "set_publish_policy: expected policy version "
                    f"{expected} does not match the current version "
                    f"{self._publish_revision}"
                )
            self._publish_html = html
            self._publish_highlight = highlight
            self._publish_revision += 1
            return self._publish_revision

    def review_for_publish(self, src: str) -> PublishReview:
        """Parse ``src`` into a review snapshot under the current policy.

        ``review.revision`` is the policy version active when the call
        starts, and ``review.tokens`` is the token list parsed under that
        version's policy: block-level and inline raw HTML are parsed
        according to that version's ``html`` switch through the very same
        rules as the instance's ``html`` option. The highlight switch only
        affects rendering and therefore does not change the tokens.

        The returned token list is an isolated copy: mutating the list or
        any token in it, including nested child tokens, cannot change the
        HTML later produced by
        :meth:`markdown_it.main.MarkdownIt.publish_review`.

        :param src: the Markdown source to review.
        :return: a :class:`~markdown_it.publish.PublishReview` bound to this
            instance and policy revision.
        :raises TypeError: if ``src`` is not a string.
        """
        if not isinstance(src, str):
            raise TypeError(f"Input data should be a string, not {type(src)}")

        # Capture a consistent snapshot of the policy at call start.
        with self._publish_lock:
            revision = self._publish_revision
            html_enabled = self._publish_html
            highlight_enabled = self._publish_highlight

        # Parse through a shallow copy that carries an options view with the
        # policy's html switch. The instance's own options are never mutated,
        # so parse/render/renderSection keep running with the original
        # configuration. Rules, rulers, plugins and the renderer are shared.
        reviewer = copy.copy(self)
        policy_options = OptionsDict(cast(OptionsType, dict(self.options)))
        policy_options["html"] = html_enabled
        reviewer.options = policy_options
        parsed_tokens = reviewer.parse(src)

        # The public list is a copy the caller may freely mutate; the pristine
        # parse tree is retained privately as the source of publication.
        return PublishReview(
            owner=self,
            revision=revision,
            html_enabled=html_enabled,
            highlight_enabled=highlight_enabled,
            tokens=copy.deepcopy(parsed_tokens),
            frozen_tokens=parsed_tokens,
        )

    def publish_review(self, review: PublishReview) -> Any:
        """Render a reviewed snapshot to HTML without re-parsing it.

        The tokens captured by :meth:`review_for_publish` are rendered as
        reviewed. When the review's policy had highlighting enabled, the
        highlight callback currently configured on this instance is used;
        otherwise the library's default escaping rules are used for fenced
        code and the callback is skipped.

        A review can only be published by the instance that created it, at
        most once, and only while its policy revision is current. The
        revision is re-checked when rendering completes as well as when the
        call starts, so a policy update that lands while rendering (for
        example inside a blocking highlight callback) invalidates the review
        even if rendering finished normally. Concurrent calls with the same
        review have exactly one winner that receives the HTML.

        If the highlight callback raises, the exception is propagated
        unchanged; the policy is not modified and the review is not marked
        delivered, so the call can be retried.

        :param review: a :class:`~markdown_it.publish.PublishReview`
            returned by this instance.
        :return: the rendered output of the loaded HTML renderer (a string
            for the default :class:`~markdown_it.renderer.RendererHTML`).
        :raises TypeError: if ``review`` is not a :class:`PublishReview`.
        :raises ValueError: if the review belongs to another instance, has
            already been delivered, is currently being published, or its
            policy revision is expired.
        """
        if not isinstance(review, PublishReview):
            raise TypeError(
                "publish_review expects a PublishReview returned by "
                "MarkdownIt.review_for_publish"
            )

        with self._publish_lock:
            if review._owner is not self:
                raise ValueError(
                    "publish_review: this review was created by a different "
                    "MarkdownIt instance"
                )
            if review._state == STATE_DELIVERED:
                raise ValueError(
                    "publish_review: this review has already been delivered"
                )
            if review._state == STATE_IN_FLIGHT:
                raise ValueError(
                    "publish_review: this review is already being published"
                )
            if review.revision != self._publish_revision:
                raise ValueError(
                    f"publish_review: review revision {review.revision} is "
                    f"expired; current publish policy version is "
                    f"{self._publish_revision}"
                )
            review._state = STATE_IN_FLIGHT

        # Render a fresh deep copy of the frozen snapshot on every attempt:
        # this keeps caller mutations of review.tokens out and also isolates
        # the render itself (some render rules, e.g. the image rule, fill in
        # token attributes) from retries.
        try:
            render_tokens = copy.deepcopy(review._frozen_tokens)

            # Render options follow the instance configuration at publish time;
            # only the policy-gated switches are overridden.
            render_options = OptionsDict(cast(OptionsType, dict(self.options)))
            render_options["html"] = review._html_enabled
            if review._highlight_enabled:
                render_options["highlight"] = self.options["highlight"]
            else:
                render_options["highlight"] = None

            html = self.renderer.render(render_tokens, render_options, {})
        except Exception:
            # Release the claim so the undelivered review can be retried;
            # the original exception is propagated unchanged.
            with self._publish_lock:
                if review._state == STATE_IN_FLIGHT:
                    review._state = STATE_AVAILABLE
            raise

        with self._publish_lock:
            if review._state != STATE_IN_FLIGHT:
                raise ValueError(
                    "publish_review: inconsistent delivery state for review "
                    f"revision {review.revision}"
                )
            if review.revision != self._publish_revision:
                # Linearization point: the policy update acquired the lock
                # first, so this review is stale despite rendering finishing.
                review._state = STATE_AVAILABLE
                raise ValueError(
                    "publish_review: the publish policy changed while the "
                    f"review was being rendered (review revision "
                    f"{review.revision}, current version "
                    f"{self._publish_revision}); re-review required"
                )
            review._state = STATE_DELIVERED

        return html

    def parseInline(self, src: str, env: EnvType | None = None) -> list[Token]:
        """The same as [[MarkdownIt.parse]] but skip all block rules.

        :param src: source string
        :param env: environment sandbox

        It returns the
        block tokens list with the single `inline` element, containing parsed inline
        tokens in `children` property. Also updates `env` object.
        """
        env = {} if env is None else env
        if not isinstance(env, MutableMapping):
            raise TypeError(f"Input data should be an MutableMapping, not {type(env)}")
        if not isinstance(src, str):
            raise TypeError(f"Input data should be a string, not {type(src)}")
        state = StateCore(src, self, env)
        state.inlineMode = True
        if self.options.get("section_references", False):
            section_references.cleanup(env)
            try:
                self.core.process(state)
            finally:
                section_references.cleanup(env)
        else:
            self.core.process(state)
        return state.tokens

    def renderInline(self, src: str, env: EnvType | None = None) -> Any:
        """Similar to [[MarkdownIt.render]] but for single paragraph content.

        :param src: source string
        :param env: environment sandbox

        Similar to [[MarkdownIt.render]] but for single paragraph content. Result
        will NOT be wrapped into `<p>` tags.
        """
        env = {} if env is None else env
        return self.renderer.render(self.parseInline(src, env), self.options, env)

    # link methods

    def validateLink(self, url: str) -> bool:
        """Validate if the URL link is allowed in output.

        This validator can prohibit more than really needed to prevent XSS.
        It's a tradeoff to keep code simple and to be secure by default.

        Note: the url should be normalized at this point, and existing entities decoded.
        """
        return normalize_url.validateLink(url)

    def normalizeLink(self, url: str) -> str:
        """Normalize destination URLs in links

        ::

            [label]:   destination   'title'
                    ^^^^^^^^^^^
        """
        return normalize_url.normalizeLink(url)

    def normalizeLinkText(self, link: str) -> str:
        """Normalize autolink content

        ::

            <destination>
            ~~~~~~~~~~~
        """
        return normalize_url.normalizeLinkText(link)
