"""Console commands for inspecting registered Karu event listeners."""

from __future__ import annotations

import click

from karu._internal.json import encode_json_str
from karu.console.command import ConsoleContext
from karu.event.dispatcher import ListenerRegistration

__all__ = ["EventListCommand"]


def _listener_label(reg: ListenerRegistration) -> str:
    if reg.name:
        return reg.name
    return (
        getattr(reg.handler, "__qualname__", None)
        or getattr(reg.handler, "__name__", None)
        or type(reg.handler).__name__
    )


class EventListCommand:
    """Print the registered event listeners table for the current application."""

    name = "event:list"
    with_startup_hooks = False
    description = "List all registered event listeners."
    params = (click.Option(["--json"], is_flag=True, help="Print JSON."),)

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("event:list requires an application instance.")
            return 1
        registrations = c.app.events.registrations()
        if c.params["json"]:
            items = [
                {
                    "event": reg.event_type.__qualname__,
                    "listener": _listener_label(reg),
                    "after_commit": bool(reg.after_commit),
                    "queued": bool(reg.queued),
                    "queue": reg.queue or "-",
                    "connection": reg.connection or "-",
                }
                for reg in registrations
            ]
            c.echo_raw(encode_json_str(items))
            return 0
        rows = [
            (
                reg.event_type.__qualname__,
                _listener_label(reg),
                "yes" if reg.after_commit else "no",
                "yes" if reg.queued else "no",
                reg.queue or "-",
            )
            for reg in registrations
        ]
        c.table(
            ("Event", "Listener", "After Commit", "Queued", "Queue"),
            rows,
            title="Registered Events",
            no_wrap_columns=("Event", "Listener", "After Commit", "Queued", "Queue"),
        )
        return 0
