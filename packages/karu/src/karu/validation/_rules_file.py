"""File and image upload validation rules inspecting real magic bytes."""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any

from pydantic import PlainValidator, WithJsonSchema
from starlette.datastructures import UploadFile

from karu.i18n._translate import tr, trn
from karu.validation._mime import SNIFF_BYTES, sniff_mime
from karu.validation.rule import ValidationContext

__all__ = ["FileRule", "ImageRule", "UploadFile", "UploadedFile", "sniff_mime"]


def _ensure_upload(value: Any) -> UploadFile:
    if not isinstance(value, UploadFile):
        raise ValueError(tr("The value must be an uploaded file."))
    return value


UploadedFile = Annotated[
    UploadFile,
    PlainValidator(_ensure_upload),
    WithJsonSchema({"type": "string", "format": "binary"}),
]
"""Pydantic field type for multipart uploads (no ``arbitrary_types_allowed`` needed)."""


def _mime_allowed(detected: str | None, allowed: tuple[str, ...]) -> bool:
    if detected is None:
        return False
    return detected in allowed


async def _read_bounded(read: Any, limit: int | None) -> bytes:
    if limit is not None:
        try:
            raw = read(limit)
        except TypeError:
            raw = read()
    else:
        raw = read()
    if inspect.isawaitable(raw):
        raw = await raw
    return bytes(raw)


async def _read_upload(value: Any, *, max_bytes: int | None = None) -> tuple[bytes, str, int]:
    if isinstance(value, (bytes, bytearray)):
        raw_bytes = bytes(value)
        return raw_bytes, "", len(raw_bytes)
    filename = str(getattr(value, "filename", "") or "")
    read = getattr(value, "read", None)
    if not callable(read):
        raise TypeError(f"Expected uploaded file or bytes, got {type(value).__name__}.")
    reported_size = getattr(value, "size", None)
    has_reported = (
        isinstance(reported_size, int)
        and not isinstance(reported_size, bool)
        and reported_size >= 0
    )
    if max_bytes is not None and has_reported and reported_size > max_bytes:
        data = await _read_bounded(read, SNIFF_BYTES)
        total_size = reported_size
    elif max_bytes is not None:
        data = await _read_bounded(read, max(max_bytes + 1, SNIFF_BYTES))
        total_size = len(data)
    else:
        data = await _read_bounded(read, None)
        total_size = len(data)
    seek = getattr(value, "seek", None)
    if callable(seek):
        res = seek(0)
        if inspect.isawaitable(res):
            await res
    return data, filename, total_size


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
            data, filename, total_size = await _read_upload(value, max_bytes=self._max_bytes)
        except TypeError:
            return [self._message or tr("The {field} must be a valid file.", field=ctx.label)]
        if not isinstance(value, (bytes, bytearray)) and filename == "" and total_size == 0:
            return []
        errors: list[str] = []
        if self._max_bytes is not None and total_size > self._max_bytes:
            errors.append(
                self._message
                or trn(
                    "The {field} must not exceed {n} byte.",
                    "The {field} must not exceed {n} bytes.",
                    self._max_bytes,
                    field=ctx.label,
                )
            )
        if self._mimes:
            text = any(m.startswith("text/") for m in self._mimes)
            detected = sniff_mime(data[:SNIFF_BYTES], filename=filename, text=text)
            if not _mime_allowed(detected, self._mimes):
                errors.append(
                    self._message
                    or tr(
                        "The {field} must be a file of type: {types}.",
                        field=ctx.label,
                        types=", ".join(self._mimes),
                    )
                )
        if self._extensions:
            ext = Path(filename).suffix.lower().lstrip(".") if filename else ""
            if ext not in self._extensions:
                errors.append(
                    self._message
                    or tr(
                        "The {field} must have extension: {extensions}.",
                        field=ctx.label,
                        extensions=", ".join(self._extensions),
                    )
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
