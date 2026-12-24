"""Scope-bound broadcasting helpers: socket id from X-Socket-ID, to_others(), broadcast()."""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import Generator, Sequence
from typing import Any

from karu._internal.scope import after_commit, current_tx, current_unit, require_app, require_unit
from karu.broadcast.channels import Channel
from karu.reverb import is_valid_socket_id
from karu.reverb.connection import SOCKET_ID_KEY

__all__ = [
    "SOCKET_ID_HEADER",
    "broadcast",
    "broadcast_on_app",
    "excluded_socket",
    "send",
    "socket_id",
    "to_others",
]

SOCKET_ID_HEADER = "X-Socket-ID"
_TO_OTHERS_KEY = "karu.broadcast.to_others"


def socket_id() -> str | None:
    """Return the current unit's socket id: the WebSocket being served or ``X-Socket-ID``.

    The header value is validated (``digits.digits``) and stashed on the UnitScope; an invalid
    or missing header yields None (nobody is excluded).
    """
    unit = current_unit()
    if unit is None:
        return None
    stashed = unit.get_extra(SOCKET_ID_KEY)
    if is_valid_socket_id(stashed):
        return stashed
    request = unit.request
    headers = getattr(request, "headers", None)
    value = headers.get(SOCKET_ID_HEADER) if headers is not None else None
    if is_valid_socket_id(value):
        unit.set_extra(SOCKET_ID_KEY, value)
        return value
    return None


@contextlib.contextmanager
def to_others() -> Generator[None]:
    """Exclude the current socket (``X-Socket-ID``) from every broadcast made in this block.

    Covers events dispatched with ``events.dispatch`` as well as ``broadcast()`` calls; the
    socket id is captured at dispatch time, so after-commit and queued broadcasts keep it.
    """
    unit = require_unit("karu.broadcast.to_others")
    previous = unit.get_extra(_TO_OTHERS_KEY)
    unit.set_extra(_TO_OTHERS_KEY, True)
    try:
        yield
    finally:
        unit.set_extra(_TO_OTHERS_KEY, previous)


def excluded_socket() -> str | None:
    """Return the socket id to exclude right now (inside ``to_others()``), else None."""
    unit = current_unit()
    if unit is None or not unit.get_extra(_TO_OTHERS_KEY):
        return None
    return socket_id()


async def broadcast_on_app(app: Any, event: Any, except_socket: str | None) -> None:
    """Broadcast event on app now, or after the active transaction commits."""
    if current_tx() is not None:

        async def _later() -> None:
            await app.broadcaster.event(event, except_socket=except_socket)

        result = after_commit(_later)
        if inspect.isawaitable(result):
            await result
        return
    await app.broadcaster.event(event, except_socket=except_socket)


async def broadcast(
    event: Any, *, to_others: bool = False, except_socket: str | None = None
) -> None:
    """Broadcast a BroadcastsOn event on the active App (after commit inside a transaction)."""
    app = require_app("karu.broadcast.broadcast")
    excluded = except_socket or (socket_id() if to_others else excluded_socket())
    await broadcast_on_app(app, event, excluded)


async def send(
    channels: Sequence[str | Channel] | str | Channel,
    event: str,
    data: Any = None,
    *,
    to_others: bool = False,
    except_socket: str | None = None,
) -> None:
    """Publish an ad-hoc message on the active App immediately."""
    app = require_app("karu.broadcast.send")
    excluded = except_socket or (socket_id() if to_others else excluded_socket())
    await app.broadcaster.publish(channels, event, data, except_socket=excluded)
