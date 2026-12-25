"""Broadcast channel authorization for the Karu starter application."""

from __future__ import annotations

from karu import Registrar


def register(registrar: Registrar) -> None:
    """Decide who may subscribe to each private or presence channel.

    Example: ``registrar.channel("private-orders.{id}", can_view_order)`` where
    ``can_view_order(requester: object, id: str) -> bool`` checks ``auth.user()``.
    """
    del registrar
