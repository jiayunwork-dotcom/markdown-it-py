"""Section-isolated reference resolution (the ``section_references`` option).

When the ``section_references`` option is enabled, the document is split into
sections at every top-level second-level heading (``heading_open`` token with
an ``h2`` tag at level 0).  Reference link/image definitions are then only
visible to references used in the same section, so that Markdown files written
by several authors can be concatenated without their references leaking into
each other.

This module is an internal implementation detail; the public interface is the
``section_references`` option, the ``env["section_references"]`` review table
and :meth:`markdown_it.main.MarkdownIt.renderSection`.
"""

from __future__ import annotations

from bisect import bisect_right
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .ruler import StateBase
    from .rules_core.state_core import StateCore
    from .token import Token
    from .utils import EnvType

#: Public env key holding the per-section review table.
SECTIONS_KEY = "section_references"

# Internal env keys, only present while parsing (removed by ``cleanup``).
_DEFINITIONS_KEY = "_section_definitions"
_SECTION_MAPS_KEY = "_section_maps"
_ACTIVE_KEY = "_section_active_references"

# Shared "no references" mapping (never mutated: rules only read from it).
_EMPTY_REFS: dict[str, Any] = {}


def count_lines(src: str) -> int:
    """Return the number of lines in ``src``.

    Lines are zero-based, a line feed (including one from a CRLF pair, already
    normalized to ``\\n``) ends a line, and a trailing newline does not start
    a new line.
    """
    if not src:
        return 0
    newlines = src.count("\n")
    return newlines if src.endswith("\n") else newlines + 1


def prepare_sections(state: StateCore) -> None:
    """Compute sections and per-section reference maps after block parsing.

    Replaces ``env["section_references"]`` with the review table for this run
    and stores the internal lookup structures used while parsing inlines.
    """
    env = state.env
    line_count = count_lines(state.src)

    # A new section starts at the first line of every top-level h2 heading.
    starts = sorted(
        {
            token.map[0]
            for token in state.tokens
            if token.type == "heading_open"
            and token.tag == "h2"
            and token.level == 0
            and token.map is not None
        }
    )

    # Section line ranges, half-open, covering the whole document in order.
    # Lines before the first heading form a section of their own, and without
    # any heading the whole document (possibly empty) is a single section.
    ranges: list[tuple[int, int]] = []
    previous = 0
    for start in starts:
        if start > previous:
            ranges.append((previous, start))
        previous = start
    ranges.append((previous, line_count))

    # Distribute the collected definitions over the sections, in order of
    # appearance.  The first definition of a label within a section is the
    # one used to resolve references ("selected").
    definitions = env.get(_DEFINITIONS_KEY, ())
    sections: list[dict[str, Any]] = []
    maps: list[dict[str, Any]] = []
    index = 0
    for start, end in ranges:
        section_definitions: list[dict[str, Any]] = []
        reference_map: dict[str, Any] = {}
        while index < len(definitions) and definitions[index]["start"] < end:
            definition = definitions[index]
            index += 1
            selected = definition["label"] not in reference_map
            if selected:
                reference_map[definition["label"]] = {
                    "href": definition["href"],
                    "title": definition["title"],
                }
            section_definitions.append(
                {
                    "label": definition["label"],
                    "href": definition["href"],
                    "start": definition["start"],
                    "end": definition["end"],
                    "selected": selected,
                }
            )
        sections.append(
            {"start": start, "end": end, "definitions": section_definitions}
        )
        maps.append(reference_map)

    env[SECTIONS_KEY] = sections
    env[_SECTION_MAPS_KEY] = ([section["start"] for section in sections], maps)


def activate_section(env: EnvType, token: Token) -> None:
    """Select the reference map of the section containing ``token``.

    Called before an inline token's content is parsed, so that reference
    links and images only see definitions from their own section.
    """
    references = _EMPTY_REFS
    data = env.get(_SECTION_MAPS_KEY)
    if data is not None and token.map is not None:
        starts, maps = data
        index = bisect_right(starts, token.map[0]) - 1
        if 0 <= index < len(maps):
            references = maps[index]
    env[_ACTIVE_KEY] = references


def get_references(state: StateBase) -> dict[str, Any] | None:
    """Return the reference map that link/image rules should resolve against."""
    if state.md.options.get("section_references", False):
        return cast("dict[str, Any] | None", state.env.get(_ACTIVE_KEY))
    return cast("dict[str, Any] | None", state.env.get("references"))


def collect_definition(
    env: EnvType, label: str, href: str, title: str, start: int, end: int
) -> None:
    """Record a valid reference definition for later section assignment."""
    env.setdefault(_DEFINITIONS_KEY, []).append(
        {"label": label, "href": href, "title": title, "start": start, "end": end}
    )


def cleanup(env: EnvType) -> None:
    """Remove the internal keys, leaving only the public review table."""
    env.pop(_DEFINITIONS_KEY, None)
    env.pop(_SECTION_MAPS_KEY, None)
    env.pop(_ACTIVE_KEY, None)
