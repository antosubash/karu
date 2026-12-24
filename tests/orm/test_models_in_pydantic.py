"""Hidden fields stay out of what Pydantic dumps, wherever the model sits."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any

import pytest
from pydantic import BaseModel, field_serializer, model_serializer, model_validator
from pydantic.dataclasses import dataclass as pydantic_dataclass

from karu import model
from karu._internal.json import encode_json_str
from karu._internal.payload import to_payload


@model.dataclass
class Team(model.Model):
    id: int = 0
    api_key: Annotated[str, model.hidden()] = "team-secret"


@model.dataclass
class Member(model.Model):
    id: int = 0
    password: Annotated[str, model.hidden()] = "member-secret"
    team: Team | None = None


@dataclass
class Wrapper:
    member: Member


class Page(BaseModel):
    member: Member
    members: list[Member] = []
    anything: Any = None


def _pages() -> list[Page]:
    member = Member(id=1, team=Team(id=2))
    return [
        Page(member=member, members=[member]),
        Page(member=member, anything={"in": [member, Wrapper(member), Page(member=member)]}),
    ]


@pytest.mark.parametrize("page", _pages())
def test_hidden_fields_are_left_out(page: Page) -> None:
    dumps = [
        encode_json_str(page),
        page.model_dump_json(),
        str(page.model_dump()),
        str(to_payload(page, computed=True)),
    ]
    for dump in dumps:
        assert "secret" not in dump
        assert "'id': 1" in dump or '"id":1' in dump


def test_hidden_fields_are_still_validated() -> None:
    page = Page.model_validate({"member": {"id": 3, "password": "given"}})
    assert page.member.password == "given"


@model.dataclass
class Checked[T](model.Model):
    id: int = 0
    value: T | None = None
    token: Annotated[str, model.hidden()] = "checked-secret"

    @model_validator(mode="before")
    @classmethod
    def _before(cls, data: Any) -> Any:
        return data

    @model_validator(mode="after")
    def _after(self) -> Checked[T]:
        return self


@model.dataclass
@pydantic_dataclass
class Priced:
    id: int = 0
    price: int = 100
    cost: Annotated[int, model.hidden()] = 77

    @field_serializer("price")
    def _price(self, price: int) -> str:
        return f"${price}"


def test_models_with_validators_type_arguments_or_their_own_serializers() -> None:
    class Holder(BaseModel):
        checked: Checked[int] = Checked()
        priced: Priced = Priced()
        anything: Any = None

    holder = Holder(anything=[Checked(), Priced()])
    checked, priced = {"id": 0, "value": None}, {"id": 0, "price": "$100"}
    assert holder.model_dump() == {
        "checked": checked,
        "priced": priced,
        "anything": [checked, priced],
    }
    assert Holder(anything=Checked()).model_dump(exclude={"anything": {"id"}})["anything"] == {
        "value": None
    }


def test_queued_events_refuse_a_custom_dump_without_the_hidden_fields() -> None:
    class ById(BaseModel):
        member: Member

        @field_serializer("member")
        def _id(self, member: Member) -> int:
            return member.id

    class Whole(BaseModel):
        member: Member

        @field_serializer("member", mode="wrap")
        def _member(self, member: Member, dump: Any) -> Any:
            return dump(member)

    class Custom(BaseModel):
        members: list[Member]

        @model_serializer(mode="wrap")
        def _dump(self, dump: Any) -> Any:
            return dump(self)

    assert to_payload(ById(member=Member(id=5))) == {"member": 5}
    for event in (Whole(member=Member()), Custom(members=[Member()])):
        with pytest.raises(TypeError, match="pass its id"):
            to_payload(event)
