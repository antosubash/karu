"""Rules on list items check every item that the handler receives, however it was sent."""

from __future__ import annotations

from typing import Any, NamedTuple

import pytest
from pydantic import BaseModel, Field, Json, field_serializer, field_validator, model_validator

from karu.validation import In, NotIn, RequiredIf, ValidationError, field, validate

_ONLY_OK = field("items.*.code", In(["ok"]))


class _Item(BaseModel):
    code: str = "ok"
    qty: int = 1

    @model_validator(mode="before")
    @classmethod
    def _from_text(cls, value: Any) -> Any:
        return {"code": value} if isinstance(value, str) else value


class _Pair(NamedTuple):
    code: str
    qty: int


class _Order(BaseModel):
    items: list[_Item] = Field(alias="theItems", default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _unpack(cls, value: Any) -> Any:
        return value.get("data", value) if isinstance(value, dict) else value


async def _paths(cls: Any, data: Any, *rules: Any) -> list[str]:
    try:
        await validate(cls, data, *rules)
    except ValidationError as exc:
        return list(exc.errors)
    return []


@pytest.mark.parametrize(
    ("data", "path"),
    [
        ({"theItems": [{"code": "evil"}]}, "theItems.0.code"),
        ({"theItems": ["ok", "evil"]}, "theItems.1.code"),
        ({"data": {"theItems": [{"code": "evil"}]}}, "theItems"),
        ({"data": {"theItems": [{"code": "evil"}]}, "theItems": [{"code": "ok"}]}, "theItems"),
        (_Order(theItems=[_Item(code="evil")]), "items.0.code"),
    ],
)
async def test_every_received_item_is_checked(data: Any, path: str) -> None:
    assert await _paths(_Order, data, _ONLY_OK) == [path]


async def test_items_in_other_forms_are_checked() -> None:
    class _Pairs(BaseModel):
        items: list[_Pair]

    class _Text(BaseModel):
        items: Json[list[_Item]]

    class _Tags(BaseModel):
        tags: set[str]

        @field_validator("tags", mode="before")
        @classmethod
        def _split(cls, value: str) -> list[str]:
            return value.split(",")

    assert await _paths(_Pairs, {"items": [["evil", 1]]}, _ONLY_OK) == ["items.0.0"]
    assert await _paths(_Text, {"items": '["evil"]'}, _ONLY_OK) == ["items"]
    assert await _paths(_Tags, {"tags": "evil"}, field("tags.*", In(["ok"]))) == ["tags"]


async def test_an_item_sent_as_usual_is_checked_once() -> None:
    seen: list[Any] = []
    data = {"theItems": [{"code": "b", "qty": "2"}, {"code": "a"}]}
    rules = [field("items.*.code", seen.append), field("items.*.qty", seen.append)]
    await validate(_Order, data, *rules, field("items.*", seen.append))
    assert seen == ["b", "a", "2", 1, {"code": "b", "qty": "2"}, {"code": "a"}]


async def test_a_rule_on_a_built_item_reads_the_fields_beside_it() -> None:
    rule = field("items.*.code", RequiredIf("items.*.qty", 2))
    data = {"data": {"theItems": [{"code": "", "qty": 2}]}, "theItems": [{"code": "x"}]}
    assert await _paths(_Order, data, rule) == ["theItems"]


async def test_rules_never_get_the_output_of_a_serializer() -> None:
    class _Payment(BaseModel):
        amount: float

        @field_serializer("amount")
        def _show(self, value: float) -> str:
            return f"${value:.2f}"

    class _Payments(BaseModel):
        rows: list[_Payment]

    seen: list[Any] = []
    await validate(_Payments, {"rows": [{"amount": 5}]}, field("rows.*.amount", seen.append))
    assert seen == [5]


type _Tree = dict[str, "_Tree"] | list["_Tree"] | str | int


async def test_a_path_into_a_recursive_union_is_followed() -> None:
    class _Document(BaseModel):
        tree: _Tree

    seen: list[Any] = []
    await validate(_Document, {"tree": {"a": [1, "b"]}}, field("tree.a.*", seen.append))
    assert seen == [1, "b"]


async def test_an_extra_key_does_not_stand_in_for_a_field() -> None:
    class _User(BaseModel, extra="allow"):
        role: str = Field(alias="r")

    class _Users(BaseModel):
        items: list[_User]

        @model_validator(mode="before")
        @classmethod
        def _unpack(cls, value: Any) -> Any:
            return value["data"]

    data = {"data": {"items": [{"r": "admin", "role": "user"}]}}
    rule = field("items.*.role", In(["user"]))
    assert await _paths(_Users, data, rule) == ["items"]


async def test_an_error_never_points_at_another_item() -> None:
    class _Names(BaseModel):
        xs: list[str]

        @field_validator("xs")
        @classmethod
        def _sort(cls, value: list[str]) -> list[str]:
            return sorted(item.lower() for item in value)

    rule = field("xs.*", NotIn(["a", "b"]))
    for asked in (None, ["xs.1"]):
        with pytest.raises(ValidationError) as caught:
            await validate(_Names, {"xs": ["B", "A"]}, rule, validate_only=asked)
        assert caught.value.errors == {"xs": ["The selected xs is invalid."]}
    with pytest.raises(ValidationError) as caught:
        await validate(_Names, {"xs": ["B", "A"]}, rule, validate_only=["xs.1"], precognitive=True)
    assert list(caught.value.errors) == ["xs"]
