"""Built-in validation rules: DB Unique/Exists, Password, CurrentPassword, File/Image, misc."""

from __future__ import annotations

import re
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from datetime import date, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from karu._internal.scope import current_app, get_attr_without_masking
from karu.hash.password_rule import PasswordRule
from karu.i18n._translate import tr
from karu.validation._rules_db import Exists, Unique
from karu.validation._rules_file import FileRule, ImageRule, sniff_mime
from karu.validation._typed import as_plain
from karu.validation.rule import ValidationContext, request_user, run_rule

__all__ = [
    "Confirmed",
    "Contains",
    "CurrentPassword",
    "Custom",
    "Distinct",
    "Email",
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


def _is_one_of(value: Any, choices: Sequence[Any]) -> bool:
    """Return True if a choice is the value, or is how input would write it.

    So ``Color.RED`` is one of ``["red"]``, and ``2`` is one of ``["2"]``.
    """
    plain = as_plain(value)
    forms = [value, plain]
    if isinstance(plain, (int, float, Decimal, UUID, date, time)) and not isinstance(plain, bool):
        forms.append(str(plain))
    return any(form in choices or form in map(as_plain, choices) for form in forms)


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

    def check(self, value: Any, ctx: ValidationContext) -> list[str]:
        value = ctx.final(None) if value is None else value  # the model may have filled it in
        if value is None:
            return []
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
        hasher = ctx.hasher
        if hasher is None:
            hasher = get_attr_without_masking(ctx.app or current_app(), "hasher")
        if hasher is None:
            raise RuntimeError("CurrentPassword rule requires an active app.hasher.")
        user = ctx.user
        if user is None:
            user = request_user(ctx.request)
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
        value = ctx.final(None) if value is None else value  # the model may have filled it in
        if value is None:
            return None
        if not isinstance(value, str) or any(n not in value for n in self._needles):
            return tr(
                "The {field} must contain {values}.",
                field=ctx.label,
                values=", ".join(self._needles),
            )
        return None


class Distinct:
    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
            return None
        if len({_hashable(item) for item in value}) < len(value):
            return tr("The {field} field has a duplicate value.", field=ctx.label)
        return None


class In:
    def __init__(self, values: Iterable[Any]) -> None:
        self._values = tuple(values)

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        final = ctx.final(value)
        if final is None or _is_one_of(final, self._values):
            return None
        # The list may have the value as this client wrote it, such as "on" for True.
        if value in self._values and ctx.parsed(value) == final:
            return None
        return tr("The selected {field} is invalid.", field=ctx.label)


class NotIn:
    def __init__(self, values: Iterable[Any]) -> None:
        self._values = tuple(values)

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if value in self._values or _is_one_of(ctx.final(value), self._values):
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
        others = ctx.other(self._other)
        if any(_is_one_of(other, [self._expected]) for other in others) and _is_blank(value):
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
        other, _ = ctx.other(self._other)
        if _is_blank(other) and _is_blank(value):
            return tr(
                "The {field} field is required when {other} is not present.",
                field=ctx.label,
                other=ctx.label_for(self._other),
            )
        return None


class Confirmed:
    def __init__(self, confirmation_field: str | None = None) -> None:
        self.confirmation_field = confirmation_field

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if self.confirmation_field:
            sent_names = [self.confirmation_field]
            confirmation, _ = ctx.other(self.confirmation_field)
        else:
            *parents, name = ctx.field_names
            sent_names = [(*parents, f"{name}_confirmation")]
            confirmation, _ = ctx.other(sent_names[0])
            if confirmation is None:  # the client may have named it after an alias
                sent_as = ctx.field_path.rpartition(".")[2]
                sent_names.append((*parents, f"{sent_as}_confirmation"))
                confirmation, _ = ctx.other(sent_names[-1])
        # A form that sends one item for a list has the item itself as the confirmation.
        if _is_blank(confirmation) and _is_blank(value) and any(map(ctx.was_sent, sent_names)):
            return None  # an optional secret that was left blank, twice
        if confirmation != value and [confirmation] != value:
            return tr("The {field} confirmation does not match.", field=ctx.label)
        return None


_DOMAIN_LABEL_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


class Email:
    """Email address rule backed by ``karu.mail.Address`` (no extra dependency needed)."""

    def __init__(self, *, allow_local: bool = False, message: str | None = None) -> None:
        self._allow_local = allow_local
        self._message = message

    def check(self, value: Any, ctx: ValidationContext) -> str | None:
        final = as_plain(ctx.final(value))
        if final is None:
            return None
        if not isinstance(final, str) or not _is_valid_email(final, allow_local=self._allow_local):
            return self._message or tr(
                "The {field} must be a valid email address.", field=ctx.label
            )
        return None


def _is_valid_email(value: str, *, allow_local: bool) -> bool:
    if not value or len(value) > 254 or value != value.strip():
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    from karu.mail.message import Address

    try:
        parsed = Address(value)
    except ValueError:
        return False
    if parsed.email != value or "@" not in value:
        return False
    local, _, domain = value.rpartition("@")
    if not local or len(local) > 64 or not domain:
        return False
    try:
        ascii_domain = domain.encode("idna").decode("ascii")
    except UnicodeError:
        return False
    if not ascii_domain or len(ascii_domain) > 253:
        return False
    labels = ascii_domain.split(".")
    if not all(_DOMAIN_LABEL_RE.fullmatch(label) for label in labels):
        return False
    if allow_local:
        return True
    return len(labels) >= 2 and len(labels[-1]) >= 2 and not labels[-1].isdigit()


class Custom:
    def __init__(self, fn: Callable[..., Any]) -> None:
        self._fn = fn

    async def check(self, value: Any, ctx: ValidationContext) -> list[str]:
        return await run_rule(self._fn, value, ctx)
