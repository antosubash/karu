"""Public handler accepting CSRF-protected submissions from built-in ``form`` blocks."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from karu import db
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response, redirect

from karu_pages.blocks import is_valid_locale, normalize_locale, normalize_slug
from karu_pages.events import FormSubmitted, emit
from karu_pages.models import FormSubmission, SyncedBlock
from karu_pages.renderer import find_page
from karu_pages.urls import page_public_url

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_MAX_FIELD_LEN = 4000


async def store(request: Request) -> Response:
    """Validate and record a submission from a published page's ``form`` block."""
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

    block = await _find_form_block(page.live_blocks, form_id)
    if block is None:
        raise NotFoundError("Form block was not found.")

    raw_props = block.get("props")
    props: Mapping[str, Any] = raw_props if isinstance(raw_props, Mapping) else {}
    success_msg = str(props.get("success_message") or _("Thanks! Your message has been received."))
    back_url = page_public_url(page) or "/"

    form_data = await request.form()
    if str(form_data.get("_kp_hp") or "").strip():
        if request.expects_json():
            return json_response({"submitted": True, "message": success_msg}, status=201)
        request.session.flash(f"pages_form_ok_{form_id}", success_msg)
        return redirect(back_url, status=303)

    raw_fields = props.get("fields")
    fields: list[Any] = raw_fields if isinstance(raw_fields, list) else []
    cleaned: dict[str, str] = {}
    errors: list[str] = []
    for field_spec in fields:
        if not isinstance(field_spec, Mapping):
            continue
        key = str(field_spec.get("name") or "").strip()
        label = str(field_spec.get("label") or key)
        kind = str(field_spec.get("kind") or "text")
        required = bool(field_spec.get("required"))
        if not key:
            continue
        raw_val = str(form_data.get(key) or "").strip()
        if len(raw_val) > _MAX_FIELD_LEN:
            errors.append(f"{label} {_('is too long.')}")
            continue
        if required and not raw_val:
            errors.append(f"{label} {_('is required.')}")
            continue
        if kind == "email" and raw_val and not _EMAIL_RE.fullmatch(raw_val):
            errors.append(f"{label} {_('must be a valid email address.')}")
            continue
        cleaned[key] = raw_val

    if errors:
        msg = " ".join(errors)
        if request.expects_json():
            return json_response({"error": msg}, status=422)
        request.session.flash(f"pages_form_err_{form_id}", msg)
        return redirect(back_url, status=303)

    submission = FormSubmission(
        page_id=page.id,
        page_slug=page.slug,
        form_id=form_id,
        data=cleaned,
    )
    async with db.session() as session:
        session.add(submission)
        await session.flush()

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
    request.session.flash(f"pages_form_ok_{form_id}", success_msg)
    return redirect(back_url, status=303)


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
