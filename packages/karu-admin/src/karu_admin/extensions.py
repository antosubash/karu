"""Pages that other packages, and apps, add to the panel."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from karu.auth import Ability
from karu.routing import Router, compile_router
from karu.web import Response
from sqlalchemy.orm import InstrumentedAttribute

from karu_admin.pages import render
from karu_admin.rules import Rule, ability
from karu_admin.settings import AddedPages
from karu_admin.tenant_names import TenantName, tenant_names_of

__all__ = ["AdminPages", "checked_pages", "names_from", "page", "page_routes"]

# What the panel's own pages have in their addresses or route names.
_TAKEN = frozenset(
    {
        "audit",
        "cache",
        "caches",
        "changes",
        "dashboard",
        "data",
        "deletions",
        "features",
        "history",
        "jobs",
        "login",
        "logout",
        "not_found",
        "records",
        "schedule",
        "settings",
        "setup",
        "workflows",
    }
)
_NAME = re.compile(r"[a-z][a-z0-9]*([-_][a-z0-9]+)*")
_NAME_LENGTH = 100  # the history stores it


@dataclass(frozen=True, slots=True)
class AdminPages:
    """Pages of your own in the panel: ``AdminPackage(pages=(AdminPages(...),))``.

    They are under ``/admin/<name>`` and have route names that start with ``admin.<name>.``.
    Everything of the panel runs before them, such as the sign-in and the CSRF check.
    """

    name: str
    """A short name for addresses, such as ``teams``."""

    label: str
    """What the menu calls them. Mark it with ``gettext_noop()`` to translate it."""

    routes: Callable[[Router], object]
    """Registers the pages, with paths relative to ``/admin/<name>``. The menu links to ``/``."""

    can_view: Rule | Ability[Any] | None = None
    """Who may use them, out of those who may use the panel. By default whom ``can_operate``
    lets in. It is asked on every request."""

    tenant_names: Mapping[type[Any], InstrumentedAttribute[Any]] = field(
        default_factory=dict[type[Any], InstrumentedAttribute[Any]]
    )
    """What names the tenants of a kind: ``{TeamOwned: Team.name}``.

    Keys are subclasses of ``orm.TenantOwned``, and a value is a text column of the model of the
    tenant, whose key the tenant's column holds. The panel then shows the name where records of a
    ``Resource`` have that key, and offers a list of them in forms, to those who may use these
    pages. A ``Resource`` for the model of the tenant wins over this.
    """


def checked_pages(
    pages: Iterable[AdminPages], can_operate: Ability[Any]
) -> Mapping[str, AddedPages]:
    """Check the pages and return them by name. A mistake raises a ``ValueError``."""
    found: dict[str, AddedPages] = {}
    for one in pages:
        if not _NAME.fullmatch(one.name) or len(one.name) > _NAME_LENGTH:
            raise ValueError(
                f"AdminPages(name={one.name!r}) isn't a name for an address: use lowercase "
                "letters, digits, '-' and '_', start with a letter, and don't double '-' or "
                "'_' or end with one."
            )
        if one.name in _TAKEN:
            raise ValueError(f"AdminPages(name={one.name!r}) is taken by the panel: use another.")
        if one.name in found:
            raise ValueError(f"Two AdminPages are called {one.name!r}: give one another name=.")
        if not one.label:
            raise ValueError(f"AdminPages(name={one.name!r}) needs a label= for the menu.")
        rule = can_operate if one.can_view is None else ability(one.can_view)
        found[one.name] = AddedPages(one.label, rule)
    return found


def names_from(
    pages: Iterable[AdminPages], added: Mapping[str, AddedPages]
) -> Mapping[type[Any], TenantName]:
    """Return how to name tenants, as the checked pages say."""
    return tenant_names_of(
        (one.tenant_names, added[one.name].can_view, f"AdminPages(name={one.name!r})")
        for one in pages
    )


def page_routes(router: Router, pages: AdminPages, guard: object, address: str) -> None:
    """Register the pages behind ``guard``, and refuse a route that would get around it.

    ``router`` is the group of the panel's private pages, whose address for these pages is
    ``address``.
    """
    before = len(router.routes)
    stack = router.routes[before - 1].route_stack  # the panel's own
    router.middleware(guard).prefix(pages.name).name(f"{pages.name}.").group(pages.routes)
    added = router.routes[before:]
    for route in added:
        where = f"AdminPages(name={pages.name!r}): the route {route.uri!r}"
        if route.route_without or route.route_stack != stack or route.is_shareable:
            raise ValueError(
                f"{where} can't use without(), stack() or shareable(), which would get around "
                "what protects the panel."
            )
        if "WEBSOCKET" in route.methods:
            raise ValueError(f"{where} can't be a WebSocket.")
    if compile_router(added, health_path=None).match("GET", address).kind != "match":
        raise ValueError(
            f"AdminPages(name={pages.name!r}) needs a page at '/', which the menu links to."
        )


async def page(
    template: str, data: Mapping[str, Any] | None = None, *, status: int = 200
) -> Response:
    """Render a template of yours inside the panel, with its menu.

    The template extends ``admin::layout`` and fills the blocks ``title`` and ``content``. The
    panel's own values win over ones in ``data`` with the same name, such as ``menu``.
    """
    return await render(template, data or {}, status=status)
