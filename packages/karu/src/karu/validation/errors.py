"""ValidationError with old-input scrubbing and default sensitive field exclusions."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, get_origin

from pydantic import RootModel, Secret, SecretBytes
from pydantic import SecretStr as PydanticSecretStr

from karu._internal.annotations import (
    annotation_of,
    config_owner,
    field_infos,
    input_keys,
    iter_types,
    unwrap,
)
from karu._internal.errors import ValidationError as _BaseValidationError
from karu._internal.json import is_secret_type
from karu._internal.password_fields import PASSWORD_FIELDS, spelling

__all__ = [
    "DEFAULT_DONT_FLASH",
    "ValidationError",
    "has_secret_values",
    "model_dont_flash",
    "scrub_old_input",
]

DEFAULT_DONT_FLASH: frozenset[str] = PASSWORD_FIELDS | {"_method", "_token", "secret", "token"}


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
        #: Whether it is the query of a ``GET`` that failed, not a form sent from a page.
        self.of_query: bool = False
        super().__init__(errors, bag=bag, detail=detail)
        merged_headers: dict[str, str] = dict(headers) if headers else {}
        if precognitive:
            merged_headers["Precognition"] = "true"
        self.headers = merged_headers


def _is_secret(tp: Any) -> bool:
    pydantic_secrets = (PydanticSecretStr, SecretBytes, Secret)
    return is_secret_type(tp) or (isinstance(tp, type) and issubclass(tp, pydantic_secrets))


def _collect_model_secrets(
    tp: Any, outer: Any, excluded: set[str], seen: set[tuple[Any, Any]]
) -> None:
    """Add the names of a type's secret fields, by every name that a client can use."""
    seen.add((tp, outer))
    outer = config_owner(tp, outer)
    excluded |= _excluded_names(getattr(tp, "dont_flash", None) or ())
    infos = field_infos(tp, outer)
    parts = {name: list(iter_types(annotation_of(info))) for name, info in infos.items()}
    excluded |= _excluded_names(name for name in parts if any(map(_is_secret, parts[name])))
    secret_names = set(map(spelling, excluded))
    for name in parts:
        if spelling(name) in secret_names:
            for keys in input_keys(tp, name, infos[name], outer):
                excluded.add(next((k for k in reversed(keys) if isinstance(k, str)), name).lower())
    for part in {part for found in parts.values() for part in found if isinstance(part, type)}:
        if (part, outer) not in seen:
            _collect_model_secrets(part, outer, excluded, seen)


def model_dont_flash(model_cls: type[Any] | None) -> frozenset[str]:
    """Recursively collect DEFAULT_DONT_FLASH, dont_flash, aliases, and secret fields."""
    excluded = set(DEFAULT_DONT_FLASH)
    if model_cls is not None:
        seen: set[tuple[Any, Any]] = set()
        for part in iter_types(model_cls):
            if isinstance(part, type):
                _collect_model_secrets(part, None, excluded, seen)
    return _excluded_names(excluded)


def has_secret_values(tp: Any) -> bool:
    """Return True for a mapping of secrets, such as ``dict[str, SecretStr]``.

    The client chooses its keys, so there is no name to leave out of old input.
    """
    tp = unwrap(tp)
    if isinstance(tp, type) and issubclass(tp, RootModel):
        return has_secret_values(field_infos(tp)["root"].annotation)
    origin = get_origin(tp)
    is_mapping = isinstance(origin, type) and issubclass(origin, Mapping)
    return is_mapping and any(map(_is_secret, iter_types(tp)))


_SKIP: Any = object()


def _scrub_value(value: Any, excluded: frozenset[str]) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        kept = {
            str(key): _scrub_value(item, excluded)
            for key, item in value.items()
            if spelling(key) not in excluded
        }
        return {key: item for key, item in kept.items() if item is not _SKIP}
    if isinstance(value, list):
        items = (_scrub_value(item, excluded) for item in value)
        return [item for item in items if item is not _SKIP]
    return _SKIP  # secrets, and what JSON has no type for, such as files and bytes


def scrub_old_input(
    data: Mapping[str, Any],
    *,
    dont_flash: Iterable[str] | None = None,
    model_cls: type[Any] | None = None,
) -> dict[str, Any]:
    """Return a JSON-safe copy of input stripped of passwords, secrets, and dont_flash keys."""
    names = model_dont_flash(model_cls) | _excluded_names(dont_flash or ())
    return _scrub_value(data, frozenset(map(spelling, names)))
