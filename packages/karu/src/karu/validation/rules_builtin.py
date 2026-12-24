"""Built-in validation rules: DB Unique/Exists, Password, CurrentPassword, File/Image, misc."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from karu._internal.scope import get_attr_without_masking
from karu.hash.password_rule import PasswordRule
from karu.i18n._translate import tr
from karu.validation._rules_db import Exists, Unique, _current_app
from karu.validation._rules_file import FileRule, ImageRule, sniff_mime
from karu.validation.rule import (
    ValidationContext,
    call_rule_fn,
    get_dot_value,
    normalize_rule_result,
)

__all__ = [
    "Confirmed",
    "Contains",
    "CurrentPassword",
    "Custom",
    "Distinct",
    "Exists",
    "FileRule",
    "ImageRule",
    "In",
    "MaxLen",
    "MinLen",
    "NotIn",
    "Password",
    "RequiredIf",
    "RequiredWithout",
    "Unique",
    "sniff_mime",
]

_MISSING: Any = object()


class Password:
    """Password complexity rule delegating to karu.hash.PasswordRule."""

    def __init__(self, rule: PasswordRule) -> None:
        self._rule = rule

    def check(self, value: Any, _ctx: ValidationContext) -> list[str]:
        if not isinstance(value, str):
            return [tr("The password must be a string.")]
        return self._rule.validate(value)


class CurrentPassword:
    """Async rule verifying value matches the active user's stored password hash."""

    def __init__(self, *, message: str | None = None) -> None:
        self._message = message

    async def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if not isinstance(value, str):
            return self._message or tr("The password is incorrect.")
        app = ctx.app if ctx.app is not None else _current_app()
        hasher = ctx.hasher
        if hasher is None and app is not None:
            hasher = get_attr_without_masking(app, "hasher")
        if hasher is None:
            raise RuntimeError("CurrentPassword rule requires an active app.hasher.")
        user = ctx.user
        if user is None and ctx.request is not None:
            user_attr = getattr(ctx.request, "user", None)
            user = user_attr() if callable(user_attr) else user_attr
        if user is None:
            return self._message or tr("The password is incorrect.")
        from karu.auth.contracts import Authenticatable

        if isinstance(user, Authenticatable):
            hashed: Any = user.auth_password()
        elif isinstance(user, Mapping):
            hashed = user.get("password") or user.get("password_hash")
        else:
            hashed = getattr(user, "password", None) or getattr(user, "password_hash", None)
        if not isinstance(hashed, str) or not await hasher.check(value, hashed):
            return self._message or tr("The password is incorrect.")
        return None


class Contains:
    def __init__(self, *needles: str) -> None:
        self._needles = needles

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if not isinstance(value, str) or any(n not in value for n in self._needles):
            return tr(
                "The {field} must contain {values}.",
                field=ctx.label,
                values=", ".join(self._needles),
            )
        return None


class Distinct:
    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            seen: list[Any] = []
            for item in value:
                if item in seen:
                    return tr("The {field} field has a duplicate value.", field=ctx.label)
                seen.append(item)
        return None


class In:
    def __init__(self, values: Iterable[Any]) -> None:
        self._values = tuple(values)

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if value not in self._values:
            return tr("The selected {field} is invalid.", field=ctx.label)
        return None


class NotIn:
    def __init__(self, values: Iterable[Any]) -> None:
        self._values = tuple(values)

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if value in self._values:
            return tr("The selected {field} is invalid.", field=ctx.label)
        return None


class MinLen:
    def __init__(self, minimum: int) -> None:
        self._min = minimum

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if hasattr(value, "__len__") and len(value) < self._min:
            return tr("The {field} must be at least {min}.", field=ctx.label, min=self._min)
        return None


class MaxLen:
    def __init__(self, maximum: int) -> None:
        self._max = maximum

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if hasattr(value, "__len__") and len(value) > self._max:
            return tr("The {field} must not be greater than {max}.", field=ctx.label, max=self._max)
        return None


class RequiredIf:
    def __init__(self, other_field: str, expected: Any = True) -> None:
        self._other = other_field
        self._expected = expected

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        other_val = get_dot_value(ctx.data, self._other, None)
        if other_val == self._expected and value in (None, "", []):
            return tr(
                "The {field} field is required when {other} is {value}.",
                field=ctx.label,
                other=ctx.label_for(self._other),
                value=self._expected,
            )
        return None


class RequiredWithout:
    def __init__(self, other_field: str) -> None:
        self._other = other_field

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        other_val = get_dot_value(ctx.data, self._other, None)
        if other_val in (None, "", []) and value in (None, "", []):
            return tr(
                "The {field} field is required when {other} is not present.",
                field=ctx.label,
                other=ctx.label_for(self._other),
            )
        return None


class Confirmed:
    def __init__(self, confirmation_field: str | None = None) -> None:
        self._confirmation_field = confirmation_field

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        other = self._confirmation_field or f"{ctx.field_path}_confirmation"
        if get_dot_value(ctx.data, other, _MISSING) != value:
            return tr("The {field} confirmation does not match.", field=ctx.label)
        return None


class Custom:
    def __init__(self, fn: Callable[..., Any]) -> None:
        self._fn = fn

    async def check(self, value: Any, ctx: ValidationContext) -> list[str]:
        outcome = call_rule_fn(self._fn, value, ctx)
        if inspect.isawaitable(outcome):
            outcome = await outcome
        return normalize_rule_result(outcome)
