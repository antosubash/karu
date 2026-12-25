"""Image upload validation, storage disk persistence, and URL helpers."""

from __future__ import annotations

import contextlib
import secrets
from pathlib import Path
from typing import Any

from karu import dates, db, require_app, services_of
from karu.db import NotFoundError
from karu.storage import Disk, FileNotFoundOnDiskError

from karu_pages.models import MediaAsset
from karu_pages.settings import Settings
from karu_pages.urls import address

_ALLOWED_IMAGES: dict[str, tuple[str, str]] = {
    "png": ("image/png", ".png"),
    "jpeg": ("image/jpeg", ".jpg"),
    "gif": ("image/gif", ".gif"),
    "webp": ("image/webp", ".webp"),
}


class MediaUploadError(ValueError):
    """Raised when an uploaded media file fails type, magic-byte, or size validation."""


def sniff_image_kind(data: bytes) -> tuple[str, str] | None:
    """Detect safe raster image type strictly from magic bytes (never trusts client MIME)."""
    if len(data) < 12:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return _ALLOWED_IMAGES["png"]
    if data.startswith(b"\xff\xd8\xff"):
        return _ALLOWED_IMAGES["jpeg"]
    if data.startswith((b"GIF87a", b"GIF89a")):
        return _ALLOWED_IMAGES["gif"]
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _ALLOWED_IMAGES["webp"]
    return None


def media_disk() -> Disk:
    """Return the configured Karu storage disk for uploaded page builder images."""
    settings = services_of(Settings)
    storage = require_app("karu_pages").storage
    return storage.disk(settings.media_disk)


def media_url(asset_id: int) -> str:
    """Return the URL serving ``asset_id`` (public path when enabled, else builder media route)."""
    if services_of(Settings).public_path is not None:
        return address("public.media.show", asset_id)
    return address("media.show", asset_id)


def serialize_media(asset: MediaAsset) -> dict[str, Any]:
    """Serialize a ``MediaAsset`` row for the Studio media picker API."""
    return {
        "id": asset.id,
        "url": media_url(asset.id),
        "filename": asset.filename,
        "content_type": asset.content_type,
        "size_bytes": asset.size_bytes,
        "alt": asset.alt,
        "created_at": asset.created_at.isoformat() if asset.created_at else None,
    }


async def save_media_bytes(
    *,
    filename: str,
    data: bytes,
    alt: str = "",
    author_id: str | None = None,
) -> MediaAsset:
    """Validate raster image bytes, write to Karu storage, and record a ``MediaAsset`` row."""
    settings = services_of(Settings)
    if not data:
        raise MediaUploadError("Uploaded file is empty.")
    if len(data) > settings.max_upload_bytes:
        limit_mb = max(1, settings.max_upload_bytes // (1024 * 1024))
        raise MediaUploadError(f"Image exceeds the maximum upload size of {limit_mb} MB.")

    detected = sniff_image_kind(data)
    if detected is None:
        raise MediaUploadError("Only PNG, JPEG, GIF, and WebP images are supported.")
    content_type, ext = detected

    clean_name = Path(filename or f"image{ext}").name.replace("\x00", "").strip()[:255]
    if not clean_name:
        clean_name = f"image{ext}"

    now = dates.now()
    storage_path = f"pages-media/{now:%Y}/{now:%m}/{secrets.token_hex(12)}{ext}"
    disk = media_disk()
    await disk.put(storage_path, data)

    asset = MediaAsset(
        filename=clean_name,
        storage_path=storage_path,
        content_type=content_type,
        size_bytes=len(data),
        alt=alt.strip()[:255],
        author_id=author_id,
    )
    try:
        async with db.session() as session:
            session.add(asset)
            await session.flush()
    except Exception:
        with contextlib.suppress(Exception):
            await disk.delete(storage_path)
        raise
    return asset


async def delete_media_asset(asset_id: int) -> None:
    """Delete a ``MediaAsset`` record and remove its underlying file from storage."""
    async with db.session() as session:
        asset = await session.get(MediaAsset, asset_id)
        if asset is None:
            raise NotFoundError("Media asset was not found.")
        storage_path = asset.storage_path
        await session.delete(asset)

    with contextlib.suppress(FileNotFoundOnDiskError):
        await media_disk().delete(storage_path)
