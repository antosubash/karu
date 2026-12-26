"""The site header and footer of ``karu-pages`` around the public content pages."""

from __future__ import annotations

from collections.abc import Callable, Set
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode

from karu import services_of
from karu.web import Request
from karu_pages.chrome import resolve_page_chrome
from karu_pages.renderer import posting_forms_to
from karu_pages.settings import Settings as PagesSettings

from karu_content.collections import Collection
from karu_content.settings import Settings
from karu_content.urls import address


def forms_of(collection: Collection, slug: str | None = None, **query: str) -> Callable[[str], str]:
    """Return where the forms of a public page post to: an entry's, or else its collection's."""

    def action(form_id: str) -> str:
        route = f"public.{collection.slug}.forms." + ("store" if slug else "index")
        named = {"form_id": form_id, **({"slug": slug} if slug else {})}
        path = address(route, **named)
        asked = {name: value for name, value in query.items() if value}
        return f"{path}?{urlencode(asked)}" if asked else path

    return action


async def site_chrome(
    request: Request, *, locale: str, form_action: Callable[[str], str] | None
) -> tuple[dict[str, Any], set[str]]:
    """Return the builder's header and footer in ``locale``, and the blocks they are made of."""
    page = SimpleNamespace(locale=locale)
    with posting_forms_to(form_action):
        header, footer, types, _summary = await resolve_page_chrome(page, current_path=request.path)
    return {"site_header": header, "site_footer": footer}, types


def builder_assets(types: Set[str]) -> dict[str, Any]:
    """Return what the layout loads for the builder blocks in ``types``."""
    stylesheets, scripts = services_of(PagesSettings).assets_for_types(set(types))
    return {
        "builder_styles": bool(types),
        "extra_stylesheets": stylesheets,
        "extra_scripts": scripts,
    }


def brand_of(request: Request) -> Any:  # noqa: ANN401 - karu.Brand
    """Return the brand of the public pages: the package's own, or else the app's."""
    return services_of(Settings).brand or request.app.brand
