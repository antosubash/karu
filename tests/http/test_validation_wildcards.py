"""Rules on list items check every item that the handler receives, however it was sent."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import date
from enum import Enum
from typing import Annotated, Any, NamedTuple
from uuid import UUID, uuid4

import pytest
from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    Json,
    RootModel,
    SecretStr,
    field_serializer,
    field_validator,
    model_validator,
)

from karu.hash import PasswordRule
from karu.validation import (
    Confirmed,
    In,
    NotIn,
    Password,
    RequiredIf,
    ValidationError,
    field,
    validate,
)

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


async def test_items_that_the_list_changes_are_checked_as_received() -> None:
    class _Tags(BaseModel):
        tags: list[str]

        @field_validator("tags")
        @classmethod
        def _lower(cls, value: list[str]) -> list[str]:
            return [item.lower() for item in value]

    assert await _paths(_Tags, {"tags": ["A"]}, field("tags.*", In(["a"]))) == []
    assert await _paths(_Tags, {"tags": ["A"]}, field("tags.*", In(["b"]))) == ["tags"]


async def test_an_added_item_is_checked_with_the_fields_beside_it() -> None:
    class _Row(BaseModel):
        kind: str
        val: str | None = None
        uid: UUID = Field(default_factory=uuid4)

    class _Rows(BaseModel):
        rows: list[_Row]

        @model_validator(mode="after")
        def _add(self) -> _Rows:
            self.rows.insert(0, _Row(kind="bad"))
            return self

    rule = field("rows.*.val", RequiredIf("rows.*.kind", "bad"))
    assert await _paths(_Rows, {"rows": [{"kind": "ok"}]}, rule) == ["rows"]
    # The sent item keeps its own index, although it has moved and has a random default.
    data = {"rows": [{"kind": "ok", "val": "x"}, {"kind": "ok", "val": "y"}]}
    assert await _paths(_Rows, data, field("rows.*.val", NotIn(["y"]))) == ["rows.1.val"]


async def test_a_list_inside_an_item_may_be_filtered() -> None:
    class _Post(BaseModel):
        tags: list[str]

        @field_validator("tags")
        @classmethod
        def _drop_first(cls, value: list[str]) -> list[str]:
            return value[1:]

    class _Posts(BaseModel):
        posts: list[_Post]

    data = {"posts": [{"tags": ["ok", "evil"]}]}
    assert await _paths(_Posts, data, field("posts.*.tags.*", In(["ok"]))) == ["posts.0.tags"]


async def test_a_fixed_index_is_checked_in_any_form() -> None:
    rule = field("items.0.code", In(["ok"]))
    assert await _paths(_Order, {"theItems": ["evil"]}, rule) == ["items.0.code"]
    assert await _paths(_Order, {"theItems": [{"code": "evil"}]}, rule) == ["theItems.0.code"]


async def test_changed_items_keep_their_index_and_confirmation() -> None:
    class _User(BaseModel):
        password: str
        role: str = ""

    class _Users(BaseModel):
        users: list[_User]

        @field_validator("users")
        @classmethod
        def _fill(cls, value: list[_User]) -> list[_User]:
            return [user.model_copy(update={"role": "guest"}) for user in value]

    rule = field("users.*.password", Confirmed())
    good = {"password": "a", "password_confirmation": "a"}
    bad = {"password": "a", "password_confirmation": "b"}
    assert await _paths(_Users, {"users": [good, bad]}, rule) == ["users.1.password"]


@dataclass
class _Line:
    code: str
    uid: UUID = dataclass_field(default_factory=uuid4)


class _Price(BaseModel):
    amount: int
    currency: str = "EUR"


class _Event(BaseModel):
    code: str
    on: date | str


@pytest.mark.parametrize(
    ("item_type", "data", "name", "path"),
    [
        (list[_Line], [{"code": "ok"}, {"code": "bad"}], "code", "items.1.code"),
        (dict[int, _Price], {"5": {"amount": 0}}, "amount", "items.5.amount"),
        (list[_Event], [{"code": "bad", "on": "2026-01-02"}], "code", "items.0.code"),
    ],
)
async def test_errors_name_the_item_whatever_its_type(
    item_type: Any, data: Any, name: str, path: str
) -> None:
    class _Form(BaseModel):
        items: item_type

    body = json.dumps({"items": data})
    assert await _paths(_Form, body, field(f"items.*.{name}", NotIn(["bad", 0]))) == [path]


async def test_rules_read_json_as_the_model_does() -> None:
    body = json.dumps({"code": "x", "on": "2026-01-02"})
    assert await _paths(_Event, body, field("on", NotIn([date(2026, 1, 2)]))) == ["on"]


async def test_an_allowed_decoy_does_not_cover_the_received_value() -> None:
    class _Member(BaseModel):
        role: str
        level: int = 1

        @model_validator(mode="before")
        @classmethod
        def _unpack(cls, value: Any) -> Any:
            return value.get("data", value)

    data = {"data": {"role": "admin"}, "role": "user"}
    assert await _paths(_Member, data, field("role", In(["user"]))) == ["role"]
    form = {"role": "user", "level": "2"}
    assert await _paths(_Member, form, field("level", In(["2"]))) == []


class _Kind(Enum):
    A = "a"
    B = "b"


class _Contact(BaseModel):
    email: str
    kind: _Kind
    level: int = 1


class _Contacts(BaseModel):
    """A list whose validator changes each item."""

    items: list[_Contact]

    @field_validator("items")
    @classmethod
    def _lower(cls, value: list[_Contact]) -> list[_Contact]:
        return [item.model_copy(update={"email": item.email.lower()}) for item in value]


@pytest.mark.parametrize("email", ["a@x", "A@x"])
async def test_a_changed_item_is_judged_like_an_unchanged_one(email: str) -> None:
    data = {"items": [{"email": email, "kind": "b", "level": "2"}]}
    for name, refused, allowed in (("kind", "b", "a"), ("kind", _Kind.B, "a"), ("level", "2", "3")):
        path = f"items.*.{name}"
        assert await _paths(_Contacts, data, field(path, NotIn([allowed]))) == []
        assert len(await _paths(_Contacts, data, field(path, NotIn([refused])))) == 1
        assert await _paths(_Contacts, data, field(path, In([refused]))) == []
        assert len(await _paths(_Contacts, data, field(path, In([allowed])))) == 1
        data["items"][0]["note"] = ""
        assert len(await _paths(_Contacts, data, field("items.*.note", RequiredIf(path, refused))))


async def test_passwords_of_changed_items_are_checked_as_text() -> None:
    @dataclass
    class _Member:
        password: SecretStr
        uid: UUID = dataclass_field(default_factory=uuid4)

    class _Members(BaseModel):
        members: list[_Member]

    rules = (Password(PasswordRule().min(3)), Confirmed())
    good = {"password": "secret", "password_confirmation": "secret"}
    data = {"members": [good, {**good, "password": "x"}]}
    with pytest.raises(ValidationError) as caught:
        await validate(_Members, data, field("members.*.password", *rules))
    assert list(caught.value.errors) == ["members.1.password"]
    await validate(_Members, {"members": [good]}, field("members.*.password", *rules))


async def test_items_that_differ_only_in_a_secret_are_told_apart() -> None:
    class _Credential(BaseModel):
        name: str
        pin: SecretStr

    class _Credentials(BaseModel):
        items: list[_Credential]

        @field_validator("items")
        @classmethod
        def _last_wins(cls, value: list[_Credential]) -> list[_Credential]:
            return list({item.name: item for item in value}.values())

    data = {"items": [{"name": "x", "pin": "good"}, {"name": "x", "pin": "bad"}]}
    rule = field("items.*", lambda item: "Refused." if item["pin"] == "bad" else None)
    assert await _paths(_Credentials, data, rule) == ["items.1"]


async def test_every_confirmation_that_was_sent_has_to_match() -> None:
    class _User(BaseModel):
        name: str
        password: str

    class _Users(BaseModel):
        users: list[_User]

        @field_validator("users")
        @classmethod
        def _drop_first(cls, value: list[_User]) -> list[_User]:
            return value[1:]

    first = {"name": "X", "password": "a", "password_confirmation": "b"}
    second = {"name": "Y", "password": "a", "password_confirmation": "a"}
    rule = field("users.*.password", Confirmed())
    assert await _paths(_Users, {"users": [first, second]}, rule) == ["users.0.password"]
    assert await _paths(_Users, {"users": [second, second]}, rule) == []


async def test_mapping_keys_of_any_type_are_found() -> None:
    class _Days(BaseModel):
        days: dict[date, _Price]
        kinds: dict[_Kind, _Price]

    data = {"days": {"2026-01-02": {"amount": 0}}, "kinds": {"b": {"amount": 0}}}
    rules = [field(f"{name}.*.amount", NotIn([0])) for name in ("days", "kinds")]
    assert await _paths(_Days, data, *rules) == ["days.2026-01-02.amount", "kinds.b.amount"]


async def test_a_confirmation_is_compared_with_what_was_sent() -> None:
    item = {"email": "A@x", "email_confirmation": "A@x", "kind": "a"}
    rule = field("items.*.email", Confirmed())
    assert await _paths(_Contacts, {"items": [item]}, rule) == []
    assert await _paths(_Contacts, {"items": [{**item, "email_confirmation": "a@x"}]}, rule)


@dataclass
class _Joined:
    tags: list[str]


async def test_items_of_a_list_that_became_something_else_are_checked_as_sent() -> None:
    class _Tags(BaseModel):
        text: Annotated[list[str], AfterValidator(",".join)] = []
        wrapped: Annotated[list[str], AfterValidator(_Joined)] = []
        lazy: Iterable[str] = ()
        groups: list[Annotated[dict[str, list[str]], AfterValidator(str)]] = []

    for name in ("text", "wrapped", "lazy"):
        rule = field(f"{name}.*", In(["ok"]))
        assert await _paths(_Tags, {name: ["ok", "bad"]}, rule) == [f"{name}.1"]
    rule = field("groups.*.*.*", In(["ok"]))
    data = {"groups": [{"tags": ["ok"]}, {"tags": ["bad"]}]}
    assert await _paths(_Tags, data, rule) == ["groups.1.tags.0"]


async def test_items_made_by_a_default_from_other_input_are_checked() -> None:
    class _Copied(BaseModel):
        code: str
        codes: list[str] = Field(default_factory=lambda data: [data["code"]])

    rule = field("codes.*", In(["ok"]))
    assert await _paths(_Copied, {"code": "bad"}, rule) == ["codes"]


async def test_a_long_list_without_validators_is_not_matched_item_by_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Plain(BaseModel):
        prices: list[_Price]

    monkeypatch.setattr("karu.validation.validator.ReceivedItems", None)
    data = {"prices": [{"amount": 1}, {"amount": 2}]}
    assert await _paths(_Plain, data, field("prices.*.amount", NotIn([2]))) == ["prices.1.amount"]


def _checks(rule_path: str) -> tuple[list[Any], Any]:
    seen: list[Any] = []
    return seen, field(rule_path, seen.append)


async def test_rules_refuse_a_list_that_is_too_long_to_check() -> None:
    class _Tags(BaseModel):
        tags: list[str] = Field(default=[], alias="labels")
        others: list[str] = []

    seen, rule = _checks("tags.*")
    await validate(_Tags, {"labels": ["a"] * 1000, "others": ["b"] * 1001}, rule)
    assert len(seen) == 1000
    with pytest.raises(ValidationError) as caught:
        await validate(_Tags, {"labels": ["a"] * 1001}, rule, field("tags.*", In(["b"])))
    assert caught.value.errors == {"labels": ["The labels must not have more than 1000 items."]}
    assert len(seen) == 1000
    # Live validation of one item says so too.
    with pytest.raises(ValidationError):
        await validate(
            _Tags, {"labels": ["a"] * 1001}, rule, precognitive=True, validate_only=["labels.0"]
        )


async def test_a_declared_maximum_replaces_the_limit() -> None:
    class _Row(BaseModel):
        cells: Annotated[list[int], Field(max_length=2)] | None

    class _Sheet(BaseModel):
        rows: list[_Row] = Field(max_length=1500)
        free: list[list[int]] = Field(default=[], max_length=1500)

    seen, rule = _checks("rows.*.cells.*")
    await validate(_Sheet, {"rows": [{"cells": [1, 2]}] * 1500}, rule)
    assert len(seen) == 3000
    too_many = {"rows": [], "free": [[1] * 501] * 2}  # the inner lists have no maximum
    assert await _paths(_Sheet, too_many, field("free.*.*", In([1]))) == ["free"]
    # Pydantic's own error is enough.
    with pytest.raises(ValidationError) as caught:
        await validate(_Sheet, {"rows": [{"cells": []}] * 1501}, rule)
    assert len(caught.value.errors["rows"]) == 1


async def test_a_list_that_a_validator_made_is_limited_too() -> None:
    class _Codes(BaseModel):
        codes: list[str] = Field(validation_alias="c")

        @field_validator("codes", mode="before")
        @classmethod
        def _split(cls, value: Any) -> Any:
            return value.split(",") if isinstance(value, str) else value

    rule = field("codes.*", In([""]))
    assert await _paths(_Codes, {"c": "," * 999}, rule) == []
    assert await _paths(_Codes, {"c": "," * 1000}, rule) == ["c"]


async def test_a_root_list_is_limited() -> None:
    class _Numbers(RootModel[list[int]]):
        pass

    assert await _paths(_Numbers, [1] * 1001, field("*", In([1]))) == ["__root__"]
