"""
class Ruler

Helper class, used by [[MarkdownIt#core]], [[MarkdownIt#block]] and
[[MarkdownIt#inline]] to manage sequences of functions (rules):

- keep rules in defined order
- assign the name to each rule
- enable/disable rules
- add/replace rules
- allow assign rules to additional named chains (in the same)
- caching lists of active rules

You will not need use this class directly until write plugins. For simple
rules control use [[MarkdownIt.disable]], [[MarkdownIt.enable]] and
[[MarkdownIt.use]].
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
import threading
from typing import TYPE_CHECKING, Generic, TypedDict, TypeVar, cast
import warnings

from .utils import EnvType

if TYPE_CHECKING:
    from markdown_it import MarkdownIt


class StateBase:
    # `src` is a plain attribute, not a property: rules read it on almost
    # every step, and a property call there costs ~5% of total parse time.
    src: str

    # Cache for the deprecated `srcCharCode`, as `(src, char_codes)`.
    # This is a class-level default, since subclasses do not call `__init__`.
    _src_char_code: tuple[str, tuple[int, ...]] | None = None

    def __init__(self, src: str, md: MarkdownIt, env: EnvType):
        self.src = src
        self.env = env
        self.md = md

    @property
    def srcCharCode(self) -> tuple[int, ...]:
        warnings.warn(
            "StateBase.srcCharCode is deprecated. Use StateBase.src instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        # rebuild the cache if `src` has been reassigned since it was built
        if self._src_char_code is None or self._src_char_code[0] is not self.src:
            self._src_char_code = (self.src, tuple(ord(c) for c in self.src))
        return self._src_char_code[1]


class RuleOptionsType(TypedDict, total=False):
    alt: list[str]


RuleFuncTv = TypeVar("RuleFuncTv")
"""A rule function, whose signature is dependent on the state type."""


@dataclass(slots=True)
class Rule(Generic[RuleFuncTv]):
    name: str
    enabled: bool
    fn: RuleFuncTv = field(repr=False)
    alt: list[str]


@dataclass(slots=True)
class _RuleLayer(Generic[RuleFuncTv]):
    """A thread-local view of which rules are enabled.

    Each layer stores one enabled flag per entry in the owning
    :class:`Ruler`'s rule list (in the same order) and its own compiled
    chain cache.  ``enable``/``disable``/``enableOnly`` while a layer is
    on top only mutate these flags, so the shared ``Rule.enabled`` state
    (and the shared cache) is left untouched.  Layers form a per-thread
    stack: a pushed layer inherits the flags visible in the layer below,
    and popping restores that view.
    """

    enabled: list[bool]
    cache: dict[str, list[RuleFuncTv]] | None = None


class Ruler(Generic[RuleFuncTv]):
    def __init__(self) -> None:
        # List of added rules.
        self.__rules__: list[Rule[RuleFuncTv]] = []
        # Cached rule chains.
        # First level - chain name, '' for default.
        # Second level - diginal anchor for fast filtering by charcodes.
        self.__cache__: dict[str, list[RuleFuncTv]] | None = None
        # Per-thread stacks of isolated rule layers.  Each thread that enters
        # ``MarkdownIt.reset_rules(isolated=True)`` (or a nested
        # ``reset_rules()`` inside one) gets its own stack here.
        self._thread_local = threading.local()

    def _layer_stack(self) -> list[_RuleLayer[RuleFuncTv]]:
        """Return the current thread's isolation stack, creating it lazily."""
        stack = cast(
            "list[_RuleLayer[RuleFuncTv]] | None",
            getattr(self._thread_local, "layers", None),
        )
        if stack is None:
            stack = []
            self._thread_local.layers = stack
        return stack

    def _current_layer(self) -> _RuleLayer[RuleFuncTv] | None:
        """Return the top isolation layer for the current thread, if any."""
        stack = cast(
            "list[_RuleLayer[RuleFuncTv]] | None",
            getattr(self._thread_local, "layers", None),
        )
        if not stack:
            return None
        return stack[-1]

    def _push_layer(self) -> None:
        """Push an isolation layer inheriting the currently visible flags."""
        stack = self._layer_stack()
        if stack:
            enabled = list(stack[-1].enabled)
        else:
            enabled = [rule.enabled for rule in self.__rules__]
        stack.append(_RuleLayer(enabled=enabled))

    def _pop_layer(self) -> None:
        """Pop the top isolation layer for the current thread."""
        self._layer_stack().pop()

    def _is_isolated(self) -> bool:
        """Whether the current thread has an active isolation layer."""
        return bool(getattr(self._thread_local, "layers", None))

    def __find__(self, name: str) -> int:
        """Find rule index by name"""
        for i, rule in enumerate(self.__rules__):
            if rule.name == name:
                return i
        return -1

    def _compile_cache(
        self, is_enabled: Callable[[int, Rule[RuleFuncTv]], bool]
    ) -> dict[str, list[RuleFuncTv]]:
        """Build chain lookup caches using the supplied enabled predicate."""
        chains = {""}
        # collect unique names
        for index, rule in enumerate(self.__rules__):
            if is_enabled(index, rule):
                for name in rule.alt:
                    chains.add(name)
        cache: dict[str, list[RuleFuncTv]] = {}
        for chain in chains:
            cache[chain] = []
            for index, rule in enumerate(self.__rules__):
                if not is_enabled(index, rule):
                    continue
                if chain and (chain not in rule.alt):
                    continue
                cache[chain].append(rule.fn)
        return cache

    def __compile__(self) -> None:
        """Build rules lookup cache"""
        self.__cache__ = self._compile_cache(lambda _index, rule: rule.enabled)

    def at(
        self, ruleName: str, fn: RuleFuncTv, options: RuleOptionsType | None = None
    ) -> None:
        """Replace rule by name with new function & options.

        :param ruleName: rule name to replace.
        :param fn: new rule function.
        :param options: new rule options (not mandatory).
        :raises: KeyError if name not found
        """
        index = self.__find__(ruleName)
        options = options or {}
        if index == -1:
            raise KeyError(f"Parser rule not found: {ruleName}")
        self.__rules__[index].fn = fn
        self.__rules__[index].alt = options.get("alt", [])
        self.__cache__ = None

    def before(
        self,
        beforeName: str,
        ruleName: str,
        fn: RuleFuncTv,
        options: RuleOptionsType | None = None,
    ) -> None:
        """Add new rule to chain before one with given name.

        :param beforeName: new rule will be added before this one.
        :param ruleName: new rule will be added before this one.
        :param fn: new rule function.
        :param options: new rule options (not mandatory).
        :raises: KeyError if name not found
        """
        index = self.__find__(beforeName)
        options = options or {}
        if index == -1:
            raise KeyError(f"Parser rule not found: {beforeName}")
        self.__rules__.insert(
            index, Rule[RuleFuncTv](ruleName, True, fn, options.get("alt", []))
        )
        self.__cache__ = None

    def after(
        self,
        afterName: str,
        ruleName: str,
        fn: RuleFuncTv,
        options: RuleOptionsType | None = None,
    ) -> None:
        """Add new rule to chain after one with given name.

        :param afterName: new rule will be added after this one.
        :param ruleName: new rule will be added after this one.
        :param fn: new rule function.
        :param options: new rule options (not mandatory).
        :raises: KeyError if name not found
        """
        index = self.__find__(afterName)
        options = options or {}
        if index == -1:
            raise KeyError(f"Parser rule not found: {afterName}")
        self.__rules__.insert(
            index + 1, Rule[RuleFuncTv](ruleName, True, fn, options.get("alt", []))
        )
        self.__cache__ = None

    def push(
        self, ruleName: str, fn: RuleFuncTv, options: RuleOptionsType | None = None
    ) -> None:
        """Push new rule to the end of chain.

        :param ruleName: new rule will be added to the end of chain.
        :param fn: new rule function.
        :param options: new rule options (not mandatory).

        """
        self.__rules__.append(
            Rule[RuleFuncTv](ruleName, True, fn, (options or {}).get("alt", []))
        )
        self.__cache__ = None

    def enable(
        self, names: str | Iterable[str], ignoreInvalid: bool = False
    ) -> list[str]:
        """Enable rules with given names.

        :param names: name or list of rule names to enable.
        :param ignoreInvalid: ignore errors when rule not found
        :raises: KeyError if name not found and not ignoreInvalid
            (the rules named before it are still enabled)
        :return: list of found rule names
        """
        if isinstance(names, str):
            names = [names]
        result: list[str] = []
        layer = self._current_layer()
        try:
            for name in names:
                idx = self.__find__(name)
                if (idx < 0) and ignoreInvalid:
                    continue
                if (idx < 0) and not ignoreInvalid:
                    raise KeyError(f"Rules manager: invalid rule name {name}")
                if layer is None:
                    self.__rules__[idx].enabled = True
                else:
                    layer.enabled[idx] = True
                result.append(name)
        finally:
            if layer is None:
                self.__cache__ = None
            else:
                layer.cache = None
        return result

    def enableOnly(
        self, names: str | Iterable[str], ignoreInvalid: bool = False
    ) -> list[str]:
        """Enable rules with given names, and disable everything else.

        :param names: name or list of rule names to enable.
        :param ignoreInvalid: ignore errors when rule not found
        :raises: KeyError if name not found and not ignoreInvalid
            (all rules are still disabled, and the rules named before it enabled)
        :return: list of found rule names
        """
        if isinstance(names, str):
            names = [names]
        layer = self._current_layer()
        if layer is None:
            for rule in self.__rules__:
                rule.enabled = False
        else:
            for index in range(len(layer.enabled)):
                layer.enabled[index] = False
        return self.enable(names, ignoreInvalid)

    def disable(
        self, names: str | Iterable[str], ignoreInvalid: bool = False
    ) -> list[str]:
        """Disable rules with given names.

        :param names: name or list of rule names to enable.
        :param ignoreInvalid: ignore errors when rule not found
        :raises: KeyError if name not found and not ignoreInvalid
            (the rules named before it are still disabled)
        :return: list of found rule names
        """
        if isinstance(names, str):
            names = [names]
        result = []
        layer = self._current_layer()
        try:
            for name in names:
                idx = self.__find__(name)
                if (idx < 0) and ignoreInvalid:
                    continue
                if (idx < 0) and not ignoreInvalid:
                    raise KeyError(f"Rules manager: invalid rule name {name}")
                if layer is None:
                    self.__rules__[idx].enabled = False
                else:
                    layer.enabled[idx] = False
                result.append(name)
        finally:
            if layer is None:
                self.__cache__ = None
            else:
                layer.cache = None
        return result

    def getRules(self, chainName: str = "") -> list[RuleFuncTv]:
        """Return array of active functions (rules) for given chain name.
        It analyzes rules configuration, compiles caches if not exists and returns result.

        Default chain name is `''` (empty string). It can't be skipped.
        That's done intentionally, to keep signature monomorphic for high speed.

        When the calling thread has an active isolation layer (see
        `MarkdownIt.reset_rules(isolated=True)`), the chain is compiled from
        that thread's layer flags and cached per layer; otherwise the shared
        ruler cache is used.
        """
        layer = self._current_layer()
        if layer is None:
            if self.__cache__ is None:
                self.__compile__()
                assert self.__cache__ is not None
            # Chain can be empty, if rules disabled. But we still have to return Array.
            return self.__cache__.get(chainName, []) or []

        cache = layer.cache
        if cache is None:
            cache = self._compile_cache(lambda index, _rule: layer.enabled[index])
            layer.cache = cache
        return cache.get(chainName, []) or []

    def get_all_rules(self) -> list[str]:
        """Return all available rule names."""
        return [r.name for r in self.__rules__]

    def get_active_rules(self) -> list[str]:
        """Return the active rule names in the current thread's rule view."""
        layer = self._current_layer()
        if layer is None:
            return [r.name for r in self.__rules__ if r.enabled]
        return [
            rule.name
            for index, rule in enumerate(self.__rules__)
            if layer.enabled[index]
        ]
