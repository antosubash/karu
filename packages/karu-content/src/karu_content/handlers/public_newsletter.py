"""Public newsletter subscription, double opt-in confirmation, and unsubscribe handlers."""

from __future__ import annotations

from functools import partial

from karu import services_of
from karu.db import NotFoundError
from karu.i18n import current_locale
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, abort

from karu_content.newsletter import (
    clean_address,
    comes_from_this_site,
    confirm_subscriber,
    subscribe,
    unsubscribe_subscriber,
)
from karu_content.settings import Settings
from karu_content.site_chrome import builder_assets, forms_of, site_chrome
from karu_content.urls import parse_positive_int64


async def _newsletter_context(request: Request, **extra: object) -> dict[str, object]:
    settings = services_of(Settings)
    locale = (current_locale() or settings.default_locale).strip().lower()
    action = forms_of(settings.collections[0], lang=locale)
    chrome, types = await site_chrome(request, locale=locale, form_action=action)
    return {
        "brand": services_of(Settings).brand_of(request.app),
        "collections": settings.collections,
        **chrome,
        **builder_assets(types),
        **extra,
    }


async def store(request: Request) -> Response:
    """Handle public newsletter signup with honeypot, origin check, and anti-enumeration."""
    settings = services_of(Settings)
    if not settings.enable_newsletter:
        raise NotFoundError(_("Newsletter is disabled."))
    if not comes_from_this_site(request):
        abort(403, _("Cross-site newsletter submissions are not allowed."))

    form = await request.form()
    honeypot = str(form.get("website") or "").strip()
    if honeypot:
        return view(
            "content::public/newsletter_status",
            await _newsletter_context(
                request,
                heading=_("Check your inbox"),
                message=_(
                    "If this address is not already subscribed, we sent a confirmation link."
                ),
            ),
        )

    raw_email = str(form.get("email") or "").strip()
    name = str(form.get("name") or "").strip()
    try:
        email = clean_address(raw_email)
    except ValueError:
        return view(
            "content::public/newsletter_status",
            await _newsletter_context(
                request,
                heading=_("Invalid email address"),
                message=_("Please enter a valid email address and try again."),
                is_error=True,
            ),
            status=422,
        )

    # In the background: the time and result of it depend on whether the address is subscribed.
    request.app.background(partial(subscribe, email, name))
    if settings.require_double_opt_in:
        heading = _("Check your inbox")
        message = _("If this address is not already subscribed, we sent a confirmation link.")
    else:
        heading = _("You're subscribed")
        message = _("Thanks for subscribing. You'll receive future updates in your inbox.")

    return view(
        "content::public/newsletter_status",
        await _newsletter_context(request, heading=heading, message=message),
    )


async def show(request: Request) -> Response:
    """Render the scanner-safe confirmation page (GET does not mutate state)."""
    parse_positive_int64(request, "subscriber", _("Subscriber not found."))
    return view(
        "content::public/newsletter_action",
        await _newsletter_context(
            request,
            heading=_("Confirm your subscription"),
            message=_("Click the button below to confirm your newsletter subscription."),
            action_url=request.full_url,
            button_label=_("Confirm subscription"),
        ),
    )


async def update(request: Request) -> Response:
    """Complete double opt-in confirmation via signed POST."""
    sub_id = parse_positive_int64(request, "subscriber", _("Subscriber not found."))
    token = request.query_params.get("token", "").strip()
    confirmed = await confirm_subscriber(sub_id, token)
    if confirmed is None:
        abort(403, _("This confirmation link is invalid or has already been replaced."))
    return view(
        "content::public/newsletter_status",
        await _newsletter_context(
            request,
            heading=_("You're subscribed"),
            message=_("Your email address has been confirmed."),
        ),
    )


async def edit(request: Request) -> Response:
    """Render the scanner-safe unsubscribe page (GET does not mutate state)."""
    parse_positive_int64(request, "subscriber", _("Subscriber not found."))
    return view(
        "content::public/newsletter_action",
        await _newsletter_context(
            request,
            heading=_("Unsubscribe from newsletter"),
            message=_("Click the button below to stop receiving newsletter emails."),
            action_url=request.full_url,
            button_label=_("Unsubscribe"),
        ),
    )


async def destroy(request: Request) -> Response:
    """Unsubscribe a subscriber via signed POST (including RFC 8058 one-click POST)."""
    sub_id = parse_positive_int64(request, "subscriber", _("Subscriber not found."))
    token = request.query_params.get("token", "").strip()
    unsubscribed = await unsubscribe_subscriber(sub_id, token)
    if unsubscribed is None:
        abort(403, _("This unsubscribe link is invalid or has expired."))
    return view(
        "content::public/newsletter_status",
        await _newsletter_context(
            request,
            heading=_("You've been unsubscribed"),
            message=_("You will no longer receive newsletter emails from us."),
        ),
    )
