"""Tag management handlers in the Content Studio."""

from __future__ import annotations

import sqlalchemy as sa
from karu import db
from karu.db import NotFoundError, UniqueViolationError
from karu.i18n import gettext as _
from karu.strings import slug as slugify
from karu.view import view
from karu.web import Request, Response, redirect

from karu_content.caching import bump_content_cache_generation
from karu_content.handlers.entries import _studio_nav
from karu_content.models import ContentTag
from karu_content.urls import address, parse_positive_int64


async def index(request: Request) -> Response:
    """List all tags."""
    async with db.session(read_only=True) as session:
        tags = list((await session.scalars(sa.select(ContentTag).order_by(ContentTag.name))).all())
    return view(
        "content::studio/tags_index",
        {**_studio_nav(request, "tags"), "tags": tags, "error": ""},
    )


async def store(request: Request) -> Response:
    """Create a new tag."""
    form = await request.form()
    name = str(form.get("name") or "").strip()
    description = str(form.get("description") or "").strip()[:300]
    clean_slug = slugify(name)
    if not name or not clean_slug:
        async with db.session(read_only=True) as session:
            tags = list(
                (await session.scalars(sa.select(ContentTag).order_by(ContentTag.name))).all()
            )
        return view(
            "content::studio/tags_index",
            {
                **_studio_nav(request, "tags"),
                "tags": tags,
                "error": _("Tag name is required."),
            },
            status=422,
        )

    try:
        async with db.session() as session:
            existing = (
                await session.scalars(sa.select(ContentTag).where(ContentTag.slug == clean_slug))
            ).first()
            if existing is None:
                session.add(
                    ContentTag(name=name[:80], slug=clean_slug[:100], description=description)
                )
                await session.flush()
    except UniqueViolationError:
        pass
    await bump_content_cache_generation()
    return redirect(address("tags.index"), status=303)


async def destroy(request: Request) -> Response:
    """Delete a tag."""
    tag_id = parse_positive_int64(request, "tag", _("Tag not found."))
    async with db.session() as session:
        tag = await session.get(ContentTag, tag_id)
        if tag is None:
            raise NotFoundError(_("Tag not found."))
        await session.delete(tag)
        await session.flush()
    await bump_content_cache_generation()
    return redirect(address("tags.index"), status=303)
