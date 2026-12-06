"""Two-phase review and publish workflow with versioned publish policies.

A document is first parsed into a :class:`PublishReview` under the policy
version that is current when the review starts. The reviewed token snapshot
is then rendered later by
:meth:`markdown_it.main.MarkdownIt.publish_review` without re-parsing.
Policy versions are monotonic: tightening the policy (or any other policy
change) invalidates every review captured under an older version, including
one whose rendering is already in flight.

The synchronization protocol lives on :class:`markdown_it.main.MarkdownIt`:
a single lock guards the policy version/switches and the per-review delivery
state. Rendering (and in particular the user supplied highlight callback)
runs outside that lock, so a blocked highlighter never blocks a policy
update.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .token import Token

if TYPE_CHECKING:
    from .main import MarkdownIt

#: The review has not been published and no publish call is rendering it.
STATE_AVAILABLE = "available"

#: A :meth:`markdown_it.main.MarkdownIt.publish_review` call has claimed the
#: review and is currently rendering it. Concurrent calls are rejected.
STATE_IN_FLIGHT = "in_flight"

#: The review has been delivered (HTML returned successfully once).
STATE_DELIVERED = "delivered"


class PublishReview:
    """A reviewed parse snapshot bound to one
    :class:`markdown_it.main.MarkdownIt` instance.

    Instances are created by
    :meth:`markdown_it.main.MarkdownIt.review_for_publish`; they are not
    intended to be constructed directly.

    :ivar revision: the publish-policy version active when the review call
        started.
    :ivar tokens: the token stream parsed under that version's policy. This
        list is an isolated copy owned by the caller: adding to or removing
        from it, or mutating any token (including nested ``children``
        tokens), cannot change the HTML produced by
        :meth:`markdown_it.main.MarkdownIt.publish_review`, which renders
        from a separate frozen snapshot retained privately by the review.
    """

    __slots__ = (
        "_frozen_tokens",
        "_highlight_enabled",
        "_html_enabled",
        "_owner",
        "_state",
        "revision",
        "tokens",
    )

    def __init__(
        self,
        owner: MarkdownIt,
        revision: int,
        *,
        html_enabled: bool,
        highlight_enabled: bool,
        tokens: list[Token],
        frozen_tokens: list[Token],
    ) -> None:
        self._owner = owner
        self.revision = revision
        self.tokens = tokens
        self._frozen_tokens = frozen_tokens
        self._html_enabled = html_enabled
        self._highlight_enabled = highlight_enabled
        self._state: str = STATE_AVAILABLE

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}(revision={self.revision}, "
            f"tokens={len(self.tokens)}, state={self._state!r})"
        )
