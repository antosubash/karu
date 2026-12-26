"""Public handler accepting submissions from built-in ``form`` blocks."""

from __future__ import annotations

import unicodedata
from urllib.parse import quote, urlencode

from karu.db import NotFoundError
from karu.i18n import current_locale
from karu.i18n import gettext as _
from karu.web import ForbiddenError, Request, Response, redirect

from karu_pages.blocks import is_valid_locale, normalize_locale
from karu_pages.chrome import resolve_page_chrome_blocks
from karu_pages.forms import (
    FormState,
    comes_from_this_site,
    find_form_block,
    in_language,
    showing,
    submit_form_block,
)
from karu_pages.models import Page
from karu_pages.renderer import find_page, render_page_response
from karu_pages.urls import page_public_url


async def store(request: Request) -> Response:
    """Validate and record a submission from a published page's ``form`` block."""
    # Before anything else, so that another website can't use up a visitor's attempts.
    if not comes_from_this_site(request):
        raise ForbiddenError(_("This form can only be sent from its own website."))

    slug = unicodedata.normalize("NFC", request.path_value("slug"))
    form_id = request.path_value("form_id")
    raw_locale = request.query_params.get("locale", "").strip()
    explicit_locale: str | None = None
    if raw_locale:
        cand = normalize_locale(raw_locale, default="")
        if is_valid_locale(cand):
            explicit_locale = cand

    page = await find_page(slug, include_drafts=False, locale=explicit_locale)
    if page is None:
        raise NotFoundError("Page was not found.")

    chrome_regions = await resolve_page_chrome_blocks(page)
    block = await find_form_block(
        [*page.live_blocks, *(item for blocks in chrome_regions for item in blocks)], form_id
    )
    if block is None:
        raise NotFoundError("Form block was not found.")

    async def render_again(state: FormState, status: int) -> Response:
        return await _show_again(request, page, state, status=status)

    asked = current_locale()
    # What is wrong with a field is said in the page's language, like the rest of the page.
    with in_language(page.locale):
        return await submit_form_block(
            request,
            block=block,
            form_id=form_id,
            source_slug=page.slug,
            page_id=page.id,
            render_again=render_again,
            on_sent=lambda: _sent(page, form_id, asked),
        )


async def _show_again(request: Request, page: Page, state: FormState, *, status: int) -> Response:
    """Render the page with what was typed, for this visitor alone."""
    with showing(state):
        resp = await render_page_response(page, request=request)
    return resp.with_status(status).with_header("Cache-Control", "private, no-store")


def _sent(page: Page, form_id: str, asked: str) -> Response:
    """Redirect to the page, whose form shows its success message to this address."""
    url = page_public_url(page) or "/"
    # Without ?locale the visitor's browser would choose the language of the page.
    if "?" not in url and asked != page.locale:
        url = f"{url}?{urlencode({'locale': page.locale})}"
    return redirect(f"{url}#kp-sent-{quote(form_id, safe='')}", status=303)
