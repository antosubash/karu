"""Round-5 DX regressions: typed DB rule binding, rule arity, field-targeted model errors."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel, model_validator

from karu._internal.json import SecretStr
from karu.config import DatabaseConfig
from karu.db import open_db
from karu.schema import Schema
from karu.testing.services import require_postgres
from karu.validation import (
    Custom,
    Exists,
    FieldError,
    Unique,
    ValidationContext,
    ValidationError,
    field,
    validate,
)


class _Recorder:
    """Minimal DB stub recording the values bound into ``where`` clauses."""

    dialect = SimpleNamespace(name="sqlite")

    def __init__(self, exists: bool) -> None:
        self.bound: list[Any] = []
        self._exists = exists

    def table(self, _name: str) -> _Recorder:
        return self

    def where(self, _col: str, *args: Any) -> _Recorder:
        self.bound.append(args[-1])
        return self

    async def exists(self) -> bool:
        return self._exists


class _Pick(BaseModel):
    practitioner_id: int
    email: str = ""


class _Line(BaseModel):
    account_id: int
    amount: Decimal


class _Entry(BaseModel):
    lines: list[_Line]


async def test_exists_binds_value_coerced_to_declared_int_type() -> None:
    db = _Recorder(exists=True)
    out = await validate(
        _Pick,
        {"practitioner_id": "156"},
        field("practitioner_id", Exists("practitioners", "id")),
        db=db,
    )
    assert out.practitioner_id == 156
    assert db.bound == [156]


async def test_db_rules_coerce_even_when_another_field_fails_phase_1() -> None:
    class _Two(BaseModel):
        practitioner_id: int
        age: int

    db = _Recorder(exists=False)
    with pytest.raises(ValidationError) as exc_info:
        await validate(
            _Two,
            {"practitioner_id": "7", "age": "old"},
            field("practitioner_id", Unique("practitioners", "id")),
            db=db,
        )
    assert db.bound == [7]
    assert set(exc_info.value.errors) == {"age"}


async def test_wildcard_db_rule_coerces_nested_values_and_keeps_strings() -> None:
    db = _Recorder(exists=True)
    await validate(
        _Entry,
        {"lines": [{"account_id": "3", "amount": "1.10"}]},
        field("lines.*.account_id", Exists("accounts", "id")),
        db=db,
    )
    assert db.bound == [3]
    db2 = _Recorder(exists=False)
    await validate(
        _Pick, {"practitioner_id": 1, "email": "a@b.c"}, field("email", Unique("u")), db=db2
    )
    assert db2.bound == ["a@b.c"]


async def test_context_parsed_returns_typed_value_for_custom_rules() -> None:
    seen: list[Any] = []

    def balanced(value: Any, ctx: ValidationContext) -> str | None:
        lines = ctx.parsed(value)
        seen.append(lines)
        total = sum((ln.amount for ln in lines), Decimal(0))
        return None if total == Decimal("0.30") else "unbalanced"

    await validate(
        _Entry,
        {"lines": [{"account_id": 1, "amount": 0.1}, {"account_id": 2, "amount": "0.2"}]},
        field("lines", Custom(balanced)),
    )
    assert isinstance(seen[0][0], _Line)


def _buggy_two_arg(value: object, ctx: object) -> bool:
    del ctx
    limit: Any = None
    return len(str(value)) > limit


async def test_custom_rule_type_error_is_not_masked_by_arity_retry() -> None:
    with pytest.raises(TypeError, match="not supported between"):
        await validate(
            _Pick, {"practitioner_id": 1}, field("practitioner_id", Custom(_buggy_two_arg))
        )
    with pytest.raises(TypeError, match="not supported between"):
        await validate(_Pick, {"practitioner_id": 1}, field("practitioner_id", _buggy_two_arg))


async def test_one_arg_rules_still_supported() -> None:
    def positive(value: Any) -> str | None:
        return None if value > 0 else "must be positive"

    with pytest.raises(ValidationError) as exc_info:
        await validate(
            _Pick,
            {"practitioner_id": -1},
            field("practitioner_id", Custom(positive)),
            field("practitioner_id", positive),
            field("practitioner_id", lambda v: v > 0),
        )
    assert len(exc_info.value.errors["practitioner_id"]) == 3


async def test_field_error_from_model_validator_targets_a_field() -> None:
    class _Balanced(BaseModel):
        lines: list[_Line]

        @model_validator(mode="after")
        def _check(self) -> _Balanced:
            if sum(ln.amount for ln in self.lines) != 0:
                raise FieldError("lines", "Entry is unbalanced.")
            return self

    with pytest.raises(ValidationError) as exc_info:
        await validate(_Balanced, {"lines": [{"account_id": 1, "amount": "1"}]})
    assert exc_info.value.errors == {"lines": ["Entry is unbalanced."]}


async def test_field_error_in_nested_model_is_prefixed() -> None:
    class _Inner(BaseModel):
        a: int
        b: int

        @model_validator(mode="after")
        def _check(self) -> _Inner:
            if self.a > self.b:
                raise FieldError("b", "b must be >= a")
            return self

    class _Outer(BaseModel):
        items: list[_Inner]

    with pytest.raises(ValidationError) as exc_info:
        await validate(_Outer, {"items": [{"a": 1, "b": 2}, {"a": 3, "b": 1}]})
    assert exc_info.value.errors == {"items.1.b": ["b must be >= a"]}


async def test_exists_with_form_string_on_postgres() -> None:
    pg_url = require_postgres()
    db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    try:
        s = Schema(db)
        await s.drop_if_exists("r5_practitioners")
        await s.create("r5_practitioners", lambda t: (t.id(), t.string("name", 40)))
        await db.table("r5_practitioners").insert({"name": "Dr"})
        pid = await db.table("r5_practitioners").value("id")
        out = await validate(
            _Pick,
            {"practitioner_id": str(pid)},
            field("practitioner_id", Exists("r5_practitioners", "id")),
            field("practitioner_id", Unique("r5_practitioners", "id", ignore=pid)),
            db=db,
        )
        assert out.practitioner_id == pid
        with pytest.raises(ValidationError):
            await validate(
                _Pick,
                {"practitioner_id": str(pid + 1000)},
                field("practitioner_id", Exists("r5_practitioners", "id")),
                db=db,
            )
    finally:
        await Schema(db).drop_if_exists("r5_practitioners")
        await db.close()
