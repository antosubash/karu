"""File and image upload validation rules inspecting real magic bytes."""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from karu.validation.rule import ValidationContext

__all__ = ["FileRule", "ImageRule", "sniff_mime"]


def sniff_mime(head: bytes) -> str | None:
    """Detect real MIME type from file magic bytes (never trusts filename extension alone)."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "application/zip"
    return None


async def _read_upload(value: Any) -> tuple[bytes, str]:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value), ""
    filename = str(getattr(value, "filename", "") or "")
    read = getattr(value, "read", None)
    if not callable(read):
        raise TypeError(f"Expected uploaded file or bytes, got {type(value).__name__}.")
    raw = read()
    if inspect.isawaitable(raw):
        raw = await raw
    seek = getattr(value, "seek", None)
    if callable(seek):
        res = seek(0)
        if inspect.isawaitable(res):
            await res
    return bytes(raw), filename


class FileRule:
    """Validate uploaded file size, magic-byte MIME type, and optional extension."""

    def __init__(
        self,
        *,
        max_bytes: int | None = None,
        mimes: Sequence[str] = (),
        extensions: Sequence[str] = (),
        message: str | None = None,
    ) -> None:
        self._max_bytes = max_bytes
        self._mimes = tuple(m.lower() for m in mimes)
        self._extensions = tuple(e.lower().lstrip(".") for e in extensions)
        self._message = message

    async def check(self, value: Any, ctx: ValidationContext) -> list[str]:
        if value is None:
            return []
        try:
            data, filename = await _read_upload(value)
        except TypeError:
            return [self._message or f"The {ctx.field_path} must be a valid file."]
        if not isinstance(value, (bytes, bytearray)) and filename == "" and not data:
            return []
        errors: list[str] = []
        if self._max_bytes is not None and len(data) > self._max_bytes:
            errors.append(
                self._message or f"The {ctx.field_path} must not exceed {self._max_bytes} bytes."
            )
        if self._mimes:
            detected = sniff_mime(data[:32])
            if detected is None or detected not in self._mimes:
                errors.append(
                    self._message
                    or f"The {ctx.field_path} must be a file of type: {', '.join(self._mimes)}."
                )
        if self._extensions and filename:
            ext = Path(filename).suffix.lower().lstrip(".")
            if ext not in self._extensions:
                errors.append(
                    self._message
                    or f"The {ctx.field_path} must have extension: {', '.join(self._extensions)}."
                )
        return errors


class ImageRule(FileRule):
    """Validate uploaded images using real magic bytes (JPEG, PNG, GIF, WebP)."""

    def __init__(
        self,
        *,
        max_bytes: int | None = None,
        mimes: Sequence[str] = ("image/jpeg", "image/png", "image/gif", "image/webp"),
        extensions: Sequence[str] = (),
        message: str | None = None,
    ) -> None:
        super().__init__(max_bytes=max_bytes, mimes=mimes, extensions=extensions, message=message)
