"""Keep an upload under a name that is new and safe."""

from __future__ import annotations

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
# What a file may keep from the client's name. Anything else could be a type that a browser runs,
# also from a bucket or CDN that sends no sandbox policy.
_HARMLESS = frozenset(
    ".7z .aac .avi .avif .bmp .bz2 .csv .doc .docx .epub .flac .gif .gz .heic .heif .ico .ics "  # noqa: SIM905
    ".jpeg .jpg .json .log .m4a .m4b .m4v .md .mka .mkv .mov .mp3 .mp4 .odp .ods .odt .oga .ogg "
    ".ogv .opus .pdf .png .ppt .pptx .rar .rtf .tar .tgz .tif .tiff .tsv .txt .vcf .wav .weba "
    ".parquet .srt .vtt .webm .webp .xls .xlsx .xz .yaml .yml .zip".split()
)
# The extensions that fit each type told from the content, the usual one first.
_EXTENSIONS = {
    "image/png": (".png",),
    "image/jpeg": (".jpg", ".jpeg"),
    "image/gif": (".gif",),
    "image/webp": (".webp",),
    "image/avif": (".avif",),
    "image/heic": (".heic", ".heif"),
    "image/heif": (".heif", ".heic"),
    "application/pdf": (".pdf",),
    "application/gzip": (".gz", ".tgz"),
    "audio/wav": (".wav",),
    "audio/mpeg": (".mp3",),
    "audio/ogg": (".ogg", ".oga", ".ogv", ".opus"),
    "audio/flac": (".flac",),
    "audio/mp4": (".m4a", ".m4b", ".mp4"),
    "video/mp4": (".mp4", ".m4v", ".m4a", ".m4b", ".mov"),
    "video/quicktime": (".mov",),
    "video/x-msvideo": (".avi",),
    "video/webm": (".webm", ".weba"),
    "video/x-matroska": (".mkv", ".mka"),
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (".docx",),
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": (".xlsx",),
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": (".pptx",),
}


def _extension(head: bytes, filename: str) -> str:
    """Pick the extension by the content, or else by the client's name if that is harmless."""
    given = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    fitting = _EXTENSIONS.get(sniff_mime(head) or "")
    if fitting is None:  # text, a zip or a type that Karu can't tell
        return given if given in _HARMLESS else ""
    return given if given in fitting else fitting[0]


async def store_upload(
    upload: UploadFile, directory: str = "", *, disk: str | Disk | None = None
) -> str:
    """Store ``upload`` in ``directory`` under a random name and return its path.

    The client's filename is never used as the name, so uploads can't overwrite each other. The
    extension follows the content where Karu can tell the type. Otherwise only a known harmless
    one is kept from the client, so files that a browser would run get none. ``disk`` is a disk
    or the name of one, and the app's default disk if not given.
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
