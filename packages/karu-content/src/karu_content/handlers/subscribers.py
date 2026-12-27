"""Subscriber management handlers in the Content Studio."""

from __future__ import annotations

import csv
import io
import secrets

import sqlalchemy as sa
from karu import dates, db, orm
from karu.db import NotFoundError, UniqueViolationError
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, redirect

from karu_content.handlers.entries import _studio_nav
from karu_content.models import Subscriber
from karu_content.newsletter import clean_address, hash_token
from karu_content.urls import address, parse_positive_int64

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")
_PER_PAGE = 50


def _csv_safe(value: str) -> str:
    """Prefix spreadsheet formula triggers so exported CSV cells cannot execute formulas."""
    if not value:
        return value
    stripped = value.lstrip(" \t\r\n")
    if value[0] in _FORMULA_PREFIXES or (stripped and stripped[0] in ("=", "+", "-", "@")):
        return f"'{value}"
    return value


async def index(request: Request) -> Response:
    """List subscribers with status/search filtering and optional CSV export."""
    status_filter = request.query_params.get("status", "").strip()
    q = request.query_params.get("q", "").replace("\x00", "").strip()
    export_fmt = request.query_params.get("format", "").strip().lower()

    stmt = sa.select(Subscriber)
    if status_filter in ("confirmed", "pending", "unsubscribed"):
        stmt = stmt.where(Subscriber.status == status_filter)
    else:
        status_filter = ""
    if q:
        stmt = stmt.where(
            sa.or_(
                Subscriber.email.icontains(q, autoescape=True),
                Subscriber.name.icontains(q, autoescape=True),
            )
        )

    stmt = stmt.order_by(Subscriber.created_at.desc(), Subscriber.id.desc())

    if export_fmt == "csv":
        async with db.session(read_only=True) as session:
            subscribers = list((await session.scalars(stmt)).all())
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["email", "name", "status", "confirmed_at", "created_at"])
        for sub in subscribers:
            writer.writerow(
                [
                    _csv_safe(sub.email),
                    _csv_safe(sub.name),
                    sub.status,
                    sub.confirmed_at.isoformat() if sub.confirmed_at else "",
                    sub.created_at.isoformat() if sub.created_at else "",
                ]
            )
        return (
            Response(body=buf.getvalue().encode("utf-8"), status=200)
            .with_header("content-type", "text/csv; charset=utf-8")
            .with_header("content-disposition", 'attachment; filename="subscribers.csv"')
        )

    return await _render_list(request, stmt, status_filter=status_filter, q=q)


async def _render_list(
    request: Request,
    stmt: sa.Select[Subscriber],
    *,
    status_filter: str = "",
    q: str = "",
    error: str = "",
    status: int = 200,
) -> Response:
    async with db.session(read_only=True) as session:
        page = max(1, request.query_int("page", 1))
        paged = await orm.paginate(session, stmt, page=page, per_page=_PER_PAGE)
        if page > paged.last_page:  # the last row of the last page was removed
            paged = await orm.paginate(session, stmt, page=paged.last_page, per_page=_PER_PAGE)
    return view(
        "content::studio/subscribers_index",
        {
            **_studio_nav(request, "subscribers"),
            "subscribers": paged.items,
            "paginator": paged,
            "status_labels": {
                "confirmed": _("Confirmed"),
                "pending": _("Pending"),
                "unsubscribed": _("Unsubscribed"),
            },
            "status_filter": status_filter,
            "q": q,
            "error": error,
        },
        status=status,
    )


async def store(request: Request) -> Response:
    """Manually add a confirmed subscriber from the studio."""
    form = await request.form()
    raw_email = str(form.get("email") or "").strip()
    name = str(form.get("name") or "").replace("\x00", "").strip()[:160]
    try:
        clean = clean_address(raw_email)
    except ValueError:
        return await _render_list(
            request,
            sa.select(Subscriber).order_by(Subscriber.created_at.desc(), Subscriber.id.desc()),
            error=_("Please enter a valid email address."),
            status=422,
        )

    now = dates.now()
    try:
        async with db.session() as session:
            existing = (
                await session.scalars(sa.select(Subscriber).where(Subscriber.email == clean))
            ).first()
            if existing is None:
                session.add(
                    Subscriber(
                        email=clean,
                        name=name,
                        status="confirmed",
                        token_hash=hash_token(secrets.token_urlsafe(32)),
                        confirmed_at=now,
                    )
                )
            else:
                existing.status = "confirmed"
                existing.name = name or existing.name
                existing.confirmed_at = existing.confirmed_at or now
                existing.unsubscribed_at = None
            await session.flush()
    except UniqueViolationError:
        pass
    request.session.flash("studio_notice", _("{email} is subscribed.").format(email=clean))
    return redirect(address("subscribers.index"), status=303)


async def destroy(request: Request) -> Response:
    """Delete a subscriber record."""
    sub_id = parse_positive_int64(request, "subscriber", _("Subscriber not found."))
    async with db.session() as session:
        sub = await session.get(Subscriber, sub_id)
        if sub is None:
            raise NotFoundError(_("Subscriber not found."))
        await session.delete(sub)
        await session.flush()
    request.session.flash("studio_notice", _("Subscriber removed."))
    return redirect(address("subscribers.index"), status=303)
