"""ValidationError with old-input scrubbing and default sensitive field exclusions."""

from __future__ import annotations

import dataclasses
import typing
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, get_args, get_origin

from pydantic import AliasChoices, AliasPath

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
        "_method",
        "_token",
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


def _alias_names(field_name: str, field_info: Any) -> set[str]:
    names: set[str] = {str(field_name).lower()}
    if field_info is None:
        return names
    alias = getattr(field_info, "alias", None)
    if isinstance(alias, str) and alias:
        names.add(alias.lower())
    val_alias = getattr(field_info, "validation_alias", None)
    _collect_alias_obj(val_alias, names)
    return names


def _collect_alias_obj(obj: Any, out: set[str]) -> None:
    if isinstance(obj, str) and obj:
        out.add(obj.lower())
    elif isinstance(obj, AliasPath) and obj.path:
        out.add(str(obj.path[-1]).lower())
    elif isinstance(obj, AliasChoices):
        for choice in obj.choices:
            _collect_alias_obj(choice, out)


def _iter_nested_types(annotation: Any) -> Iterable[type[Any]]:
    if isinstance(annotation, type):
        yield annotation
        return
    origin = get_origin(annotation)
    if origin is not None:
        if isinstance(origin, type):
            yield origin
        for arg in get_args(annotation):
            yield from _iter_nested_types(arg)


def _collect_model_secrets(
    model_cls: type[Any],
    excluded: set[str],
    seen: set[type[Any]],
) -> None:
    if model_cls in seen:
        return
    seen.add(model_cls)

    extra = getattr(model_cls, "dont_flash", None)
    if extra is not None:
        for item in extra:
            excluded.add(str(item).lower())

    model_fields = getattr(model_cls, "model_fields", None)
    if isinstance(model_fields, Mapping):
        for field_name, info in model_fields.items():
            names = _alias_names(str(field_name), info)
            if str(field_name).lower() in excluded:
                excluded.update(names)
            ann = getattr(info, "annotation", None)
            if _annotation_is_secret(ann):
                excluded.update(names)
            for nested in _iter_nested_types(ann):
                if isinstance(
                    getattr(nested, "model_fields", None), Mapping
                ) or dataclasses.is_dataclass(nested):
                    _collect_model_secrets(nested, excluded, seen)

    if dataclasses.is_dataclass(model_cls):
        try:
            dc_hints = typing.get_type_hints(model_cls, include_extras=True)
        except Exception:
            dc_hints = getattr(model_cls, "__annotations__", {}) or {}
        for f in dataclasses.fields(model_cls):
            ann = dc_hints.get(f.name, f.type)
            if _annotation_is_secret(ann):
                excluded.add(f.name.lower())
            for nested in _iter_nested_types(ann):
                if isinstance(
                    getattr(nested, "model_fields", None), Mapping
                ) or dataclasses.is_dataclass(nested):
                    _collect_model_secrets(nested, excluded, seen)

    try:
        hints = typing.get_type_hints(model_cls, include_extras=True)
    except Exception:
        hints = getattr(model_cls, "__annotations__", {}) or {}
    for field_name, ann in hints.items():
        if _annotation_is_secret(ann):
            excluded.add(str(field_name).lower())
        for nested in _iter_nested_types(ann):
            if nested is not model_cls and (
                isinstance(getattr(nested, "model_fields", None), Mapping)
                or dataclasses.is_dataclass(nested)
            ):
                _collect_model_secrets(nested, excluded, seen)


def model_dont_flash(model_cls: type[Any] | None) -> frozenset[str]:
    """Recursively collect DEFAULT_DONT_FLASH, dont_flash, aliases, and secret fields."""
    excluded = set(DEFAULT_DONT_FLASH)
    if model_cls is None:
        return frozenset(excluded)
    _collect_model_secrets(model_cls, excluded, set())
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
