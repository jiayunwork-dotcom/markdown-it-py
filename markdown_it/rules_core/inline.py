from .. import section_references
from .state_core import StateCore


def inline(state: StateCore) -> None:
    """Parse inlines"""
    section_mode = bool(state.md.options.get("section_references", False))
    for token in state.tokens:
        if token.type == "inline":
            if token.children is None:
                token.children = []
            if section_mode:
                section_references.activate_section(state.env, token)
            state.md.inline.parse(token.content, state.md, state.env, token.children)
