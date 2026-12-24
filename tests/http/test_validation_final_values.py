"""Rules see the right item when validators, literal keys or aliases reshape the input."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Literal, NotRequired, TypedDict, cast

import pytest
from pydantic import (
    MISSING,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    Json,
    SecretStr,
    field_validator,
)
from pydantic.dataclasses import dataclass as pydantic_dataclass

from karu import Options, Routes
from karu.testing import TestClient
from karu.validation import (
    Confirmed,
    Distinct,
    FieldRule,
    In,
    NotIn,
    RequiredIf,
    RequiredWithout,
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


async def test_a_body_of_the_wrong_shape_is_a_client_error() -> None:
    async def handler(request: Request) -> Response:
        return json_response(len(await request.validate(list[_Line])))

    routes = Routes(api=lambda router: cast(None, router.post("/x", handler)))
    async with TestClient(Options(routes=routes)) as client:
        for body in ({}, {"a": 1}):
            (await client.post_json("/api/x", body)).assert_status(422)
        (await client.request("POST", "/api/x", data={"a": "1"})).assert_status(422)


async def test_a_sibling_under_a_missing_parent_counts_as_absent() -> None:
    class _Meta(BaseModel):
        kind: str

    class _Entry(BaseModel):
        meta: _Meta | None = None
        note: str | None = None

    class _Entries(BaseModel):
        items: list[_Entry]

    data = {"items": [{"meta": None}, {"meta": {"kind": "x"}}]}
    rule = field("items.*.note", RequiredIf("items.*.meta.kind", "x"))
    assert await _errors(_Entries, data, rule) == ["items.1.note"]
    rule = field("items.*.note", RequiredWithout("items.*.meta.kind"))
    assert await _errors(_Entries, data, rule) == ["items.0.note"]


async def test_an_omitted_field_is_not_filled_from_another_item() -> None:
    class _Ranked(BaseModel):
        rank: int
        code: str | None = None

    class _Table(BaseModel):
        items: list[_Ranked]

        @field_validator("items")
        @classmethod
        def _sort(cls, value: list[_Ranked]) -> list[_Ranked]:
            return sorted(value, key=lambda item: item.rank)

    data = {"items": [{"rank": 5, "code": "A"}, {"rank": 1}]}
    rule = field("items.*.code", RequiredIf("items.*.rank", 1))
    assert await _errors(_Table, data, rule) == ["items.1.code"]


async def test_confirmed_also_accepts_a_name_built_from_the_alias() -> None:
    class _Reset(BaseModel):
        new_password: str = Field(alias="newPassword")

    rule = field("newPassword", Confirmed())
    await validate(_Reset, {"newPassword": "a", "newPassword_confirmation": "a"}, rule)
    await validate(_Reset, {"newPassword": "a", "new_password_confirmation": "a"}, rule)
    assert await _errors(_Reset, {"newPassword": "a", "newPassword_confirmation": "b"}, rule)


async def test_rules_on_a_list_body_see_the_siblings() -> None:
    items = [{"note": "a", "note_confirmation": "a"}, {"note": "a", "note_confirmation": "b"}]
    assert await _errors(list[_Line], items, field("*.note", Confirmed())) == ["1.note"]


async def test_an_omitted_field_is_never_parsed() -> None:
    class _Loose(BaseModel):
        x: Annotated[str, BeforeValidator(str)] | MISSING = MISSING
        y: str | None = None

    assert await _errors(_Loose, {}, field("y", RequiredWithout("x"))) == ["y"]


type _Same[T] = T
type _Fixed[T] = int
type _Swapped[A, B] = tuple[B, A]


async def test_generic_aliases_keep_their_own_parameters() -> None:
    class _Aliased(BaseModel):
        same: _Same[int]
        fixed: _Fixed[str]
        swapped: _Swapped[int, str]

    good = {"same": "1", "fixed": "2", "swapped": ["a", "3"]}
    assert await _errors(_Aliased, {**good, "same": "x"}) == ["same"]
    seen: list[Any] = []
    rule = field("swapped.*", lambda value, ctx: seen.append(ctx.parsed(value)))
    await validate(_Aliased, good, rule)
    assert seen == ["a", 3]


async def test_aliases_of_typed_dicts_and_dataclasses_are_followed() -> None:
    class _Dict(TypedDict):
        code: Annotated[str, Field(alias="c")]
        pin: Annotated[SecretStr, Field(alias="pinCode")]

    @dataclass
    class _Data:
        code: str = Field(alias="c")
        pin: SecretStr = Field(alias="pinCode")  # noqa: RUF009 - a default Pydantic replaces

    class _Generated(TypedDict):
        code: str
        pin: SecretStr

    cast(Any, _Generated).__pydantic_config__ = ConfigDict(
        alias_generator=lambda name: {"code": "c", "pin": "pinCode"}[name]
    )
    data = {"c": "evil", "code": "ok", "pinCode": "1234"}
    for form in (_Dict, _Data, _Generated):
        with pytest.raises(ValidationError) as caught:
            await validate(form, data, field("code", In(["ok"])))
        assert list(caught.value.errors) == ["c"]
        assert caught.value.old_input == {"c": "evil", "code": "ok"}


type _Tree[T] = tuple[T, list[_Tree[T]]]


async def test_a_recursive_generic_alias_does_not_hang() -> None:
    class _Forest(BaseModel):
        tree: _Tree[int]
        n: int

    assert await _errors(_Forest, {"tree": [1, []], "n": "x"}) == ["n"]


async def test_secrets_of_a_plain_subclass_stay_out_of_old_input() -> None:
    @pydantic_dataclass
    class _Parent:
        name: str

    @dataclass
    class _Child(_Parent):
        key: SecretStr

    class _Form(BaseModel):
        child: _Child
        n: int

    with pytest.raises(ValidationError) as caught:
        await validate(_Form, {"child": {"name": "a", "key": "hush"}, "n": "x"})
    assert caught.value.old_input == {"child": {"name": "a"}, "n": "x"}
