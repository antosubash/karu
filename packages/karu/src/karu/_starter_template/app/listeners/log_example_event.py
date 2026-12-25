"""An example listener; delete it once you have written your own."""

from __future__ import annotations

from karu import log

from app.events.example_event import ExampleEvent


async def log_example_event(event: ExampleEvent) -> None:
    """React to an :class:`ExampleEvent`."""
    log.info("Example event received", id=event.id)
