"""Pydantic error formatting, message/label hooks, and Phase 0 authorize helper."""

from __future__ import annotations

import inspect
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from karu._internal.errors import ForbiddenError
from karu.i18n._pydantic import translate_pydantic
from karu.i18n._translate import tr
from karu.validation._typed import strip_union_labels
from karu.validation.rule import FieldError, FieldRule

__all__ = [
    "call_hook",
    "extract_pydantic_errors",
    "field_label",
    "model_labels",
    "model_rules",
    "path_has_failed",
    "run_phase_0",
    "to_plain_mapping",
]


# The errors that a parent usually gets once its own fields have passed.
_RAISED_AFTER_FIELDS = frozenset({"value_error", "assertion_error", "too_short"})


def format_loc(cls: Any, loc: Sequence[int | str]) -> str:
    return ".".join(strip_union_labels(cls, loc)) or "__root__"


def path_has_failed(path: str, failed_paths: Collection[str]) -> bool:
    if path in failed_paths or "__root__" in failed_paths:
        return True
    parts = path.split(".")
    return any(".".join(parts[:end]) in failed_paths for end in range(1, len(parts)))


def call_hook(cls: type[Any], name: str) -> Any:
    hook = getattr(cls, name, None)
    return hook() if callable(hook) else None


def model_rules(cls: type[Any]) -> list[FieldRule]:
    """Return the rules from the model's ``rules()`` hook, refusing any that would be ignored."""
    if not callable(getattr(cls, "rules", None)):
        return []
    result = call_hook(cls, "rules")
    if isinstance(result, Iterable) and not isinstance(result, (str, Mapping)):
        rules = list(result)
        if all(isinstance(rule, FieldRule) for rule in rules):
            return rules
    raise TypeError(f"{cls.__name__}.rules() must return field(...) rules, got {result!r}.")


def model_labels(cls: Any) -> Mapping[str, str]:
    """Return the names that the model's ``labels()`` hook gives its fields."""
    labels = call_hook(cls, "labels")
    return labels if isinstance(labels, Mapping) else {}


def field_label(labels: Mapping[str, str], path: str) -> str:
    return labels.get(path, path)


def _apply_overrides(
    field_path: str,
    err_type: str,
    default_msg: str,
    messages: Mapping[str, str],
    labels: Mapping[str, str],
) -> str:
    for key in (f"{field_path}.{err_type}", field_path, err_type):
        if key in messages:
            return messages[key].replace(":attribute", field_label(labels, field_path))
    if (label := labels.get(field_path)) is not None:
        return tr("The {field} field: {message}", field=label, message=default_msg)
    return default_msg


def extract_pydantic_errors(
    exc: PydanticValidationError,
    cls: type[Any],
) -> tuple[dict[str, list[str]], set[str]]:
    """Return messages by path, and the paths whose nested fields may not have been checked."""
    raw_messages = call_hook(cls, "messages")
    messages = raw_messages if isinstance(raw_messages, Mapping) else {}
    labels = model_labels(cls)
    errors: dict[str, list[str]] = {}
    unchecked: set[str] = set()
    for err in exc.errors(include_url=False):
        raw_loc = err.get("loc", ())
        path = format_loc(cls, raw_loc)
        field_err = (err.get("ctx") or {}).get("error")
        if err["type"] not in _RAISED_AFTER_FIELDS:
            unchecked.add(path)
        if isinstance(field_err, FieldError):
            path = field_err.field if path == "__root__" else f"{path}.{field_err.field}"
        raw_msg = str(err.get("msg", "Invalid value."))
        for prefix in ("Value error, ", "Assertion failed, "):
            if raw_msg.startswith(prefix):
                raw_msg = raw_msg[len(prefix) :]
                break
        else:
            raw_msg = translate_pydantic(str(err.get("type", "")), err.get("ctx"), raw_msg)
        msg = _apply_overrides(
            path,
            str(err.get("type", "")),
            raw_msg,
            messages,
            labels,
        )
        messages_at_path = errors.setdefault(path, [])
        if msg not in messages_at_path:
            messages_at_path.append(msg)
    return errors, unchecked


async def run_phase_0(cls: type[Any], request: Any) -> None:
    authorize = getattr(cls, "authorize", None)
    if not callable(authorize):
        return
    result = authorize(request)
    if inspect.isawaitable(result):
        result = await result
    if result is None:
        raise TypeError(f"{cls.__name__}.authorize() returned None; must explicitly return bool.")
    if not isinstance(result, bool):
        raise TypeError(
            f"{cls.__name__}.authorize() must return bool, got {type(result).__name__}."
        )
    if not result:
        raise ForbiddenError("This action is unauthorized.")


def to_plain_mapping(validated: Any) -> Mapping[str, Any]:
    """Return a validated model's fields by name, or ``{}`` when it has none."""
    if isinstance(validated, Mapping):
        return validated
    if hasattr(validated, "model_dump") and callable(validated.model_dump):
        dumped = validated.model_dump(mode="python", by_alias=False)
        if isinstance(dumped, Mapping):
            return dumped
    if hasattr(validated, "__dataclass_fields__"):
        return {name: getattr(validated, name) for name in validated.__dataclass_fields__}
    return {}
