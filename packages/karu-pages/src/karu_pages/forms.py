"""The public contact form: what a page shows of one submission, and who is told about it.

Published pages have no session, so that caches can share them, and a submission is checked by
where it comes from instead of by a CSRF token. That is only safe because the endpoint acts for
nobody: it reads no login and no cookie. Revisit it before a submission does either.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from karu import require_app, services_of
from karu.i18n import gettext as _
from karu.i18n import use_locale
from karu.mail import Email
from karu.web import Request, Response

from karu_pages.settings import Settings


@contextmanager
def in_language(locale: str) -> Generator[None]:
    """Write in ``locale``, never in the language of whoever happens to be asking.

    ``use_locale`` keeps the current language when the app lacks the one asked for, so the
    app's own language, which it always has, is chosen first.
    """
    app_locale = require_app("karu_pages").config.app.locale
    default_locale = services_of(Settings).default_locale
    with use_locale(app_locale), use_locale(default_locale), use_locale(locale):
        yield


@dataclass(frozen=True, slots=True)
class FormState:
    """What one form of the page shows again after a submission was refused."""

    form_id: str = ""
    values: Mapping[str, str] = field(default_factory=dict)
    errors: Mapping[str, str] = field(default_factory=dict)
    message: str = ""
    """A problem that belongs to no field."""


_STATE: ContextVar[FormState | None] = ContextVar("karu_pages_form_state", default=None)


def form_state(block_id: str) -> FormState:
    """Return what the form ``block_id`` shows, empty for a page nobody submitted."""
    state = _STATE.get()
    return state if state is not None and state.form_id == block_id else FormState()


@contextmanager
def showing(state: FormState) -> Generator[None]:
    """Render the pages inside with ``state`` in its form."""
    token = _STATE.set(state)
    try:
        yield
    finally:
        _STATE.reset(token)


def comes_from_this_site(request: Request) -> bool:
    """Return whether the request can't be another website acting in a visitor's browser.

    Browsers say where a request comes from in ``Sec-Fetch-Site`` or, older ones, ``Origin``.
    A request with neither is from no current browser and is let through.
    """
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site in ("same-origin", "none")
    origin = request.headers.get("origin")
    if origin is None:
        return True
    try:
        parsed = urlsplit(origin)
        app_parsed = urlsplit(require_app("karu_pages").config.app.url)
    except ValueError:
        return False
    origin_pair = (parsed.scheme.lower(), parsed.netloc.lower())
    if not origin_pair[0] or not origin_pair[1]:
        return False
    req_scheme = "https" if request.is_secure else "http"
    allowed = {(req_scheme, request.host.lower())}
    if app_parsed.scheme and app_parsed.netloc:
        allowed.add((app_parsed.scheme.lower(), app_parsed.netloc.lower()))
    return origin_pair in allowed


def notify(slug: str, fields: list[tuple[str, str]]) -> None:
    """Tell ``form_notify`` about a message, without making the visitor wait for the mail.

    What the visitor typed is only in the plain text body: never in a header, never as HTML.
    """
    settings = services_of(Settings)
    recipient = settings.form_notify
    if recipient is None:
        return
    app = require_app("karu_pages")

    async def send() -> None:
        with in_language(settings.default_locale):
            subject = _("New message from the page {page}").format(page=f"/{slug}")
            lines = [f"{label}: {value}" for label, value in fields]
            lines += ["", app.url_for("pages.form_submissions.index")]
            email = Email().subject(subject).text("\n".join(lines))
        await app.mail.to(recipient).queue(email)

    app.background(send)


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_MAX_FIELD_LEN = 4000


async def find_form_block(
    blocks: Sequence[Any],
    form_id: str,
    *,
    _depth: int = 0,
    _searched: set[str] | None = None,
    _level: int = 0,
) -> Mapping[str, Any] | None:
    """Locate a ``form`` block by ``form_id``, looking once into each synced section."""
    import sqlalchemy as sa
    from karu import db

    from karu_pages.blocks import normalize_slug
    from karu_pages.limits import MAX_SECTION_LEVELS
    from karu_pages.models import SyncedBlock

    if _depth > 6:
        return None
    searched = _searched if _searched is not None else set()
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
            if synced_slug and synced_slug not in searched and _level < MAX_SECTION_LEVELS:
                searched.add(synced_slug)
                async with db.session(read_only=True) as session:
                    synced = (
                        await session.scalars(
                            sa.select(SyncedBlock).where(SyncedBlock.slug == synced_slug)
                        )
                    ).first()
                if synced is not None:
                    # Its blocks are nested from the start again, as when it is rendered.
                    found = await find_form_block(
                        synced.blocks or [], form_id, _searched=searched, _level=_level + 1
                    )
                    if found is not None:
                        return found
        slots = block.get("slots")
        if isinstance(slots, Mapping):
            for children in slots.values():
                if isinstance(children, list):
                    found = await find_form_block(
                        children,
                        form_id,
                        _depth=_depth + 1,
                        _searched=searched,
                        _level=_level,
                    )
                    if found is not None:
                        return found
    return None


async def submit_form_block(
    request: Request,
    *,
    block: Mapping[str, Any],
    form_id: str,
    source_slug: str,
    page_id: int | None,
    render_again: Callable[[FormState, int], Awaitable[Response]],
    on_sent: Callable[[], Response],
) -> Response:
    """Validate, throttle, persist, and notify for a built-in ``form`` block submission."""
    from karu import db
    from karu.web import TooManyAttemptsError, json_response

    from karu_pages.blocks import sanitize_props, split_choices
    from karu_pages.events import FormSubmitted, emit
    from karu_pages.models import FormSubmission

    raw_props = block.get("props")
    props: dict[str, Any] = dict(raw_props) if isinstance(raw_props, Mapping) else {}
    form_comp = services_of(Settings).registry.get("form")
    if form_comp is not None:
        # The fields that the form shows are the ones that it accepts.
        props["fields"] = sanitize_props(form_comp, raw_props).get("fields")

    async def accept(req: Request) -> Response:
        success_msg = str(
            props.get("success_message") or _("Thanks! Your message has been received.")
        )
        form_data = await req.form()
        if str(form_data.get("_kp_hp") or "").strip():
            if req.expects_json():
                return json_response({"submitted": True, "message": success_msg}, status=201)
            return on_sent()

        fields = _declared_fields(props)
        values = await _typed_form_values(req, fields)
        cleaned: dict[str, str] = {}
        labelled: list[tuple[str, str]] = []
        errors: dict[str, str] = {}
        for key, label, spec in fields:
            value = values[key].strip()
            if len(value) > _MAX_FIELD_LEN:
                errors[key] = _("{field} is too long.").format(field=label)
            elif spec.get("required") and not value and _can_be_filled(spec):
                errors[key] = _("{field} is required.").format(field=label)
            elif spec.get("kind") == "email" and value and not _EMAIL_RE.fullmatch(value):
                errors[key] = _("{field} must be a valid email address.").format(field=label)
            elif spec.get("kind") == "select" and value:
                if value not in split_choices(str(spec.get("options") or "")):
                    errors[key] = _("{field} has an invalid choice.").format(field=label)
                else:
                    cleaned[key] = value
                    labelled.append((label, value))
            else:
                cleaned[key] = value
                labelled.append((label, value))

        if errors:
            if req.expects_json():
                return json_response(
                    {
                        "error": " ".join(errors.values()),
                        "errors": {key: [message] for key, message in errors.items()},
                    },
                    status=422,
                )
            return await render_again(FormState(form_id, values=values, errors=errors), 422)

        submission = FormSubmission(
            page_id=page_id,
            page_slug=source_slug[:160],
            form_id=form_id,
            data=cleaned,
        )
        async with db.session() as session:
            session.add(submission)
            await session.flush()

        notify(source_slug[:160], labelled)
        await emit(
            FormSubmitted(
                submission_id=submission.id,
                page_id=page_id,
                page_slug=source_slug[:160],
                form_id=form_id,
                data=cleaned,
            )
        )
        if req.expects_json():
            return json_response(
                {"submitted": True, "id": submission.id, "message": success_msg},
                status=201,
            )
        return on_sent()

    throttle = services_of(Settings).form_throttle
    if throttle is None:
        return await accept(request)
    try:
        return await throttle.handle(request, accept)
    except TooManyAttemptsError as exc:
        if request.expects_json():
            raise
        values = await _typed_form_values(request, _declared_fields(props))
        message = _("Too many attempts were made. Please wait a few minutes and try again.")
        resp = await render_again(FormState(form_id, values=values, message=message), 429)
        for name, value in exc.headers.items():
            resp = resp.with_header(name, value)
        return resp


def _can_be_filled(spec: Mapping[str, Any]) -> bool:
    """Return False for a dropdown without choices, which nobody can fill in."""
    from karu_pages.blocks import split_choices

    return spec.get("kind") != "select" or bool(split_choices(str(spec.get("options") or "")))


def _declared_fields(props: Mapping[str, Any]) -> list[tuple[str, str, Mapping[str, Any]]]:
    raw_fields = props.get("fields")
    found: list[tuple[str, str, Mapping[str, Any]]] = []
    for spec in raw_fields if isinstance(raw_fields, list) else []:
        if isinstance(spec, Mapping) and (key := str(spec.get("name") or "").strip()):
            found.append((key, str(spec.get("label") or key), spec))
    return found


async def _typed_form_values(
    request: Request,
    fields: Sequence[tuple[str, str, Mapping[str, Any]]],
) -> dict[str, str]:
    form_data = await request.form()
    values: dict[str, str] = {}
    for key, _label, _spec in fields:
        raw = form_data.get(key)
        values[key] = raw if isinstance(raw, str) else ""
    return values
