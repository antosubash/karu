"""Built-in validation rules: DB Unique/Exists, Password, CurrentPassword, File/Image, misc."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from karu._internal.scope import current_unit, get_attr_without_masking
from karu.hash.password_rule import PasswordRule
from karu.validation._rules_file import FileRule, ImageRule, sniff_mime
from karu.validation.rule import ValidationContext, get_dot_value, normalize_rule_result


def _validate_identifier(name: str) -> str:
    from karu.db.dialect import validate_identifier

    return validate_identifier(name)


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


def _current_app() -> Any:
    unit = current_unit()
    return unit.app if unit is not None else None


def _resolve_db(ctx: ValidationContext) -> Any:
    if ctx.db is not None:
        return ctx.db
    app = ctx.app if ctx.app is not None else _current_app()
    db = get_attr_without_masking(app, "db") if app is not None else None
    if db is None:
        raise RuntimeError("Database validation rule requires a DB: validate inside a request or "
            "`async with app.scope(): ...`, or pass `db=` in the ValidationContext.")
    return db


def _resolve_target(
    target: str | type[Any], column: str | None, field_path: str
) -> tuple[str, str]:
    leaf = field_path.rsplit(".", 1)[-1]
    if isinstance(target, str):
        return _validate_identifier(target), _validate_identifier(column or leaf)
    spec = getattr(target, "__karu_model_spec__", None)
    if spec is None:
        raise TypeError(f"Expected table name or Karu model class, got {target!r}.")
    raw_col = column or leaf
    mapped_col = spec.field_to_column.get(raw_col, raw_col)
    return _validate_identifier(str(spec.table)), _validate_identifier(str(mapped_col))


def _ignore_pair(ignore: Any, ignore_column: str, target: str | type[Any]) -> tuple[str, Any]:
    spec = getattr(target, "__karu_model_spec__", None)
    if hasattr(ignore, "__karu_model_spec__"):
        ig_spec = ignore.__karu_model_spec__
        return str(ig_spec.pk_column), getattr(ignore, ig_spec.pk_field)
    if spec is not None and ignore_column == "id":
        return str(spec.pk_column), ignore
    return _validate_identifier(ignore_column), ignore


class Unique:
    """Async DB rule asserting that no row matches the field value (with optional ignore/where)."""

    def __init__(
        self,
        target: str | type[Any],
        column: str | None = None,
        *,
        ignore: Any = None,
        ignore_column: str = "id",
        where: Mapping[str, Any] | None = None,
        message: str | None = None,
    ) -> None:
        self._target = target
        self._column = column
        self._ignore = ignore
        self._ignore_column = ignore_column
        self._where = dict(where) if where else {}
        self._message = message

    async def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if value is None:
            return None
        db = _resolve_db(ctx)
        table, col = _resolve_target(self._target, self._column, ctx.field_path)
        query = db.table(table).where(col, value)
        for k, v in self._where.items():
            query = query.where(_validate_identifier(k), v)
        if self._ignore is not None:
            ig_col, ig_val = _ignore_pair(self._ignore, self._ignore_column, self._target)
            query = query.where(ig_col, "!=", ig_val)
        if await query.exists():
            return self._message or f"The {ctx.field_path} has already been taken."
        return None


class Exists:
    """Async DB rule asserting that at least one row matches the field value."""

    def __init__(
        self,
        target: str | type[Any],
        column: str | None = None,
        *,
        where: Mapping[str, Any] | None = None,
        message: str | None = None,
    ) -> None:
        self._target = target
        self._column = column
        self._where = dict(where) if where else {}
        self._message = message

    async def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if value is None:
            return None
        db = _resolve_db(ctx)
        table, col = _resolve_target(self._target, self._column, ctx.field_path)
        query = db.table(table).where(col, value)
        for k, v in self._where.items():
            query = query.where(_validate_identifier(k), v)
        if not await query.exists():
            return self._message or f"The selected {ctx.field_path} is invalid."
        return None


class Password:
    """Password complexity rule delegating to karu.hash.PasswordRule."""

    def __init__(self, rule: PasswordRule) -> None:
        self._rule = rule

    def check(self, value: Any, _ctx: ValidationContext) -> list[str]:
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
        if not isinstance(value, str) or any(n not in value for n in self._needles):
            return f"The {ctx.field_path} must contain {', '.join(self._needles)}."
        return None


class Distinct:
    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            seen: list[Any] = []
            for item in value:
                if item in seen:
                    return f"The {ctx.field_path} field has a duplicate value."
                seen.append(item)
        return None


class In:
    def __init__(self, values: Iterable[Any]) -> None:
        self._values = tuple(values)

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if value not in self._values:
            return f"The selected {ctx.field_path} is invalid."
        return None


class NotIn:
    def __init__(self, values: Iterable[Any]) -> None:
        self._values = tuple(values)

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if value in self._values:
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
        other_val = get_dot_value(ctx.data, self._other, None)
        if other_val == self._expected and value in (None, "", []):
            return f"The {ctx.field_path} field is required when {self._other} is {self._expected}."
        return None


class RequiredWithout:
    def __init__(self, other_field: str) -> None:
        self._other = other_field

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        other_val = get_dot_value(ctx.data, self._other, None)
        if other_val in (None, "", []) and value in (None, "", []):
            return f"The {ctx.field_path} field is required when {self._other} is not present."
        return None


class Confirmed:
    def __init__(self, confirmation_field: str | None = None) -> None:
        self._confirmation_field = confirmation_field

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        other = self._confirmation_field or f"{ctx.field_path}_confirmation"
        if get_dot_value(ctx.data, other, _MISSING) != value:
            return f"The {ctx.field_path} confirmation does not match."
        return None


class Custom:
    def __init__(self, fn: Callable[..., Any]) -> None:
        self._fn = fn

    async def check(self, value: Any, ctx: ValidationContext) -> list[str]:
        try:
            outcome = self._fn(value, ctx)
        except TypeError:
            outcome = self._fn(value)
        if inspect.isawaitable(outcome):
            outcome = await outcome
        return normalize_rule_result(outcome)
