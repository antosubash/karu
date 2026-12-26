"""Dispatch a draft newsletter issue to confirmed subscribers."""

from __future__ import annotations

import sqlalchemy as sa
from karu import db
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, redirect

from karu_content.handlers.entries import _studio_nav
from karu_content.models import Subscriber
from karu_content.newsletter import dispatch_issue, find_issue
from karu_content.urls import address, parse_positive_int64


async def create(request: Request) -> Response:
    """Ask before sending; only the form on this page sends."""
    issue_id = parse_positive_int64(request, "issue", _("Newsletter issue not found."))
    issue = await find_issue(issue_id)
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
