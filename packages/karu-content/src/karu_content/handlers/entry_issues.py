"""Create a draft newsletter issue pre-filled from an existing content entry."""

from __future__ import annotations

from karu import db
from karu.auth import user
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.web import Request, Response, redirect

from karu_content.models import ContentEntry
from karu_content.newsletter import create_issue_from_entry
from karu_content.urls import address, parse_positive_int64


async def store(request: Request) -> Response:
    """Generate a draft newsletter issue from ``entry`` and open it in the editor."""
    entry_id = parse_positive_int64(request, "entry", _("Entry not found."))
    async with db.session(read_only=True) as session:
        entry = await session.get(ContentEntry, entry_id)
        if entry is None:
            raise NotFoundError(_("Entry not found."))
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    issue = await create_issue_from_entry(entry, author_id=actor_id)
    return redirect(address("issues.edit", issue.id), status=303)
