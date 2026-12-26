"""The public pages that answer a newsletter form or link."""

from __future__ import annotations

from karu import services_of
from karu.i18n import current_locale
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response

from karu_content.settings import Settings
from karu_content.site_chrome import builder_assets, forms_of, site_chrome


async def newsletter_context(request: Request, **extra: object) -> dict[str, object]:
    """Return what every newsletter page shows, with ``extra``."""
    settings = services_of(Settings)
    locale = (current_locale() or settings.default_locale).strip().lower()
    action = forms_of(settings.collections[0], lang=locale)
    chrome, types = await site_chrome(request, locale=locale, form_action=action)
    return {
        "brand": settings.brand_of(request.app),
        "collections": settings.collections,
        **chrome,
        **builder_assets(types),
        **extra,
    }


async def status_page(request: Request, heading: str, message: str, status: int = 200) -> Response:
    """Say what happened, with the way back to the site."""
    context = await newsletter_context(request, heading=heading, message=message)
    return view("content::public/newsletter_status", context, status=status)


async def dead_link(request: Request) -> Response:
    """Answer a confirm or unsubscribe link that is old, replaced or cut off."""
    return await status_page(
        request,
        _("This link no longer works"),
        _(
            "It may be old or incomplete. To subscribe, sign up again on the site. "
            "To unsubscribe, use the link in a newer email."
        ),
        status=403,
    )
