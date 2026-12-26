"""How much one page may render."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from karu import require_app

from karu_pages.models import SyncedBlock

MAX_RENDERED_BLOCKS = 2_000
MAX_RENDERED_CHARS = 5_000_000
MAX_SECTION_LEVELS = 20
"""How deep synced sections can show each other."""


def _warn(event: str, detail: str) -> None:
    logger = require_app("karu_pages").logger
    try:
        logger.warning(event, detail=detail)
    except TypeError:  # a standard-library logger takes no keyword fields
        logger.warning("%s: %s", event, detail)


@dataclass(slots=True)
class RenderBudget:
    """What is left for the blocks of one page, header or footer."""

    blocks: int = MAX_RENDERED_BLOCKS
    chars: int = MAX_RENDERED_CHARS
    sections: dict[str, SyncedBlock | None] = field(default_factory=dict)
    """The synced sections read so far, by slug, so that each is read once."""
    reported: bool = False

    def start_block(self) -> bool:
        """Count one more block, and return whether there is room to render it."""
        self.blocks -= 1
        if self.blocks >= 0 and self.chars > 0:
            return True
        if not self.reported:
            self.reported = True
            _warn(
                "pages.too_much_to_render",
                "Some blocks of a page are left out: it shows too many of them, or they are "
                "too large. Look for synced sections that show other sections many times.",
            )
        return False


_BUDGET: ContextVar[RenderBudget | None] = ContextVar("karu_pages_render_budget", default=None)


@contextmanager
def render_budget() -> Generator[RenderBudget]:
    """Give the blocks rendered inside one budget, shared with the sections they show."""
    if (current := _BUDGET.get()) is not None:
        yield current
        return
    budget = RenderBudget()
    token = _BUDGET.set(budget)
    try:
        yield budget
    finally:
        _BUDGET.reset(token)
