"""Safe storage attachment loader for Pydantic AI prompts."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from pathlib import PurePosixPath

from pydantic_ai.messages import BinaryContent

from karu._internal.callables import await_if_needed
from karu._internal.scope import require_app
from karu.ai._support import AIError
from karu.storage import normalize_storage_path

__all__ = [
    "DEFAULT_MAX_ATTACHMENT_BYTES",
    "DEFAULT_MAX_TEXT_CHARS",
    "storage_attachment",
]

DEFAULT_MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
DEFAULT_MAX_TEXT_CHARS = 32_000

_SAFE_TEXT_EXTENSIONS: dict[str, str] = {
    ".csv": "text/csv",
    ".json": "application/json",
    ".markdown": "text/markdown",
    ".md": "text/markdown",
    ".toml": "application/toml",
    ".txt": "text/plain",
    ".xml": "application/xml",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
}

_UNSAFE_TEXT_EXTENSIONS: dict[str, str] = {
    ".htm": "text/html",
    ".html": "text/html",
    ".svg": "image/svg+xml",
}

_DEFAULT_ALLOWED_MEDIA_TYPES: frozenset[str] = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "application/pdf",
        "audio/mpeg",
        "audio/wav",
        "audio/ogg",
        "audio/flac",
        "audio/mp4",
        "video/mp4",
        "text/plain",
        "text/markdown",
        "text/csv",
        "application/json",
        "application/xml",
        "application/yaml",
        "application/toml",
    }
)

_HTML_PREFIXES = ("<!doctype html", "<html", "<head", "<body", "<script")


def _is_valid_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _is_textual_media_type(media_type: str) -> bool:
    media = media_type.partition(";")[0].strip().lower()
    return media.startswith("text/") or media.endswith(("json", "xml", "yaml", "toml"))


def _sniff_media_type(header: bytes, path: str) -> str:
    """Sniff a MIME media type from magic bytes, falling back to safe UTF-8 text checks."""
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    if header.startswith(b"%PDF-"):
        return "application/pdf"
    if header.startswith(b"ID3") or (
        len(header) >= 2 and header[0] == 0xFF and header[1] in (0xFB, 0xF3, 0xF2)
    ):
        return "audio/mpeg"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return "audio/wav"
    if header.startswith(b"OggS"):
        return "audio/ogg"
    if header.startswith(b"fLaC"):
        return "audio/flac"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        if header[8:12] in (b"M4A ", b"M4B ", b"M4P "):
            return "audio/mp4"
        return "video/mp4"

    if b"\x00" in header:
        return "application/octet-stream"

    try:
        text = header.decode("utf-8")
    except UnicodeDecodeError:
        return "application/octet-stream"

    # Strip leading BOM/whitespace, XML declarations, HTML/XML comments, and DOCTYPE preambles.
    cursor = text.lstrip("\ufeff \t\r\n")
    lower_cursor = cursor.lower()
    while True:
        if lower_cursor.startswith("<!--"):
            end = lower_cursor.find("-->")
            if end == -1:
                break
            cursor = cursor[end + 3 :].lstrip(" \t\r\n")
            lower_cursor = cursor.lower()
        elif lower_cursor.startswith("<?"):
            end = lower_cursor.find("?>")
            if end == -1:
                break
            cursor = cursor[end + 2 :].lstrip(" \t\r\n")
            lower_cursor = cursor.lower()
        else:
            break

    if lower_cursor.startswith("<!doctype svg"):
        return "image/svg+xml"
    if lower_cursor.startswith(_HTML_PREFIXES):
        return "text/html"
    if lower_cursor.startswith("<!doctype"):
        end = lower_cursor.find(">")
        if end != -1:
            after_doc = cursor[end + 1 :].lstrip(" \t\r\n").lower()
            if after_doc.startswith("<svg"):
                return "image/svg+xml"
            if after_doc.startswith(_HTML_PREFIXES):
                return "text/html"
    if lower_cursor.startswith("<svg"):
        return "image/svg+xml"

    suffix = PurePosixPath(path).suffix.lower()
    if suffix in _UNSAFE_TEXT_EXTENSIONS:
        return _UNSAFE_TEXT_EXTENSIONS[suffix]
    return _SAFE_TEXT_EXTENSIONS.get(suffix, "text/plain")


async def storage_attachment(
    disk: str,
    path: str,
    *,
    allowed_disks: Sequence[str],
    max_bytes: int = DEFAULT_MAX_ATTACHMENT_BYTES,
    max_text_chars: int = DEFAULT_MAX_TEXT_CHARS,
    allowed_media_types: Sequence[str] | None = None,
    owner_check: Callable[[str, str], Awaitable[bool] | bool] | None = None,
) -> BinaryContent:
    """Load an attachment safely from a Karu storage disk as a Pydantic AI ``BinaryContent``.

    Enforces an explicit disk allowlist, storage path normalization, optional ownership check,
    pre-read and streaming byte caps, magic-byte media-type sniffing, and textual character caps.
    """
    if not _is_valid_positive_int(max_bytes):
        raise ValueError("max_bytes must be an integer >= 1.")
    if not _is_valid_positive_int(max_text_chars):
        raise ValueError("max_text_chars must be an integer >= 1.")
    if isinstance(allowed_disks, str | bytes) or not allowed_disks:
        raise AIError("allowed_disks must be a non-empty sequence of disk names.")
    if allowed_media_types is not None and isinstance(allowed_media_types, str | bytes):
        raise AIError("allowed_media_types must be a sequence of media type strings.")
    if not isinstance(disk, str) or disk not in allowed_disks:
        raise AIError(f"Storage disk {disk!r} is not allowed for AI attachments.")

    clean_path = normalize_storage_path(path)

    if owner_check is not None:
        permitted = await await_if_needed(owner_check(disk, clean_path))
        if not permitted:
            raise AIError("Access denied to storage attachment.")

    app = require_app("ai.storage_attachment()")
    storage_disk = app.storage.disk(disk)

    meta = await storage_disk.stat(clean_path)
    if meta.size > max_bytes:
        raise AIError(
            f"Storage attachment {clean_path!r} exceeds max_bytes ({meta.size} > {max_bytes})."
        )

    chunks: list[bytes] = []
    total_bytes = 0
    raw_stream = storage_disk.get_stream(clean_path)
    try:
        async for chunk in raw_stream:
            total_bytes += len(chunk)
            if total_bytes > max_bytes:
                raise AIError(
                    f"Storage attachment {clean_path!r} exceeds max_bytes ({max_bytes} bytes)."
                )
            chunks.append(chunk)
    finally:
        aclose = getattr(raw_stream, "aclose", None)
        if callable(aclose):
            await aclose()
    data = b"".join(chunks)

    media_type = _sniff_media_type(data, clean_path)
    if allowed_media_types is not None:
        allowed = frozenset(m.partition(";")[0].strip().lower() for m in allowed_media_types)
        if media_type not in allowed:
            raise AIError(f"Attachment media type {media_type!r} is not allowed.")
    elif media_type not in _DEFAULT_ALLOWED_MEDIA_TYPES:
        raise AIError(
            f"Attachment media type {media_type!r} is not allowed by default; "
            "pass allowed_media_types to opt in."
        )

    if _is_textual_media_type(media_type):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AIError(f"Textual attachment {clean_path!r} is not valid UTF-8.") from exc
        if len(text) > max_text_chars:
            raise AIError(
                f"Textual attachment {clean_path!r} exceeds max_text_chars "
                f"({len(text)} > {max_text_chars})."
            )

    return BinaryContent(data=data, media_type=media_type)
