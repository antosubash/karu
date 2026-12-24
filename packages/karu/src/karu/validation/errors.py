"""ValidationError with old-input scrubbing and default sensitive field exclusions."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pydantic import Secret, SecretBytes
from pydantic import SecretStr as PydanticSecretStr

from karu._internal.errors import ValidationError as _BaseValidationError
from karu._internal.passwords import PASSWORD_FIELDS
from karu.crypt.types import Encrypted, Hidden
from karu.validation._typed import declared_fields, field_input_keys, iter_types

__all__ = [
    "DEFAULT_DONT_FLASH",
    "ValidationError",
    "model_dont_flash",
    "scrub_old_input",
]

DEFAULT_DONT_FLASH: frozenset[str] = frozenset(
    {
        "_method",
        "_token",
        "secret",
        "token",
        *PASSWORD_FIELDS,
    }
)


def _excluded_names(names: Iterable[str]) -> frozenset[str]:
    """Return the names to drop: each one, and the field that confirms it."""
    lowered = {str(name).lower() for name in ([names] if isinstance(names, str) else names)}
    return frozenset(lowered | {f"{name}_confirmation" for name in lowered})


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
        self.dont_flash: frozenset[str] = DEFAULT_DONT_FLASH | _excluded_names(dont_flash or ())
        self.old_input: dict[str, Any] = (
            scrub_old_input(old_input, dont_flash=self.dont_flash) if old_input is not None else {}
        )
        self.precognitive: bool = precognitive
        super().__init__(errors, bag=bag, detail=detail)
        merged_headers: dict[str, str] = dict(headers) if headers else {}
        if precognitive:
            merged_headers["Precognition"] = "true"
        self.headers = merged_headers


_SECRET_TYPES = (PydanticSecretStr, SecretBytes, Secret, Hidden, Encrypted)


def _is_secret_type(tp: Any) -> bool:
    if isinstance(tp, type) and issubclass(tp, _SECRET_TYPES):
        return True
    return bool(getattr(tp, "__karu_hidden__", False) or getattr(tp, "__karu_refuse_json__", False))


def _collect_model_secrets(model_cls: Any, excluded: set[str], seen: set[Any]) -> None:
    seen.add(model_cls)
    excluded |= _excluded_names(getattr(model_cls, "dont_flash", None) or ())
    for name, annotation in declared_fields(model_cls).items():
        parts = list(iter_types(annotation))
        if name.lower() in excluded or any(_is_secret_type(part) for part in parts):
            excluded.add(name.lower())
            for keys in field_input_keys(model_cls, name):
                excluded.add(next(k for k in reversed(keys) if isinstance(k, str)).lower())
        for part in parts:
            if isinstance(part, type) and part not in seen:
                _collect_model_secrets(part, excluded, seen)


def model_dont_flash(model_cls: type[Any] | None) -> frozenset[str]:
    """Recursively collect DEFAULT_DONT_FLASH, dont_flash, aliases, and secret fields."""
    excluded = set(DEFAULT_DONT_FLASH)
    if model_cls is not None:
        seen: set[Any] = set()
        for part in iter_types(model_cls):
            _collect_model_secrets(part, excluded, seen)
    return _excluded_names(excluded)


def _scrub_value(value: Any, excluded: frozenset[str]) -> Any:
    if _is_secret_type(type(value)):
        return None
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            k_str = str(key)
            if k_str.lower() in excluded or _is_secret_type(type(item)):
                continue
            cleaned = _scrub_value(item, excluded)
            if cleaned is not _SKIP:
                out[k_str] = cleaned
        return out
    if isinstance(value, list):
        items: list[Any] = []
        for item in value:
            if _is_secret_type(type(item)):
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
    cleaned = _scrub_value(data, model_dont_flash(model_cls) | _excluded_names(dont_flash or ()))
    return cleaned if isinstance(cleaned, dict) else {}
