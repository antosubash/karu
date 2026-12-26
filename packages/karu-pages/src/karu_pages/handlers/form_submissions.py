"""Builder resource viewing and deleting captured form submissions."""

from __future__ import annotations

import sqlalchemy as sa
from karu import db, orm, services_of
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, redirect

from karu_pages.models import FormSubmission
from karu_pages.settings import Settings
from karu_pages.urls import address, admin_path


async def index(request: Request) -> Response:
    """List captured form submissions with optional slug filter and pagination."""
    settings = services_of(Settings)
    slug_filter = request.query_params.get("slug", "").strip()
    page_num = max(1, request.query_int("page", 1))
    stmt = sa.select(FormSubmission).order_by(
        FormSubmission.created_at.desc(), FormSubmission.id.desc()
    )
    if slug_filter:
        stmt = stmt.where(FormSubmission.page_slug == slug_filter)

    async with db.session(read_only=True) as session:
        paged = await orm.paginate(session, stmt, page=page_num, per_page=settings.per_page)

    return view(
        "pages::form_submissions",
        {
            "paginator": paged,
            "slug_filter": slug_filter,
            "admin_path": admin_path(request),
        },
    )


async def destroy(request: Request) -> Response:
    """Delete one stored form submission."""
    try:
        sub_id = request.path_int("submission")
    except ValueError as exc:
        raise NotFoundError("Submission was not found.") from exc
    if sub_id < 1 or sub_id > (1 << 63) - 1:
        raise NotFoundError("Submission was not found.")

    async with db.session() as session:
        item = await session.get(FormSubmission, sub_id)
        if item is None:
            raise NotFoundError("Submission was not found.")
        await session.delete(item)

    request.session.flash("pages_status", _("Submission deleted."))
    return redirect(address("form_submissions.index"), status=303)
