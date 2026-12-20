"""Rule protocol, ValidationContext, FieldRule, and fluent field() builder."""

from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as _dc_field
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "FieldRule",
    "Rule",
    "ValidationContext",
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
        return ["The field is invalid."]
    if isinstance(result, str):
        return [result]
    if isinstance(result, Sequence):
        return [str(item) for item in result if item]
    return [str(result)]


async def run_rule(rule: Any, value: Any, ctx: ValidationContext) -> list[str]:
    """Execute a Rule instance or plain sync/async callable against value."""
    if hasattr(rule, "check") and callable(rule.check):
        outcome = rule.check(value, ctx)
    elif callable(rule):
        try:
            outcome = rule(value, ctx)
        except TypeError:
            outcome = rule(value)
    else:
        raise TypeError(f"Expected Rule or callable, got {type(rule).__name__}.")
    if inspect.isawaitable(outcome):
        outcome = await outcome
    return normalize_rule_result(outcome)
