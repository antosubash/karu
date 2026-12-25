"""Addresses in the panel, which an app can put anywhere."""

from __future__ import annotations

from karu import require_app


def address(route: str, *params: object, **named: object) -> str:
    """Return the address of ``admin.<route>``, without the host."""
    return require_app("karu_admin").urls.route_path(f"admin.{route}", *params, **named)


def login_address() -> str:
    """Return where to send someone who isn't signed in."""
    return address("login")
