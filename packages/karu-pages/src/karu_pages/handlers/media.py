"""Builder media library resource: index, store, show, and destroy."""

from __future__ import annotations

import sqlalchemy as sa
from karu import db, orm, services_of
from karu.auth import user
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.storage import FileNotFoundOnDiskError, disk_file
from karu.view import view
from karu.web import Request, Response, json_response, redirect

from karu_pages.media import (
    MediaUploadError,
    delete_media_asset,
    media_disk,
    save_media_bytes,
    serialize_media,
)
from karu_pages.media_usage import media_usage
from karu_pages.models import MediaAsset
from karu_pages.settings import Settings
from karu_pages.urls import address, admin_path

# A confirmation stays readable: the rest of a long list is counted.
_NAMED_USES = 8


async def index(request: Request) -> Response:
    """List uploaded images (JSON for the Studio media picker, or HTML media library)."""
    settings = services_of(Settings)
    page_num = max(1, request.query_int("page", 1))
    stmt = sa.select(MediaAsset).order_by(MediaAsset.created_at.desc(), MediaAsset.id.desc())
    async with db.session(read_only=True) as session:
        paged = await orm.paginate(session, stmt, page=page_num, per_page=settings.per_page)

    serialized = [serialize_media(item) for item in paged.items]
    if request.expects_json():
        return json_response(
            {
                "items": serialized,
                "page": paged.current_page,
                "last_page": paged.last_page,
                "total": paged.total,
            }
        )
    usage = await media_usage([item["id"] for item in serialized])
    return view(
        "pages::media",
        {
            "items": serialized,
            "questions": {asset_id: _delete_question(names) for asset_id, names in usage.items()},
            "paginator": paged,
            "admin_path": admin_path(request),
        },
    )


def _delete_question(used_on: list[str]) -> str:
    """Return what to ask before an image is deleted, saying where it is used."""
    question = _("Delete this image permanently?")
    unchecked = _("Other places, such as articles, are not checked.")
    if not used_on:
        unused = _("No page, synced section, header or footer of the builder uses it.")
        return f"{question} {unused} {unchecked}"
    listed = ", ".join(used_on[:_NAMED_USES])
    if len(used_on) > _NAMED_USES:
        listed = _("{names} and {count} more").format(
            names=listed, count=len(used_on) - _NAMED_USES
        )
    missing = _("It will go missing from: {names}.").format(names=listed)
    return f"{question} {missing} {unchecked}"


async def store(request: Request) -> Response:
    """Upload and store an image file on the configured Karu storage disk."""
    upload = await request.file("file")
    if upload is None:
        if request.expects_json():
            return json_response({"error": _("Choose an image file to upload.")}, status=422)
        request.session.flash("pages_error", _("Choose an image file to upload."))
        return redirect(address("media.index"), status=303)

    form = await request.form()
    alt = str(form.get("alt") or "")
    max_bytes = services_of(Settings).max_upload_bytes
    raw_bytes = await upload.read(max_bytes + 1)
    filename = str(upload.filename or "image")
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    try:
        asset = await save_media_bytes(
            filename=filename,
            data=raw_bytes,
            alt=alt,
            author_id=actor_id,
        )
    except MediaUploadError as exc:
        if request.expects_json():
            return json_response({"error": str(exc)}, status=422)
        request.session.flash("pages_error", str(exc))
        return redirect(address("media.index"), status=303)

    if request.expects_json():
        return json_response({"item": serialize_media(asset)}, status=201)
    request.session.flash("pages_status", _("Image uploaded."))
    return redirect(address("media.index"), status=303)


async def show(request: Request) -> Response:
    """Serve an uploaded image asset from the builder route (fallback when public_path is None)."""
    return await _serve_media(request, public=False)


async def destroy(request: Request) -> Response:
    """Delete an uploaded image asset from the database and storage disk."""
    asset_id = _asset_id(request)
    await delete_media_asset(asset_id)
    if request.expects_json():
        return json_response({"deleted": True, "id": asset_id})
    request.session.flash("pages_status", _("Image deleted."))
    return redirect(address("media.index"), status=303)


async def _serve_media(request: Request, *, public: bool) -> Response:
    asset_id = _asset_id(request)
    async with db.session(read_only=True) as session:
        asset = await session.get(MediaAsset, asset_id)
    if asset is None:
        raise NotFoundError("Media asset was not found.")
    try:
        resp = await disk_file(
            media_disk(),
            asset.storage_path,
            content_type=asset.content_type,
            filename=asset.filename,
            disposition="inline",
            request=request,
        )
    except FileNotFoundOnDiskError as exc:
        raise NotFoundError("Media file was not found.") from exc
    cache_scope = "public" if public else "private"
    resp.headers["Cache-Control"] = f"{cache_scope}, max-age=31536000, immutable"
    return resp


def _asset_id(request: Request) -> int:
    try:
        val = request.path_int("media")
    except ValueError as exc:
        raise NotFoundError("Media asset was not found.") from exc
    if val < 1 or val > (1 << 63) - 1:
        raise NotFoundError("Media asset was not found.")
    return val
