"""Rule protocol, ValidationContext, FieldRule, and fluent field() builder."""

from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as _dc_field
from typing import Any, Protocol, runtime_checkable

from karu.i18n._translate import tr

__all__ = [
    "FieldError",
    "FieldRule",
    "Rule",
    "ValidationContext",
    "call_rule_fn",
    "expand_field_paths",
    "field",
    "get_dot_value",
    "normalize_rule_result",
    "run_rule",
]

_MISSING: Any = object()


@dataclass(slots=True)
class ValidationContext:
    """Context passed to sync and async validation rules during Phase 2."""

    request: Any = None
    app: Any = None
    db: Any = None
    hasher: Any = None
    user: Any = None
    data: Mapping[str, Any] = _dc_field(default_factory=dict)
    field_path: str = ""
    model: Any = None

    @property
    def label(self) -> str:
        """The field's name for messages: its entry in the model's ``labels()``, or its path."""
        return self.label_for(self.field_path)

    def label_for(self, path: str) -> str:
        """Return the model's label for another field, or its path."""
        from karu.validation._format import field_label, model_labels

        return field_label(model_labels(self.model), path)

    def parsed(self, value: Any, default: Any = _MISSING) -> Any:
        """Return value parsed against the validated model's declared type at field_path.

        Rules receive the **raw** submitted value (form strings, JSON floats); use this to get
        e.g. ``int`` / ``Decimal`` / nested models. Returns ``default`` (or the raw value) when
        the path has no declared type or the value does not validate.
        """
        from karu.validation._typed import UNRESOLVED, parse_at_path

        out = parse_at_path(self.model, self.field_path, value)
        if out is UNRESOLVED:
            return value if default is _MISSING else default
        return out


class FieldError(ValueError):
    """Raise from a Pydantic validator to attach a model-level error to a specific field.

    ``raise FieldError("lines", "Entry is unbalanced.")`` inside ``@model_validator`` reports
    under ``lines`` (prefixed with the model's own location when nested) instead of
    ``__root__``.
    """

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message

    def __str__(self) -> str:
        return self.message


@runtime_checkable
class Rule(Protocol):
    """Contract implemented by Karu sync or async validation rules."""

    def check(self, value: Any, ctx: ValidationContext) -> Any: ...


@dataclass(frozen=True, slots=True)
class FieldRule:
    """Binds a field name or dot/wildcard path to one or more validation rules."""

    name: str
    rules: tuple[Any, ...]


def field(name: str, *rules: Any) -> FieldRule:
    """Bind one or more validation rules to a field name or wildcard path (e.g. 'items.*.code')."""
    return FieldRule(name=name, rules=tuple(rules))


def get_dot_value(data: Mapping[str, Any], path: str, default: Any = _MISSING) -> Any:
    """Traverse a nested mapping/list using a dot-separated path."""
    if path in data:
        return data[path]
    current: Any = data
    for segment in path.split("."):
        if isinstance(current, Mapping) and segment in current:
            current = current[segment]
        elif isinstance(current, Sequence) and not isinstance(current, (str, bytes, bytearray)):
            if not segment.isdigit():
                return default
            idx = int(segment)
            if 0 <= idx < len(current):
                current = current[idx]
            else:
                return default
        else:
            return default
    return current


def expand_field_paths(pattern: str, data: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """Expand a field path pattern with optional '*' segments into concrete (path, value) pairs."""
    if "*" not in pattern:
        val = get_dot_value(data, pattern)
        return [] if val is _MISSING else [(pattern, val)]

    parts = pattern.split(".")
    results: list[tuple[str, Any]] = []

    def _walk(node: Any, idx: int, prefix: list[str]) -> None:
        if idx == len(parts):
            results.append((".".join(prefix), node))
            return
        seg = parts[idx]
        if seg == "*":
            if isinstance(node, list):
                for pos, item in enumerate(node):
                    _walk(item, idx + 1, [*prefix, str(pos)])
            elif isinstance(node, Mapping):
                for key, item in node.items():
                    _walk(item, idx + 1, [*prefix, str(key)])
            return
        if isinstance(node, Mapping) and seg in node:
            _walk(node[seg], idx + 1, [*prefix, seg])
        elif isinstance(node, list) and seg.isdigit():
            pos = int(seg)
            if 0 <= pos < len(node):
                _walk(node[pos], idx + 1, [*prefix, seg])

    _walk(data, 0, [])
    return results


def normalize_rule_result(result: Any) -> list[str]:
    """Normalize a rule return value into a list of error message strings."""
    if result is None or result is True:
        return []
    if result is False:
        return [tr("The field is invalid.")]
    if isinstance(result, str):
        return [result]
    if isinstance(result, Sequence):
        return [str(item) for item in result if item]
    return [str(result)]


def _accepts_ctx(fn: Any) -> bool:
    """True when fn takes a second positional argument (the ValidationContext)."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    positional = 0
    for param in sig.parameters.values():
        if param.kind is param.VAR_POSITIONAL:
            return True
        if param.kind in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD):
            positional += 1
    return positional >= 2


def call_rule_fn(fn: Any, value: Any, ctx: ValidationContext) -> Any:
    """Call a plain rule callable as fn(value, ctx) or fn(value), chosen by its signature."""
    return fn(value, ctx) if _accepts_ctx(fn) else fn(value)


async def run_rule(rule: Any, value: Any, ctx: ValidationContext) -> list[str]:
    """Execute a Rule instance or plain sync/async callable against value."""
    if hasattr(rule, "check") and callable(rule.check):
        outcome = rule.check(value, ctx)
    elif callable(rule):
        outcome = call_rule_fn(rule, value, ctx)
    else:
        raise TypeError(f"Expected Rule or callable, got {type(rule).__name__}.")
    if inspect.isawaitable(outcome):
        outcome = await outcome
    return normalize_rule_result(outcome)
