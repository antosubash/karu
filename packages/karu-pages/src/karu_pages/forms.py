"""The public contact form: what a page shows of one submission, and who is told about it.

Published pages have no session, so that caches can share them, and a submission is checked by
where it comes from instead of by a CSRF token. That is only safe because the endpoint acts for
nobody: it reads no login and no cookie. Revisit it before a submission does either.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from karu import require_app, services_of
from karu.i18n import gettext as _
from karu.i18n import use_locale
from karu.mail import Email
from karu.web import Request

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
        netloc = urlsplit(origin).netloc.lower()
        app_netloc = urlsplit(require_app("karu_pages").config.app.url).netloc.lower()
    except ValueError:
        return False
    return bool(netloc) and netloc in (request.host.lower(), app_netloc)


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
