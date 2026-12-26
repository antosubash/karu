"""Newsletter issue CRUD and preview handlers in the Content Studio."""

from __future__ import annotations

import sqlalchemy as sa
from karu import db
from karu.auth import user
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, redirect

from karu_content.drafts import mark_saved
from karu_content.handlers.entries import _studio_nav
from karu_content.markdown import render_markdown
from karu_content.media import media_context
from karu_content.models import NewsletterIssue, Subscriber
from karu_content.urls import address, parse_positive_int64


async def index(request: Request) -> Response:
    """List newsletter issues with status and delivery counts."""
    async with db.session(read_only=True) as session:
        issues = list(
            (
                await session.scalars(
                    sa.select(NewsletterIssue).order_by(NewsletterIssue.updated_at.desc())
                )
            ).all()
        )
        confirmed_count = int(
            (
                await session.scalar(
                    sa.select(sa.func.count(Subscriber.id)).where(Subscriber.status == "confirmed")
                )
            )
            or 0
        )
    return view(
        "content::studio/issues_index",
        {
            **_studio_nav(request, "issues"),
            "issues": issues,
            "confirmed_count": confirmed_count,
        },
    )


async def create(request: Request) -> Response:
    """Show the new newsletter issue form."""
    return view(
        "content::studio/issue_form",
        {
            **_studio_nav(request, "issues"),
            **await media_context(),
            "issue": None,
            "errors": {},
            "form_action": address("issues.store"),
        },
    )


async def store(request: Request) -> Response:
    """Create a draft newsletter issue."""
    form = await request.form()
    subject = str(form.get("subject") or "").strip()
    preview_text = str(form.get("preview_text") or "").strip()[:300]
    body_markdown = str(form.get("body_markdown") or "")
    if not subject:
        return view(
            "content::studio/issue_form",
            {
                **_studio_nav(request, "issues"),
                **await media_context(),
                "issue": None,
                "submitted": {
                    "subject": subject,
                    "preview_text": preview_text,
                    "body_markdown": body_markdown,
                },
                "errors": {"subject": _("Subject is required.")},
                "form_action": address("issues.store"),
            },
            status=422,
        )

    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    async with db.session() as session:
        issue = NewsletterIssue(
            subject=subject[:255],
            preview_text=preview_text,
            body_markdown=body_markdown,
            status="draft",
            author_id=actor_id,
        )
        session.add(issue)
        await session.flush()
        issue_id = issue.id
    mark_saved(request, "issue:new")
    return redirect(address("issues.edit", issue_id), status=303)


async def show(request: Request) -> Response:
    """Render an HTML preview of a newsletter issue with confirmed recipient count."""
    issue_id = parse_positive_int64(request, "issue", _("Newsletter issue not found."))
    async with db.session(read_only=True) as session:
        issue = await session.get(NewsletterIssue, issue_id)
        if issue is None:
            raise NotFoundError(_("Newsletter issue not found."))
        confirmed_count = int(
            (
                await session.scalar(
                    sa.select(sa.func.count(Subscriber.id)).where(Subscriber.status == "confirmed")
                )
            )
            or 0
        )
    return view(
        "content::studio/issue_preview",
        {
            **_studio_nav(request, "issues"),
            "issue": issue,
            "body_html": render_markdown(issue.body_markdown),
            "confirmed_count": confirmed_count,
        },
    )


async def edit(request: Request) -> Response:
    """Show the editor for an existing newsletter issue."""
    issue_id = parse_positive_int64(request, "issue", _("Newsletter issue not found."))
    async with db.session(read_only=True) as session:
        issue = await session.get(NewsletterIssue, issue_id)
        if issue is None:
            raise NotFoundError(_("Newsletter issue not found."))
        confirmed_count = int(
            (
                await session.scalar(
                    sa.select(sa.func.count(Subscriber.id)).where(Subscriber.status == "confirmed")
                )
            )
            or 0
        )
    return view(
        "content::studio/issue_form",
        {
            **_studio_nav(request, "issues"),
            **await media_context(),
            "issue": issue,
            "confirmed_count": confirmed_count,
            "errors": {},
            "form_action": address("issues.update", issue.id),
        },
    )


async def update(request: Request) -> Response:
    """Update a draft newsletter issue."""
    issue_id = parse_positive_int64(request, "issue", _("Newsletter issue not found."))
    form = await request.form()
    subject = str(form.get("subject") or "").strip()
    preview_text = str(form.get("preview_text") or "").strip()[:300]
    body_markdown = str(form.get("body_markdown") or "")

    async with db.session() as session:
        issue = await session.get(NewsletterIssue, issue_id, with_for_update=True)
        if issue is None:
            raise NotFoundError(_("Newsletter issue not found."))
        if not subject:
            return view(
                "content::studio/issue_form",
                {
                    **_studio_nav(request, "issues"),
                    **await media_context(),
                    "issue": issue,
                    "submitted": {
                        "subject": subject,
                        "preview_text": preview_text,
                        "body_markdown": body_markdown,
                    },
                    "errors": {"subject": _("Subject is required.")},
                    "form_action": address("issues.update", issue.id),
                },
                status=422,
            )
        if issue.status == "draft":
            issue.subject = subject[:255]
            issue.preview_text = preview_text
            issue.body_markdown = body_markdown
            await session.flush()
            mark_saved(request, f"issue:{issue_id}")
    then = "issues.show" if form.get("action") == "preview" else "issues.edit"
    return redirect(address(then, issue_id), status=303)


async def destroy(request: Request) -> Response:
    """Delete a newsletter issue."""
    issue_id = parse_positive_int64(request, "issue", _("Newsletter issue not found."))
    async with db.session() as session:
        issue = await session.get(NewsletterIssue, issue_id)
        if issue is None:
            raise NotFoundError(_("Newsletter issue not found."))
        await session.delete(issue)
        await session.flush()
    return redirect(address("issues.index"), status=303)
