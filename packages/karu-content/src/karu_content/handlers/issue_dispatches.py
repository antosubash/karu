"""Dispatch a draft newsletter issue to confirmed subscribers, or try it out first."""

from __future__ import annotations

import sqlalchemy as sa
from karu import db, log
from karu.auth import user
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, redirect

from karu_content.handlers.entries import _studio_nav
from karu_content.models import NewsletterIssue, Subscriber
from karu_content.newsletter import clean_address, dispatch_issue, send_test_issue
from karu_content.urls import address, parse_positive_int64


async def _issue(request: Request) -> NewsletterIssue:
    issue_id = parse_positive_int64(request, "issue", _("Newsletter issue not found."))
    async with db.session(read_only=True) as session:
        issue = await session.get(NewsletterIssue, issue_id)
    if issue is None:
        raise NotFoundError(_("Newsletter issue not found."))
    return issue


async def create(request: Request) -> Response:
    """Ask before sending; only the form on this page sends."""
    issue = await _issue(request)
    if issue.status != "draft":
        return redirect(address("issues.show", issue.id), status=303)
    async with db.session(read_only=True) as session:
        count = await session.scalar(
            sa.select(sa.func.count(Subscriber.id)).where(Subscriber.status == "confirmed")
        )
    return view(
        "content::studio/confirm_send",
        {**_studio_nav(request, "issues"), "issue": issue, "confirmed_count": int(count or 0)},
    )


async def store(request: Request) -> Response:
    """Queue a draft newsletter issue for delivery."""
    issue_id = parse_positive_int64(request, "issue", _("Newsletter issue not found."))
    try:
        await dispatch_issue(issue_id)
    except LookupError as exc:
        raise NotFoundError(_("Newsletter issue not found.")) from exc
    except ValueError:
        pass
    return redirect(address("issues.show", issue_id), status=303)


async def test(request: Request) -> Response:
    """Mail the issue to the signed-in editor alone."""
    issue = await _issue(request)
    try:
        to = clean_address(str(getattr(user(), "email", "") or ""))
    except ValueError:
        message = _("Your account has no email address to send a test to.")
    else:
        try:
            await send_test_issue(issue, to)
        except Exception:
            log.exception("content.newsletter_test_failed", issue_id=issue.id)
            message = _("The test could not be sent. Check the mail settings.")
        else:
            message = _("A test was sent to {email}.").format(email=to)
    request.session.flash("content_status", message)
    return redirect(address("issues.show", issue.id), status=303)
