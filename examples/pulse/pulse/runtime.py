"""Typed access to the running ``App`` (``karu.current_app`` is typed ``Any | None``)."""

from __future__ import annotations

from karu import ScopeError
from karu import current_app as _current_app
from karu.app import App

__all__ = ["current_app"]


def current_app() -> App:
    app = _current_app()
    if app is None:
        raise ScopeError("no running Karu app in this context")
    return app
