"""Built-in validation rules: DB Unique/Exists, Password, CurrentPassword, File/Image, misc."""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from typing import Any

from karu._internal.scope import current_app, get_attr_without_masking
from karu.hash.password_rule import PasswordRule
from karu.validation._rules_db import Exists, Unique
from karu.validation._rules_file import FileRule, ImageRule, sniff_mime
from karu.validation.rule import ValidationContext, request_user, run_rule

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


def _is_blank(value: Any) -> bool:
    return value is None or value == "" or value == []


def _hashable(value: Any) -> Hashable:
    """Return a hashable stand-in for JSON data, equal only for equal values."""
    if isinstance(value, Mapping):
        return "map", frozenset((key, _hashable(item)) for key, item in value.items())
    if isinstance(value, list):
        return "list", tuple(_hashable(item) for item in value)
    try:
        hash(value)
    except TypeError:  # such as a model in a field's default
        return type(value), repr(value)
    return value


class Password:
    """Password complexity rule delegating to karu.hash.PasswordRule."""

    def __init__(self, rule: PasswordRule) -> None:
        self._rule = rule

    def check(self, value: Any, _ctx: ValidationContext) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, str):
            return ["The password must be a string."]
        return self._rule.validate(value)


class CurrentPassword:
    """Async rule verifying value matches the active user's stored password hash."""

    def __init__(self, *, message: str | None = None) -> None:
        self._message = message

    async def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if not isinstance(value, str):
            return self._message or "The password is incorrect."
        hasher = ctx.hasher
        if hasher is None:
            hasher = get_attr_without_masking(ctx.app or current_app(), "hasher")
        if hasher is None:
            raise RuntimeError("CurrentPassword rule requires an active app.hasher.")
        user = ctx.user
        if user is None:
            user = request_user(ctx.request)
        if user is None:
            return self._message or "The password is incorrect."
        from karu.auth.contracts import Authenticatable

        if isinstance(user, Authenticatable):
            hashed: Any = user.auth_password()
        elif isinstance(user, Mapping):
            hashed = user.get("password") or user.get("password_hash")
        else:
            hashed = getattr(user, "password", None) or getattr(user, "password_hash", None)
        if not isinstance(hashed, str) or not await hasher.check(value, hashed):
            return self._message or "The password is incorrect."
        return None


class Contains:
    def __init__(self, *needles: str) -> None:
        self._needles = needles

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or any(n not in value for n in self._needles):
            return f"The {ctx.field_path} must contain {', '.join(self._needles)}."
        return None


class Distinct:
    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
            return None
        if len({_hashable(item) for item in value}) < len(value):
            return f"The {ctx.field_path} field has a duplicate value."
        return None


class In:
    def __init__(self, values: Iterable[Any]) -> None:
        self._values = tuple(values)

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if value is None:
            return None
        if value not in self._values and ctx.final(value) not in self._values:
            return f"The selected {ctx.field_path} is invalid."
        return None


class NotIn:
    def __init__(self, values: Iterable[Any]) -> None:
        self._values = tuple(values)

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if value in self._values or ctx.final(value) in self._values:
            return f"The selected {ctx.field_path} is invalid."
        return None


class MinLen:
    def __init__(self, minimum: int) -> None:
        self._min = minimum

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if hasattr(value, "__len__") and len(value) < self._min:
            return f"The {ctx.field_path} must be at least {self._min}."
        return None


class MaxLen:
    def __init__(self, maximum: int) -> None:
        self._max = maximum

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if hasattr(value, "__len__") and len(value) > self._max:
            return f"The {ctx.field_path} must not be greater than {self._max}."
        return None


class RequiredIf:
    def __init__(self, other_field: str, expected: Any = True) -> None:
        self._other = other_field
        self._expected = expected

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if self._expected in ctx.other(self._other) and _is_blank(value):
            return f"The {ctx.field_path} field is required when {self._other} is {self._expected}."
        return None


class RequiredWithout:
    def __init__(self, other_field: str) -> None:
        self._other = other_field

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        other, _ = ctx.other(self._other)
        if _is_blank(other) and _is_blank(value):
            return f"The {ctx.field_path} field is required when {self._other} is not present."
        return None


class Confirmed:
    def __init__(self, confirmation_field: str | None = None) -> None:
        self._confirmation_field = confirmation_field

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if self._confirmation_field:
            confirmation, _ = ctx.other(self._confirmation_field)
        else:
            *parents, name = ctx.field_names
            confirmation, _ = ctx.other((*parents, f"{name}_confirmation"))
            if confirmation is None:  # the client may have named it after an alias
                sent_as = ctx.field_path.rpartition(".")[2]
                confirmation, _ = ctx.other((*parents, f"{sent_as}_confirmation"))
        if confirmation != value:
            return f"The {ctx.field_path} confirmation does not match."
        return None


class Custom:
    def __init__(self, fn: Callable[..., Any]) -> None:
        self._fn = fn

    async def check(self, value: Any, ctx: ValidationContext) -> list[str]:
        return await run_rule(self._fn, value, ctx)
