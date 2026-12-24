"""Rules see the right item when validators, literal keys or aliases reshape the input."""

from __future__ import annotations

from typing import Annotated, Any, Literal, NotRequired, TypedDict, cast

import pytest
from pydantic import BaseModel, BeforeValidator, Field, Json, field_validator

from karu import Options, Routes
from karu.testing import TestClient
from karu.validation import (
    Confirmed,
    Distinct,
    FieldRule,
    In,
    NotIn,
    RequiredIf,
    ValidationContext,
    ValidationError,
    field,
    validate,
)
from karu.web import Request, Response, json_response


async def _errors(cls: Any, data: Any, *rules: FieldRule) -> list[str]:
    with pytest.raises(ValidationError) as caught:
        await validate(cls, data, *rules)
    return list(caught.value.errors)


class _Line(BaseModel):
    kind: str = ""
    codes: list[int] = []
    note: str | None = None


class _Lines(BaseModel):
    lines: list[_Line]


async def test_a_fixed_position_inside_a_wildcard_is_checked() -> None:
    data = {"lines": [{"codes": [1, 0]}, {"codes": [2, 1]}]}
    assert await _errors(_Lines, data, field("lines.*.codes.0", In([1]))) == ["lines.1.codes.0"]


async def test_final_values_do_not_depend_on_the_order_a_validator_leaves() -> None:
    class _Sorted(BaseModel):
        ids: list[int]

        @field_validator("ids")
        @classmethod
        def _sort(cls, value: list[int]) -> list[int]:
            return sorted(set(value))

    assert await _errors(_Sorted, {"ids": ["3", "1", "3"]}, field("ids.*", NotIn([1]))) == ["ids.1"]


async def test_keys_with_dots_and_stars_are_one_item() -> None:
    class _Hosts(BaseModel):
        hosts: dict[str, _Line]

    rule = field("hosts.*.note", RequiredIf("hosts.*.kind", "x"))
    data = {"hosts": {"a.test": {"kind": "x"}, "*": {"kind": "y"}, "b": {"kind": "x"}}}
    assert await _errors(_Hosts, data, rule) == ["hosts.a.test.note", "hosts.b.note"]


async def test_confirmed_reads_the_confirmation_next_to_an_aliased_field() -> None:
    class _Reset(BaseModel):
        password: str = Field(alias="newPassword")
        password_confirmation: str = Field(alias="newPasswordAgain")

    rule = field("password", Confirmed())
    await validate(_Reset, {"newPassword": "a", "newPasswordAgain": "a"}, rule)
    data = {"newPassword": "a", "newPasswordAgain": "b"}
    assert await _errors(_Reset, data, rule) == ["newPassword"]


async def test_other_returns_the_submitted_and_the_final_value() -> None:
    seen: list[Any] = []

    class _Form(BaseModel):
        flag: bool = False
        count: int = 3
        name: str

    def _look(_value: Any, ctx: ValidationContext) -> None:
        seen.extend(ctx.other(path) for path in ("flag", "count", "missing"))

    await validate(_Form, {"flag": "on", "name": "x"}, field("name", _look))
    assert seen == [("on", True), (3, 3), (None, None)]


async def test_typed_dict_fields_that_may_be_absent_keep_their_type() -> None:
    class _Filters(TypedDict):
        levels: NotRequired[list[int]]

    assert await _errors(_Filters, {"levels": ["1", "9"]}, field("levels.*", NotIn([9]))) == [
        "levels.1"
    ]


async def test_an_item_is_parsed_once_however_many_rules_look_at_it() -> None:
    parsed: list[int] = []

    class _Order(BaseModel):
        kind: str
        lines: list[_Line]

        @field_validator("kind")
        @classmethod
        def _count(cls, value: str) -> str:
            parsed.append(1)
            return value

    class _Orders(BaseModel):
        orders: list[_Order]

    data = {"orders": [{"kind": "a", "lines": [{}] * 50}]}
    rule = field("orders.*.lines.*.note", RequiredIf("orders.*.kind", "b"))
    await validate(_Orders, data, rule)
    assert len(parsed) == 2  # by Pydantic, then once for the 50 rules


async def test_live_validation_reports_a_parent_that_hides_the_requested_field() -> None:
    class _Card(BaseModel):
        type: Literal["card"]
        number: str

    class _Cash(BaseModel):
        type: Literal["cash"]

    class _Payment(BaseModel):
        method: Annotated[_Card | _Cash, Field(discriminator="type")]

    with pytest.raises(ValidationError) as caught:
        await validate(_Payment, {"method": {}}, validate_only=["method.number"], precognitive=True)
    assert list(caught.value.errors) == ["method"]


async def test_distinct_accepts_models() -> None:
    class _Default(BaseModel):
        lines: list[_Line] = [_Line(kind="a"), _Line(kind="b")]

    await validate(_Default, {}, field("lines", Distinct()))
    twice = {"lines": [_Line(kind="a"), _Line(kind="a")]}
    assert await _errors(_Default, twice, field("lines", Distinct())) == ["lines"]


async def test_fields_that_parse_their_own_text_are_not_wrapped_in_a_list() -> None:
    def _split(value: Any) -> Any:
        return value.split(",") if isinstance(value, str) else value

    class _Query(BaseModel):
        ids: Json[list[int]]
        tags: Annotated[list[str], BeforeValidator(_split)]
        plain: list[int]

    async def handler(request: Request) -> Response:
        return json_response((await request.validate_query(_Query)).model_dump())

    routes = Routes(api=lambda router: cast(None, router.get("/x", handler)))
    async with TestClient(Options(routes=routes)) as client:
        res = await client.get("/api/x?ids=[1,2]&tags=a,b&plain=5")
        assert res.json() == {"ids": [1, 2], "tags": ["a", "b"], "plain": [5]}
