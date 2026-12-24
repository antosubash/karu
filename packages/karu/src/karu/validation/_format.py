"""Pydantic error formatting, message/label hooks, and Phase 0 authorize helper."""

from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from karu._internal.errors import ForbiddenError
from karu.i18n._pydantic import translate_pydantic
from karu.i18n._translate import tr

__all__ = [
    "call_hook",
    "extract_pydantic_errors",
    "field_label",
    "model_labels",
    "path_has_failed",
    "run_phase_0",
    "to_plain_mapping",
]


def _is_internal_union_branch(part: str) -> bool:
    return part == "is-instance[Sometimes]" or part.startswith(
        ("function-after[Sometimes(", "function-after[Sometimes,")
    )


def format_loc(loc: Sequence[int | str]) -> str:
    cleaned = [str(part) for part in loc if not _is_internal_union_branch(str(part))]
    return ".".join(cleaned) if cleaned else "__root__"


def path_has_failed(path: str, failed_paths: set[str]) -> bool:
    if path in failed_paths or "__root__" in failed_paths:
        return True
    parts = path.split(".")
    return any(".".join(parts[:end]) in failed_paths for end in range(1, len(parts)))


def call_hook(cls: type[Any], name: str) -> Any:
    hook = getattr(cls, name, None)
    return hook() if callable(hook) else None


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
    raw_messages = call_hook(cls, "messages")
    messages = raw_messages if isinstance(raw_messages, Mapping) else {}
    labels = model_labels(cls)
    errors: dict[str, list[str]] = {}
    failed_paths: set[str] = set()
    for err in exc.errors(include_url=False):
        raw_loc = err.get("loc", ())
        if any(str(part) == "is-instance[Sometimes]" for part in raw_loc):
            continue
        path = format_loc(raw_loc)
        field_err = (err.get("ctx") or {}).get("error")
        if isinstance(getattr(field_err, "field", None), str) and isinstance(field_err, ValueError):
            target = str(getattr(field_err, "field", ""))
            path = target if path == "__root__" else f"{path}.{target}"
        failed_paths.add(path)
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
        errors.setdefault(path, []).append(msg)
    return errors, failed_paths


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


def to_plain_mapping(validated: Any, raw_data: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if raw_data is not None:
        return raw_data
    if hasattr(validated, "model_dump") and callable(validated.model_dump):
        dumped = validated.model_dump(mode="python")
        if isinstance(dumped, Mapping):
            return dumped
    if hasattr(validated, "__dataclass_fields__"):
        return {name: getattr(validated, name) for name in validated.__dataclass_fields__}
    return {}
