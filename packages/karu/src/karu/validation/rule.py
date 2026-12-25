"""Rule protocol, ValidationContext, FieldRule, and fluent field() builder."""

from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as _dc_field
from typing import Any, Protocol, runtime_checkable

from karu.i18n._translate import tr
from karu.validation._typed import UNRESOLVED, FieldTarget, locate_one

__all__ = [
    "FieldError",
    "FieldRule",
    "Rule",
    "ValidationContext",
    "field",
    "normalize_rule_result",
    "request_user",
    "run_rule",
]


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
    target: FieldTarget | None = _dc_field(default=None, repr=False)
    validated: Any = _dc_field(default=UNRESOLVED, repr=False)
    submitted: Any = _dc_field(default=UNRESOLVED, repr=False)
    parsed_items: dict[tuple[str, ...], Any] = _dc_field(default_factory=dict, repr=False)
    branches: dict[tuple[str, ...], Any] = _dc_field(default_factory=dict, repr=False)

    @property
    def label(self) -> str:
        """The field's name for messages: its ``labels()`` entry, or its path without ``_``."""
        labels = self._labels()
        # The path may have an alias in it, and labels() lists the field names.
        by_name = labels.get(".".join(self.field_names))
        return labels.get(self.field_path, by_name) or self._named(self.field_path)

    def label_for(self, path: str) -> str:
        """Return the model's label for another field, or its path without ``_``."""
        return self._labels().get(path) or self._named(path)

    def _named(self, path: str) -> str:
        from karu.validation._format import field_name

        return field_name(path)

    def _labels(self) -> Mapping[str, str]:
        from karu.validation._format import model_labels

        return model_labels(self.model)

    def was_sent(self, path: str | tuple[str, ...]) -> bool:
        """Whether the client sent the field, also when it left it blank."""
        data = self.data if self.submitted is UNRESOLVED else self.submitted
        return (
            locate_one(self.model, data, self._own_row(path), self.branches).value is not UNRESOLVED
        )

    def _own_row(self, path: str | Sequence[str]) -> str | Sequence[str]:
        """Put this field's own index or key in place of each ``*`` of a dotted path."""
        if not isinstance(path, str):
            return path
        own = self.field_names
        return [
            own[idx] if segment == "*" and idx < len(own) else segment
            for idx, segment in enumerate(path.split("."))
        ]

    def _own_target(self) -> FieldTarget:
        return self.target or locate_one(self.model, UNRESOLVED, self.field_path)

    @property
    def field_names(self) -> tuple[str, ...]:
        """The field's path in the model's own names, also when the client uses an alias."""
        return self._own_target().names

    def parsed(self, value: Any, default: Any = UNRESOLVED) -> Any:
        """Return value parsed against the validated model's declared type at field_path.

        Rules receive the **raw** submitted value (form strings, JSON floats); use this to get
        e.g. ``int`` / ``Decimal`` / nested models. Returns ``default`` (or the raw value) when
        the path has no declared type or the value does not validate.
        """
        out = self._own_target().parse(value)
        if out is UNRESOLVED:
            return value if default is UNRESOLVED else default
        return out

    def final(self, value: Any) -> Any:
        """Return the value the handler will receive for this rule's submitted ``value``.

        Unlike ``parsed()``, this includes what the model's own validators did to it. It falls
        back to ``parsed()`` when the model did not validate.
        """
        if self.target is None:
            return self.parsed(value)
        if self.target.value is UNRESOLVED:  # a default, which Pydantic doesn't validate
            return value
        if value is not self.target.value:
            return self.parsed(value)
        out = self.target.final_value(self.validated, self.parsed_items)
        return value if out is UNRESOLVED else out

    def other(self, path: str | Sequence[str]) -> tuple[Any, Any]:
        """Return another field's submitted and final values, or ``None`` when it is absent.

        Each ``*`` in ``path`` stands for the same item as in this rule's own path. A sequence
        of names is taken literally.
        """
        path = self._own_row(path)
        data = self.data if self.submitted is UNRESOLVED else self.submitted
        target = locate_one(self.model, data, path, self.branches)
        final = target.final_value(self.validated, self.parsed_items)
        submitted = final if target.value is UNRESOLVED else target.value
        if submitted is UNRESOLVED:
            return None, None
        return submitted, submitted if final is UNRESOLVED else final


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


def request_user(request: Any) -> Any:
    """Return the user signed in on a request, if any."""
    user = getattr(request, "user", None)
    return user() if callable(user) else user


async def run_rule(rule: Any, value: Any, ctx: ValidationContext) -> list[str]:
    """Execute a Rule instance or plain sync/async callable against value."""
    if hasattr(rule, "check") and callable(rule.check):
        outcome = rule.check(value, ctx)
    elif callable(rule):
        outcome = rule(value, ctx) if _accepts_ctx(rule) else rule(value)
    else:
        raise TypeError(f"Expected Rule or callable, got {type(rule).__name__}.")
    if inspect.isawaitable(outcome):
        outcome = await outcome
    return normalize_rule_result(outcome)
