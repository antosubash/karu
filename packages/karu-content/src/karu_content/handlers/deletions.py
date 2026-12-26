"""The page that asks before the studio deletes something."""

from __future__ import annotations

from typing import Literal

from karu import db
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response

from karu_content.handlers.entries import _studio_nav
from karu_content.models import ContentEntry, ContentTag, NewsletterIssue, Subscriber
from karu_content.urls import address, parse_positive_int64

type Kind = Literal["entry", "issue", "tag", "subscriber"]


async def show(request: Request, *, kind: Kind) -> Response:
    """Ask before deleting; only the form on this page deletes."""
    record_id = parse_positive_int64(request, kind, _("Not found."))
    async with db.session(read_only=True) as session:
        match kind:
            case "entry":
                entry = await session.get(ContentEntry, record_id)
                question = entry and _("Delete “{name}”?").format(name=entry.title)
                warning = _("It goes offline. A snapshot is kept, so you can restore it.")
                section, back = "entries", address("entries.edit", record_id)
            case "issue":
                issue = await session.get(NewsletterIssue, record_id)
                question = issue and _("Delete the issue “{name}”?").format(name=issue.subject)
                warning = _("This can't be undone.")
                section, back = "issues", address("issues.edit", record_id)
            case "tag":
                tag = await session.get(ContentTag, record_id)
                question = tag and _("Delete the tag “{name}”?").format(name=tag.name)
                warning = _("Entries lose this tag. This can't be undone.")
                section, back = "tags", address("tags.index")
            case "subscriber":
                subscriber = await session.get(Subscriber, record_id)
                question = subscriber and _("Remove {name}?").format(name=subscriber.email)
                warning = _("They get no more issues. This can't be undone.")
                section, back = "subscribers", address("subscribers.index")
    if question is None:
        raise NotFoundError(_("Not found."))
    return view(
        "content::studio/confirm_delete",
        {
            **_studio_nav(request, section),
            "question": question,
            "warning": warning,
            "action": address(f"{section}.destroy", record_id),
            "back": back,
        },
    )
