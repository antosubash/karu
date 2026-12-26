"""The mail of a newsletter issue, as readers and the test reader get it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial

from karu import db, require_app, services_of
from karu.i18n import gettext as _
from karu.mail import Address, Email, branded_html

from karu_content.languages import in_content_language
from karu_content.markdown import render_markdown, strip_markdown
from karu_content.models import ContentEntry, NewsletterIssue
from karu_content.settings import Settings

__all__ = [
    "MAIL_SECONDS",
    "apply_sender",
    "issue_language",
    "issue_mails",
    "send_test_issue",
    "subject_line",
]

MAIL_SECONDS = 60.0
"""How long one mail may take before it counts as failed."""


def apply_sender(email: Email, settings: Settings) -> Email:
    if settings.from_email:
        email.from_(Address(settings.from_email, settings.from_name))
    return email


async def issue_language(issue: NewsletterIssue) -> str:
    """Return the language of the issue's entry, or the site's for an issue without one."""
    if issue.entry_id is not None:
        async with db.session(read_only=True) as session:
            entry = await session.get(ContentEntry, issue.entry_id)
        if entry is not None:
            return entry.locale
    return services_of(Settings).default_locale


def subject_line(issue: NewsletterIssue) -> str:
    return " ".join(issue.subject.split())  # a header holds one line


def issue_mails(issue: NewsletterIssue) -> Callable[[str], Email]:
    """Return what builds the mail of ``issue`` for one reader, from their unsubscribe link."""
    settings = services_of(Settings)
    app = require_app("karu_content")
    subject = subject_line(issue)
    preview_text = issue.preview_text
    body_html = render_markdown(issue.body_markdown, absolute=True)
    body_plain = strip_markdown(issue.body_markdown, absolute=True)
    site_name = settings.site_name(app)

    def build_mail(unsub_link: str) -> Email:
        mail = (
            Email()
            .subject(subject)
            .text(f"{body_plain}\n\n---\n{_('Unsubscribe')}: {unsub_link}\n")
            .view(
                "content::mail/issue",
                {
                    "site_name": site_name,
                    "subject": subject,
                    "preview_text": preview_text,
                    "body_html": body_html,
                    "unsubscribe_url": unsub_link,
                    "layout": partial(branded_html, brand=settings.brand_of(app)),
                },
            )
        )
        return apply_sender(mail, settings)

    return build_mail


async def send_test_issue(issue: NewsletterIssue, to: str) -> None:
    """Mail ``issue`` as readers will get it to one address, without counting it as sent."""
    app = require_app("karu_content")
    # A test has no subscriber to unsubscribe: the link leads to the issue instead.
    link = app.urls.route("content.issues.show", issue.id)
    # In the language of the real send, not of the editor who asks.
    with in_content_language(await issue_language(issue)):
        mail = issue_mails(issue)(link)
        mail.subject(_("[Test] {subject}").format(subject=subject_line(issue)))
        async with asyncio.timeout(MAIL_SECONDS):
            await app.mail.to(to).send(mail)
