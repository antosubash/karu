"""ValidationError with old-input scrubbing and default sensitive field exclusions."""

from __future__ import annotations

import typing
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, get_args, get_origin

from karu._internal.errors import ValidationError as _BaseValidationError
from karu._internal.json import SecretStr
from karu.crypt.types import Encrypted, Hidden

__all__ = [
    "DEFAULT_DONT_FLASH",
    "ValidationError",
    "model_dont_flash",
    "scrub_old_input",
]

DEFAULT_DONT_FLASH: frozenset[str] = frozenset(
    {
        "password",
        "password_confirmation",
        "current_password",
        "secret",
        "token",
    }
)


class ValidationError(_BaseValidationError):
    """HTTP 422 validation error carrying field messages, bag, scrubbed old input, and flags."""

    def __init__(
        self,
        errors: Mapping[str, Sequence[str]],
        *,
        bag: str = "default",
        detail: str | None = None,
        dont_flash: Iterable[str] | None = None,
        old_input: Mapping[str, Any] | None = None,
        precognitive: bool = False,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.dont_flash: frozenset[str] = (
            DEFAULT_DONT_FLASH
            if dont_flash is None
            else DEFAULT_DONT_FLASH | frozenset(str(k).lower() for k in dont_flash)
        )
        self.old_input: dict[str, Any] = (
            scrub_old_input(old_input, dont_flash=self.dont_flash) if old_input is not None else {}
        )
        self.precognitive: bool = precognitive
        super().__init__(errors, bag=bag, detail=detail)
        merged_headers: dict[str, str] = dict(headers) if headers else {}
        if precognitive:
            merged_headers["Precognition"] = "true"
        self.headers = merged_headers


def _annotation_is_secret(annotation: Any) -> bool:
    if annotation in (SecretStr, Hidden, Encrypted):
        return True
    origin = get_origin(annotation)
    if origin in (SecretStr, Hidden, Encrypted):
        return True
    if bool(getattr(annotation, "__karu_hidden__", False)):
        return True
    if bool(getattr(annotation, "__karu_refuse_json__", False)):
        return True
    if origin is not None:
        return any(_annotation_is_secret(arg) for arg in get_args(annotation))
    return False


def model_dont_flash(model_cls: type[Any] | None) -> frozenset[str]:
    """Collect DEFAULT_DONT_FLASH, class dont_flash, and SecretStr/Hidden/Encrypted fields."""
    excluded = set(DEFAULT_DONT_FLASH)
    if model_cls is None:
        return frozenset(excluded)
    extra = getattr(model_cls, "dont_flash", None)
    if extra is not None:
        for item in extra:
            excluded.add(str(item).lower())
    try:
        hints = typing.get_type_hints(model_cls, include_extras=True)
    except Exception:
        hints = getattr(model_cls, "__annotations__", {}) or {}
    for field_name, ann in hints.items():
        if _annotation_is_secret(ann):
            excluded.add(str(field_name).lower())
    return frozenset(excluded)


def _is_secret_value(value: Any) -> bool:
    if isinstance(value, (SecretStr, Hidden, Encrypted)):
        return True
    return bool(
        getattr(type(value), "__karu_hidden__", False)
        or getattr(type(value), "__karu_refuse_json__", False)
    )


def _scrub_value(value: Any, excluded: frozenset[str]) -> Any:
    if _is_secret_value(value):
        return None
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            k_str = str(key)
            if k_str.lower() in excluded or _is_secret_value(item):
                continue
            cleaned = _scrub_value(item, excluded)
            if cleaned is not _SKIP:
                out[k_str] = cleaned
        return out
    if isinstance(value, list):
        items: list[Any] = []
        for item in value:
            if _is_secret_value(item):
                continue
            cleaned = _scrub_value(item, excluded)
            if cleaned is not _SKIP:
                items.append(cleaned)
        return items
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    # Drop non-JSON primitives such as UploadFile / bytes from flashed old input.
    return _SKIP


_SKIP = object()


def scrub_old_input(
    data: Mapping[str, Any],
    *,
    dont_flash: Iterable[str] | None = None,
    model_cls: type[Any] | None = None,
) -> dict[str, Any]:
    """Return a JSON-safe copy of input stripped of passwords, secrets, and dont_flash keys."""
    excluded = set(model_dont_flash(model_cls))
    if dont_flash is not None:
        excluded.update(str(k).lower() for k in dont_flash)
    frozen = frozenset(excluded)
    cleaned = _scrub_value(data, frozen)
    return cleaned if isinstance(cleaned, dict) else {}
