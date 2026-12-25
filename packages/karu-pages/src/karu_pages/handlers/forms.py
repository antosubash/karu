"""Public handler accepting submissions from built-in ``form`` blocks."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import quote, urlencode

import sqlalchemy as sa
from karu import db, services_of
from karu.db import NotFoundError
from karu.i18n import current_locale
from karu.i18n import gettext as _
from karu.web import (
    ForbiddenError,
    Request,
    Response,
    TooManyAttemptsError,
    json_response,
    redirect,
)

from karu_pages.blocks import is_valid_locale, normalize_locale, normalize_slug
from karu_pages.chrome import resolve_page_chrome_blocks
from karu_pages.events import FormSubmitted, emit
from karu_pages.forms import FormState, comes_from_this_site, notify, showing
from karu_pages.models import FormSubmission, Page, SyncedBlock
from karu_pages.renderer import find_page, render_page_response
from karu_pages.settings import Settings
from karu_pages.urls import page_public_url

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_MAX_FIELD_LEN = 4000


async def store(request: Request) -> Response:
    """Validate and record a submission from a published page's ``form`` block."""
    # Before anything else, so that another website can't use up a visitor's attempts.
    if not comes_from_this_site(request):
        raise ForbiddenError(_("This form can only be sent from its own website."))

    slug = request.path_value("slug")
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
    block = await _find_form_block(
        [*page.live_blocks, *(item for blocks in chrome_regions for item in blocks)], form_id
    )
    if block is None:
        raise NotFoundError("Form block was not found.")
    raw_props = block.get("props")
    props: Mapping[str, Any] = raw_props if isinstance(raw_props, Mapping) else {}

    async def accept(request: Request) -> Response:
        return await _accept(request, page, form_id, props)

    throttle = services_of(Settings).form_throttle
    if throttle is None:
        return await accept(request)
    try:
        return await throttle.handle(request, accept)
    except TooManyAttemptsError as exc:
        if request.expects_json():
            raise
        values = await _typed_values(request, _fields(props))
        message = _("Too many attempts were made. Please wait a few minutes and try again.")
        resp = await _show_again(
            request, page, FormState(form_id, values=values, message=message), status=429
        )
        for name, value in exc.headers.items():
            resp = resp.with_header(name, value)
        return resp


async def _accept(request: Request, page: Page, form_id: str, props: Mapping[str, Any]) -> Response:
    success_msg = str(props.get("success_message") or _("Thanks! Your message has been received."))
    form_data = await request.form()
    if str(form_data.get("_kp_hp") or "").strip():
        if request.expects_json():
            return json_response({"submitted": True, "message": success_msg}, status=201)
        return _sent(page, form_id)

    fields = _fields(props)
    values = await _typed_values(request, fields)
    cleaned: dict[str, str] = {}
    labelled: list[tuple[str, str]] = []
    errors: dict[str, str] = {}
    for key, label, spec in fields:
        value = values[key].strip()
        if len(value) > _MAX_FIELD_LEN:
            errors[key] = f"{label} {_('is too long.')}"
        elif spec.get("required") and not value:
            errors[key] = f"{label} {_('is required.')}"
        elif spec.get("kind") == "email" and value and not _EMAIL_RE.fullmatch(value):
            errors[key] = f"{label} {_('must be a valid email address.')}"
        else:
            cleaned[key] = value
            labelled.append((label, value))

    if errors:
        if request.expects_json():
            return json_response(
                {
                    "error": " ".join(errors.values()),
                    "errors": {key: [message] for key, message in errors.items()},
                },
                status=422,
            )
        return await _show_again(
            request, page, FormState(form_id, values=values, errors=errors), status=422
        )

    submission = FormSubmission(
        page_id=page.id,
        page_slug=page.slug,
        form_id=form_id,
        data=cleaned,
    )
    async with db.session() as session:
        session.add(submission)
        await session.flush()

    notify(page.slug, labelled)
    await emit(
        FormSubmitted(
            submission_id=submission.id,
            page_id=page.id,
            page_slug=page.slug,
            form_id=form_id,
            data=cleaned,
        )
    )
    if request.expects_json():
        return json_response(
            {"submitted": True, "id": submission.id, "message": success_msg},
            status=201,
        )
    return _sent(page, form_id)


def _fields(props: Mapping[str, Any]) -> list[tuple[str, str, Mapping[str, Any]]]:
    """Return ``(name, label, settings)`` of the fields the block declares."""
    raw_fields = props.get("fields")
    found = []
    for spec in raw_fields if isinstance(raw_fields, list) else []:
        if isinstance(spec, Mapping) and (key := str(spec.get("name") or "").strip()):
            found.append((key, str(spec.get("label") or key), spec))
    return found


async def _typed_values(
    request: Request, fields: Sequence[tuple[str, str, Mapping[str, Any]]]
) -> dict[str, str]:
    """Return what was typed in the declared fields. An uploaded file counts as nothing."""
    form_data = await request.form()
    values = {}
    for key, _label, _spec in fields:
        raw = form_data.get(key)
        values[key] = raw if isinstance(raw, str) else ""
    return values


async def _show_again(request: Request, page: Page, state: FormState, *, status: int) -> Response:
    """Render the page with what was typed, for this visitor alone."""
    with showing(state):
        resp = await render_page_response(page, request=request)
    return resp.with_status(status).with_header("Cache-Control", "private, no-store")


def _sent(page: Page, form_id: str) -> Response:
    """Redirect to the page, whose form shows its success message to this address."""
    url = page_public_url(page) or "/"
    # Without ?locale the visitor's browser would choose the language of the page.
    if "?" not in url and current_locale() != page.locale:
        url = f"{url}?{urlencode({'locale': page.locale})}"
    return redirect(f"{url}#kp-sent-{quote(form_id, safe='')}", status=303)


async def _find_form_block(
    blocks: Sequence[Any],
    form_id: str,
    *,
    _depth: int = 0,
    _visited_synced: frozenset[str] = frozenset(),
) -> Mapping[str, Any] | None:
    if _depth > 6:
        return None
    for block in blocks:
        if not isinstance(block, Mapping):
            continue
        btype = block.get("type")
        if btype == "form" and block.get("id") == form_id:
            return block
        if btype == "synced-block":
            raw_props = block.get("props")
            props: Mapping[str, Any] = raw_props if isinstance(raw_props, Mapping) else {}
            synced_slug = normalize_slug(str(props.get("synced_slug") or ""))
            if synced_slug and synced_slug not in _visited_synced:
                async with db.session(read_only=True) as session:
                    synced = (
                        await session.scalars(
                            sa.select(SyncedBlock).where(SyncedBlock.slug == synced_slug)
                        )
                    ).first()
                if synced is not None:
                    found = await _find_form_block(
                        synced.blocks or [],
                        form_id,
                        _depth=_depth + 1,
                        _visited_synced=_visited_synced | {synced_slug},
                    )
                    if found is not None:
                        return found
        slots = block.get("slots")
        if isinstance(slots, Mapping):
            for children in slots.values():
                if isinstance(children, list):
                    found = await _find_form_block(
                        children,
                        form_id,
                        _depth=_depth + 1,
                        _visited_synced=_visited_synced,
                    )
                    if found is not None:
                        return found
    return None
