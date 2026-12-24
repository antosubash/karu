"""An example listener; delete it once you have written your own."""

from __future__ import annotations

from app.events.example import ExampleEvent
from karu import log


async def handle_example(event: ExampleEvent) -> None:
    """React to an :class:`ExampleEvent`."""
    log.info("Example event received", id=event.id)
