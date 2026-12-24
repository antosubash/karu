"""Content-based MIME detection from magic bytes (filename extensions are never trusted alone)."""

from __future__ import annotations

import codecs
import re
import struct
from collections.abc import Iterator
from pathlib import PurePath

__all__ = ["SNIFF_BYTES", "sniff_mime"]

SNIFF_BYTES = 65536
"""How many leading bytes ``FileRule`` passes to ``sniff_mime`` (enough for OOXML entry names)."""

_OOXML = (
    (b"word", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    (b"xl", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    (b"ppt", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
)
_FTYP_BRANDS = {
    b"qt  ": "video/quicktime",
    b"M4A ": "audio/mp4",
    b"avif": "image/avif",
    b"avis": "image/avif",
    b"heic": "image/heic",
    b"heix": "image/heic",
    b"mif1": "image/heif",
}
_TEXT_BY_EXTENSION = {
    "csv": "text/csv",
    "tsv": "text/tab-separated-values",
    "md": "text/markdown",
    "markdown": "text/markdown",
    "html": "text/html",
    "htm": "text/html",
    "svg": "image/svg+xml",
    "xml": "application/xml",
    "js": "text/javascript",
    "mjs": "text/javascript",
}
_HTML_PREFIXES = (
    b"<html",
    b"<head",
    b"<body",
    b"<script",
    b"<iframe",
)
_DOCTYPE_HTML_RE = re.compile(rb"<!doctype[ \t\n\r\f]+html(?:[ \t\n\r>/]|$)")
_ZIP_ENTRY = struct.Struct("<4sHHHHHIIIHH")
_TAG_DELIMS = frozenset(b" \t\n\r>/")
_TEXT_CONTROL_OK = frozenset(b"\t\n\r\f\x1b")


def _zip_entry_names(head: bytes) -> Iterator[bytes]:
    """Yield the names in a zip, but not those in a zip that is stored inside it."""
    start = 0
    while start >= 0 and len(head) >= start + _ZIP_ENTRY.size:
        header = _ZIP_ENTRY.unpack_from(head, start)
        signature, flags, size, name_length, extra_length = (header[i] for i in (0, 2, 7, 9, 10))
        if signature != b"PK\x03\x04":
            return
        name_end = start + _ZIP_ENTRY.size + name_length
        yield head[start + _ZIP_ENTRY.size : name_end]
        start = name_end + extra_length + size
        if size == 0xFFFFFFFF:  # the ZIP64 format has it elsewhere
            start = head.find(b"PK\x03\x04", name_end + extra_length)
        elif flags & 0x08:  # written as a stream, with the size after the content
            start = head.find(b"PK\x03\x04", start)


def _sniff_zip(head: bytes) -> str:
    if head[30:38] == b"mimetype":
        declared = head[38:120].split(b"PK", 1)[0]
        if declared.startswith(b"application/vnd.oasis.opendocument."):
            return declared.decode("ascii", "replace")
    names = list(_zip_entry_names(head))
    # Excel writes [Content_Types].xml first and openpyxl last, but both name a package part early.
    if any(name.startswith((b"[Content_Types].xml", b"_rels/", b"docProps/")) for name in names):
        folders = {name.partition(b"/")[0] for name in names}
        for folder, mime in _OOXML:
            if folder in folders:
                return mime
    return "application/zip"


def _matches_tag_prefix(lower: bytes, prefix: bytes) -> bool:
    if not lower.startswith(prefix):
        return False
    return len(lower) == len(prefix) or lower[len(prefix)] in _TAG_DELIMS


def _sniff_markup(head: bytes) -> str | None:
    stripped = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    saw_comment = False
    while stripped.startswith(b"<!--"):
        end = stripped.find(b"-->", 4)
        if end == -1:
            return "text/html"
        saw_comment = True
        stripped = stripped[end + 3 :].lstrip()
    if not stripped.startswith(b"<"):
        return "text/html" if saw_comment else None
    prefix = stripped[:512].lower()
    if _DOCTYPE_HTML_RE.match(prefix) or any(
        _matches_tag_prefix(prefix, p) for p in _HTML_PREFIXES
    ):
        return "text/html"
    if _matches_tag_prefix(prefix, b"<svg"):
        return "image/svg+xml"
    if _matches_tag_prefix(prefix, b"<?xml"):
        return "image/svg+xml" if b"<svg" in stripped.lower() else "application/xml"
    return "text/html" if saw_comment else None


def _sniff_magic(head: bytes) -> str | None:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(head) >= 12 and head[:4] == b"RIFF":
        return {b"WEBP": "image/webp", b"WAVE": "audio/wav", b"AVI ": "video/x-msvideo"}.get(
            head[8:12]
        )
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return _sniff_zip(head)
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return _FTYP_BRANDS.get(head[8:12], "video/mp4")
    if head.startswith(b"\x1aE\xdf\xa3"):
        return "video/webm" if b"webm" in head[:64] else "video/x-matroska"
    if head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio/mpeg"
    if head.startswith(b"OggS"):
        return "audio/ogg"
    if head.startswith(b"fLaC"):
        return "audio/flac"
    if head.startswith(b"\x1f\x8b"):
        return "application/gzip"
    return _sniff_markup(head)


def _looks_like_text(head: bytes) -> bool:
    if not head or b"\x00" in head:
        return False
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    try:
        decoder.decode(head, final=False)  # tolerate a multi-byte char cut at the end
    except UnicodeDecodeError:
        return False
    controls = sum(1 for b in head if b < 0x20 and b not in _TEXT_CONTROL_OK)
    return controls * 100 <= len(head)


def sniff_mime(head: bytes, *, filename: str | None = None, text: bool = False) -> str | None:
    """Detect the real MIME type of an upload from its leading bytes.

    Recognises images (png/jpeg/gif/webp/avif/heic/svg), markup (html/xml), pdf, zip and
    zip-based documents (docx/xlsx/pptx/OpenDocument), mp4/quicktime/webm/mkv/avi,
    mp3/wav/ogg/flac and gzip. Plain text has no magic bytes, so it is only reported when
    ``text=True``: UTF-8 without NUL bytes is ``text/plain``, refined by ``filename``
    extension to ``text/csv``, ``text/tab-separated-values``, ``text/markdown``,
    ``text/html``, ``image/svg+xml``, ``application/xml``, or ``text/javascript``.
    """
    detected = _sniff_magic(head)
    if detected is not None or not text or not _looks_like_text(head):
        return detected
    ext = PurePath(filename or "").suffix.lower().lstrip(".")
    return _TEXT_BY_EXTENSION.get(ext, "text/plain")
