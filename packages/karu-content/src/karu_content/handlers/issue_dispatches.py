"""Dispatch a draft newsletter issue to confirmed subscribers."""

from __future__ import annotations

from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.web import Request, Response, redirect

from karu_content.newsletter import dispatch_issue
from karu_content.urls import address, parse_positive_int64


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
