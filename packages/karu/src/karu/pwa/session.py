"""Which session the service worker asks about: the one that the app's own pages have."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from karu._internal.scope import current_unit
from karu.pwa.config import PWA
from karu.session.middleware import SESSION_MIDDLEWARE_KEY, EncryptCookies, StartSession

if TYPE_CHECKING:
    from karu.middleware.base import MiddlewareStacks
    from karu.routing.group import Route

__all__ = ["SESSION_PATH", "MountedPwa", "PageSession", "find_page_session"]

SESSION_PATH: Final = "/_karu/pwa/session"
_KINDS: Final = (EncryptCookies, StartSession)


@dataclass(frozen=True, slots=True)
class PageSession:
    """The ``StartSession`` of the app's pages, and what a route needs to have it too."""

    start: StartSession
    middleware: tuple[Any, ...]
    """What the global stack doesn't run already."""
    path: str
    """Where the worker asks. Below the path of the cookie, or browsers don't send it."""

    def is_of_this_request(self) -> bool:
        """Whether the active request has this session, and not one with another store."""
        unit = current_unit()
        used = unit.get_extra(SESSION_MIDDLEWARE_KEY) if unit is not None else None
        return isinstance(used, StartSession) and self.start.is_same_as(used)


@dataclass(frozen=True, slots=True)
class MountedPwa:
    """An app's ``PWA`` whose routes are in the router."""

    pwa: PWA
    session: PageSession | None = None


def _session_items(items: Iterable[Any]) -> tuple[Any, ...]:
    return tuple(item for item in items if isinstance(item, _KINDS))


def find_page_session(
    routes: Sequence[Route], stacks: MiddlewareStacks, session_config: Any
) -> PageSession | None:
    """Return the session of the first of ``routes`` that has one.

    Karu can't make one itself: with another store, or cookies that it reads in another way, it
    would take a signed-in visitor for a new one, and put a new session in place of theirs.
    """
    everywhere = _session_items(stacks.global_.items())
    of_routes = (
        _session_items((
            *stacks.for_name(route.route_stack).without(route.route_without),
            *route.group_middleware,
            *route.route_middleware,
        ))
        for route in routes
    )  # fmt: skip
    for own in ((), *of_routes):
        start = next((i for i in (*everywhere, *own) if isinstance(i, StartSession)), None)
        if start is not None:
            path = start.cookie_path(session_config).rstrip("/")
            return PageSession(start, own, path + SESSION_PATH)
    return None
