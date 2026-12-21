"""File and image upload validation rules inspecting real magic bytes."""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any

from pydantic import PlainValidator
from starlette.datastructures import UploadFile

from karu.validation._mime import SNIFF_BYTES, sniff_mime
from karu.validation.rule import ValidationContext

__all__ = ["FileRule", "ImageRule", "UploadFile", "UploadedFile", "sniff_mime"]


def _ensure_upload(value: Any) -> UploadFile:
    if not isinstance(value, UploadFile):
        raise ValueError("The value must be an uploaded file.")
    return value


UploadedFile = Annotated[UploadFile, PlainValidator(_ensure_upload)]
"""Pydantic field type for multipart uploads (no ``arbitrary_types_allowed`` needed)."""


def _mime_allowed(detected: str | None, allowed: tuple[str, ...]) -> bool:
    if detected is None:
        return False
    return detected in allowed or (detected.startswith("text/") and "text/plain" in allowed)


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
            text = any(m.startswith("text/") for m in self._mimes)
            detected = sniff_mime(data[:SNIFF_BYTES], filename=filename, text=text)
            if not _mime_allowed(detected, self._mimes):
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
