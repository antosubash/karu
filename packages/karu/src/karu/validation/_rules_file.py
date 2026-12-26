"""File and image upload validation rules inspecting real magic bytes."""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any

from pydantic import PlainValidator, WithJsonSchema
from pydantic_core import PydanticCustomError
from starlette.datastructures import UploadFile

from karu.i18n._translate import tr
from karu.number.format import file_size
from karu.validation._mime import SNIFF_BYTES, sniff_mime
from karu.validation.rule import ValidationContext

__all__ = ["FileRule", "ImageRule", "UploadFile", "UploadedFile", "sniff_mime"]


def _ensure_upload(value: Any) -> UploadFile:
    if value is None:  # an error that reads as "the field is required"
        message = tr("The value must be an uploaded file.")
        raise PydanticCustomError("file_type", "{message}", {"message": message})
    if not isinstance(value, UploadFile):
        raise ValueError(tr("The value must be an uploaded file."))
    return value


UploadedFile = Annotated[
    UploadFile,
    PlainValidator(_ensure_upload),
    WithJsonSchema({"type": "string", "format": "binary"}),
]
"""Pydantic field type for multipart uploads (no ``arbitrary_types_allowed`` needed)."""


def _size(limit: int) -> str:
    """Return a limit in the units that it was written in, so 8_000_000 is "8 MB"."""
    decimal = limit % 1000 == 0 and limit % 1024**2 != 0
    return file_size(limit, max_precision=2, decimal=decimal)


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
    if isinstance(reported_size, int) and not isinstance(reported_size, bool):
        # Multipart uploads know their size, so only the bytes that show the type are read.
        data = await _read_bounded(read, SNIFF_BYTES)
        total_size = reported_size
    else:
        limit = None if max_bytes is None else max(max_bytes + 1, SNIFF_BYTES)
        data = await _read_bounded(read, limit)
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

    @property
    def mimes(self) -> tuple[str, ...]:
        """Allowed MIME types (lowercased)."""
        return self._mimes

    @property
    def extensions(self) -> tuple[str, ...]:
        """Allowed file extensions without leading dots (lowercased)."""
        return self._extensions

    @property
    def accept(self) -> str:
        """HTML ``accept`` attribute value derived from configured MIMEs and extensions."""
        exts = tuple(f".{ext}" for ext in self._extensions if ext)
        return ",".join((*self._mimes, *exts))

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
                or tr(
                    "The {field} must not exceed {size}.",
                    field=ctx.label,
                    size=_size(self._max_bytes),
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

    DEFAULT_MIMES: tuple[str, ...] = ("image/jpeg", "image/png", "image/gif", "image/webp")

    def __init__(
        self,
        *,
        max_bytes: int | None = None,
        mimes: Sequence[str] = DEFAULT_MIMES,
        extensions: Sequence[str] = (),
        message: str | None = None,
    ) -> None:
        super().__init__(max_bytes=max_bytes, mimes=mimes, extensions=extensions, message=message)

    @property
    def accept(self) -> str:
        """Return ``image/*`` for the default image MIMEs, or the explicit MIME/extension list."""
        if not self._extensions and frozenset(self._mimes) == frozenset(self.DEFAULT_MIMES):
            return "image/*"
        return super().accept
