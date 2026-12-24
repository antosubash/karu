"""Keep an upload under a name that is new and safe."""

from __future__ import annotations

import mimetypes
import re
import secrets
from collections.abc import AsyncIterator
from pathlib import PurePosixPath

from starlette.datastructures import UploadFile

from karu._internal.scope import require_app
from karu.storage.contracts import Disk
from karu.storage.path_safety import normalize_storage_path
from karu.validation._mime import SNIFF_BYTES, sniff_mime

__all__ = ["store_upload"]

_CHUNK_BYTES = 1024 * 1024
_EXTENSION = re.compile(r"\.[a-z0-9]{1,10}")
# A browser runs these, also from a bucket or CDN that sends no sandbox policy.
_ACTIVE_TYPES = frozenset(
    {
        "text/html",
        "application/xhtml+xml",
        "image/svg+xml",
        "application/xml",
        "text/xml",
        "text/javascript",
        "application/javascript",
        "text/css",
    }
)


def _extension(head: bytes, filename: str) -> str:
    """Pick the extension by the content, or else by the client's name if that is harmless."""
    given = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    claimed = mimetypes.guess_type(f"file{given}")[0]
    if not _EXTENSION.fullmatch(given) or claimed in _ACTIVE_TYPES:
        given = ""
    found = sniff_mime(head)
    # A zip is also what a jar or an epub looks like, so their own extension says more.
    if found is None or found in _ACTIVE_TYPES or found == "application/zip" or found == claimed:
        return given
    return mimetypes.guess_extension(found) or ""


async def store_upload(
    upload: UploadFile, directory: str = "", *, disk: str | Disk | None = None
) -> str:
    """Store ``upload`` in ``directory`` under a random name and return its path.

    The client's filename is never used as the name, so uploads can't overwrite each other. The
    extension follows the content where Karu can tell the type, and is left out when a browser
    would run the file. ``disk`` is a disk or the name of one, and the app's default disk if not
    given.
    """
    if not upload.filename and not upload.size:
        raise ValueError("No file was uploaded.")
    if disk is None or isinstance(disk, str):
        disk = require_app("karu.storage.store_upload").storage.disk(disk)
    await upload.seek(0)
    head = await upload.read(SNIFF_BYTES)
    name = f"{secrets.token_hex(16)}{_extension(head, upload.filename or '')}"
    folder = directory.strip("/")
    path = normalize_storage_path(f"{folder}/{name}" if folder else name)

    async def _chunks() -> AsyncIterator[bytes]:
        chunk = head
        while chunk:
            yield chunk
            chunk = await upload.read(_CHUNK_BYTES)

    await disk.put_stream(path, _chunks())
    await upload.seek(0)
    return path
