"""Pydantic error formatting, message/label hooks, and Phase 0 authorize helper."""

from __future__ import annotations

import inspect
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any, get_args

from pydantic import ValidationError as PydanticValidationError
from pydantic_core.core_schema import ErrorType

from karu._internal.errors import ForbiddenError
from karu.i18n._pydantic import translate_pydantic
from karu.i18n._translate import tr
from karu.validation._moments import Problem
from karu.validation._typed import strip_union_labels
from karu.validation.rule import FieldError, FieldRule

__all__ = [
    "call_hook",
    "extract_pydantic_errors",
    "field_name",
    "is_blank_error",
    "model_labels",
    "model_rules",
    "path_has_failed",
    "problem_message",
    "run_phase_0",
]


# The errors that a parent usually gets once its own fields have passed.
_RAISED_AFTER_FIELDS = frozenset({"value_error", "assertion_error", "too_short"})
# Besides the types ending in "_type", what Pydantic answers to a ``None``.
_REFUSE_NONE = frozenset({"enum", "literal_error"})


# Pydantic's own messages, which say "Input ..." without naming a field.
_PYDANTIC_WORDED = frozenset(get_args(ErrorType)) - {"value_error", "assertion_error"}


def field_name(path: str) -> str:
    """Return how a message names a field that has no label: ``first_name`` as "first name"."""
    return path if path.startswith("__") else path.replace("_", " ")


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


def is_blank_error(err_type: str, value: Any) -> bool:
    """Return True if the error only says that a value is missing or empty."""
    if err_type == "missing":
        return True
    return value is None and (err_type.endswith("_type") or err_type in _REFUSE_NONE)


def problem_message(cls: Any, problem: Problem) -> str:
    """Return the message for a value that Karu refuses."""
    path, kind, value = problem.path, problem.kind, problem.value
    labels = model_labels(cls)
    raw = call_hook(cls, "messages")
    messages = raw if isinstance(raw, Mapping) else {}
    named = labels.get(path) or field_name(path)
    for key in (f"{path}.{kind}", path, kind):
        if key in messages:
            return messages[key].replace(":attribute", named)
    if kind == "timezone_aware":
        return tr(
            "The {field} field must include a time zone, such as 2026-05-01T09:00:00Z.",
            field=named,
        )
    if kind == "skipped_time":
        return tr(
            "The {field} field: {time} does not exist on {date}, because the clocks go forward.",
            field=named,
            time=f"{value:%H:%M}",
            date=value.date().isoformat(),
        )
    if kind == "nul_character":
        return tr("The {field} field must not contain a NUL character.", field=named)
    return tr("The {field} field is out of range.", field=named)


def _plain_message(err_type: str, path: str, field: str) -> str | None:
    """Return Karu's own words where Pydantic's would say "Input" or speak of parsing."""
    match err_type:
        case "int_type" | "int_parsing" | "int_parsing_size" | "int_from_float":
            return tr("The {field} field must be a whole number.", field=field)
        case "float_type" | "float_parsing" | "decimal_type" | "decimal_parsing":
            return tr("The {field} field must be a number.", field=field)
        case "bool_type" | "bool_parsing":
            return tr("The {field} field must be true or false.", field=field)
        case "date_type" | "date_parsing" | "date_from_datetime_parsing":
            return tr("The {field} field must be a date.", field=field)
        case "datetime_type" | "datetime_parsing" | "datetime_from_date_parsing":
            return tr("The {field} field must be a date and time.", field=field)
        case "time_type" | "time_parsing":
            return tr("The {field} field must be a time.", field=field)
        case "string_type":
            return tr("The {field} field must be text.", field=field)
        case "list_type" | "set_type" | "frozen_set_type" | "tuple_type" | "deque_type":
            return tr("The {field} field must be a list.", field=field)
        case "uuid_type" | "uuid_parsing":
            return tr("The {field} field must be a UUID.", field=field)
        case "model_type" | "model_attributes_type" | "dataclass_type" | "dict_type" if (
            path == "__root__"
        ):
            return tr("The input must be an object.")
        case "model_type" | "model_attributes_type" | "dataclass_type" | "dict_type":
            return tr("The {field} field must be an object.", field=field)
        case _:
            return None


def _apply_overrides(
    field_path: str,
    err_type: str,
    default_msg: str,
    messages: Mapping[str, str],
    labels: Mapping[str, str],
    *,
    blank: bool,
) -> str:
    label = labels.get(field_path)
    for key in (f"{field_path}.{err_type}", field_path, err_type):
        if key in messages:
            return messages[key].replace(":attribute", label or field_name(field_path))
    if blank:
        return tr("The {field} field is required.", field=label or field_name(field_path))
    named = label or field_name(field_path)
    if plain := _plain_message(err_type, field_path, named):
        return plain
    if label is None and (field_path == "__root__" or err_type not in _PYDANTIC_WORDED):
        return default_msg  # an app's own sentence, or about the input as a whole
    return tr("The {field} field: {message}", field=named, message=default_msg)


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
            blank=bool(raw_loc) and is_blank_error(err["type"], err.get("input")),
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
