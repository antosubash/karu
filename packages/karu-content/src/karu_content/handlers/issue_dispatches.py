"""Dispatch a draft newsletter issue to confirmed subscribers."""

from __future__ import annotations

from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, redirect

from karu_content.handlers.entries import _studio_nav
from karu_content.newsletter import count_confirmed, dispatch_issue, find_issue
from karu_content.urls import address, parse_positive_int64


async def create(request: Request) -> Response:
    """Ask before sending; only the form on this page sends."""
    issue_id = parse_positive_int64(request, "issue", _("Newsletter issue not found."))
    issue = await find_issue(issue_id)
    if issue.status != "draft":
        return redirect(address("issues.show", issue.id), status=303)
    return view(
        "content::studio/confirm_send",
        {
            **_studio_nav(request, "issues"),
            "issue": issue,
            "confirmed_count": await count_confirmed(),
        },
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
