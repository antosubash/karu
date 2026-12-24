"""Rules see the right item when validators, literal keys or aliases reshape the input."""

from __future__ import annotations

import io
import json
import zipfile
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal, NamedTuple, NewType, NotRequired, TypedDict, cast

import pytest
from pydantic import (
    MISSING,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    Json,
    RootModel,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel
from pydantic.dataclasses import dataclass as pydantic_dataclass

from karu import Options, Routes
from karu.hash import PasswordRule
from karu.log.scrubber import scrub_value
from karu.middleware import TrimStrings
from karu.testing import TestClient
from karu.validation import (
    Confirmed,
    Contains,
    Distinct,
    FieldRule,
    In,
    MinLen,
    NotIn,
    Password,
    RequiredIf,
    RequiredWithout,
    ValidationContext,
    ValidationError,
    field,
    validate,
)
from karu.validation._mime import sniff_mime
from karu.validation.errors import scrub_old_input
from karu.validation.precognition import PrecognitionShortCircuit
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


class _KindA(BaseModel):
    kind: Literal["a"] = "a"
    code: str = Field(alias="c")


class _KindB(BaseModel):
    kind: Literal["b"]
    code: str


class _Roots(RootModel[list[_KindA]]):
    pass


@dataclass
class _Box[T]:
    item: T
    code: Annotated[str, Field(alias="c")] = ""


class _Nested(BaseModel):
    items: list[_KindA | _KindB] = []
    tagged: Annotated[_KindA | _KindB, Field(discriminator="kind")] | None = None
    roots: _Roots | None = None
    box: _Box[int] | None = None


@pytest.mark.parametrize(
    ("data", "path"),
    [
        ({"items": [{"c": "evil", "code": "ok"}]}, "items.*.code"),
        ({"tagged": {"kind": "a", "c": "evil", "code": "ok"}}, "tagged.code"),
        ({"roots": [{"c": "evil", "code": "ok"}]}, "roots.*.code"),
        ({"box": {"item": "1", "c": "evil", "code": "ok"}}, "box.code"),
    ],
)
async def test_decoy_keys_are_ignored_in_unions_roots_and_generics(data: Any, path: str) -> None:
    (error,) = await _errors(_Nested, data, field(path, In(["ok"])))
    assert error.endswith(".c")


async def test_generic_dataclass_fields_have_their_filled_in_type() -> None:
    rule = field("box.item", NotIn([1]))
    assert await _errors(_Nested, {"box": {"item": "1"}}, rule) == ["box.item"]


async def test_rule_data_holds_what_the_model_read() -> None:
    seen: list[Any] = []

    class _Member(BaseModel):
        role: str = Field(alias="r")
        team: str = Field("none", alias="t")

    def _look(_value: Any, ctx: ValidationContext) -> None:
        seen.append((ctx.data["role"], ctx.data["team"]))

    await validate(_Member, {"r": "user", "role": "admin", "team": "x"}, field("role", _look))
    assert seen == [("user", "none")]


async def test_items_of_a_strict_json_body_keep_their_validators() -> None:
    class _Strict(BaseModel):
        model_config = ConfigDict(strict=True)
        day: date
        email: str

        @field_validator("email")
        @classmethod
        def _lower(cls, value: str) -> str:
            return value.lower()

    class _Body(BaseModel):
        items: list[_Strict]

    body = b'{"items": [{"day": "2026-01-02", "email": "A@X"}]}'
    assert await _errors(_Body, body, field("items.*.email", NotIn(["a@x"]))) == ["items.0.email"]


async def test_live_validation_never_reports_a_field_that_was_not_asked_for() -> None:
    class _First(BaseModel):
        other: str

    with pytest.raises(PrecognitionShortCircuit):
        await validate(_First, {}, validate_only=["name"], precognitive=True, final=False)


async def test_every_kind_of_list_field_accepts_one_value() -> None:
    class _Query(BaseModel):
        seq: Sequence[str]
        queue: deque[int]

    async def handler(request: Request) -> Response:
        query = await request.validate_query(_Query)
        return json_response([list(query.seq), list(query.queue)])

    routes = Routes(api=lambda router: cast(None, router.get("/x", handler)))
    async with TestClient(Options(routes=routes)) as client:
        assert (await client.get("/api/x?seq=a&queue=1")).json() == [["a"], [1]]


def test_every_password_field_is_scrubbed_from_logs() -> None:
    assert scrub_value({"new_password_confirmation": "x"}) == {
        "new_password_confirmation": "[REDACTED]"
    }
    assert scrub_value({"newPassword": "x"}) == {"newPassword": "[REDACTED]"}
    assert scrub_value({"x": 1}, extra_secret_keys=["card_no"]) == {"x": 1}
    assert scrub_value({"cardNo": 1}, extra_secret_keys=["card_no"]) == {"cardNo": "[REDACTED]"}
    assert scrub_value("/reset?newPassword=x") == "/reset?newPassword=[REDACTED]"


def test_no_spelling_of_a_password_is_trimmed() -> None:
    trim = TrimStrings()._transform
    assert trim("user.newPassword", " x ") == " x "
    assert trim("user.name", " x ") == "x"


async def test_the_default_of_an_omitted_field_is_not_parsed() -> None:
    class _Handle(BaseModel):
        handle: Annotated[str | None, BeforeValidator(lambda value: value.strip())] = None

    assert (await validate(_Handle, {}, field("handle", NotIn(["admin"])))).handle is None


class _CamelLine(TypedDict, total=False):
    product_id: int
    bar_code: str
    api_key: SecretStr


@dataclass
class _CamelNote:
    note_text: str


class _CamelOrder(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)
    lines: list[_CamelLine] = []
    note: _CamelNote | None = None
    access_pin: SecretStr | None = None
    access_pin_confirmation: str = ""


async def test_nested_types_take_the_aliases_of_the_model_around_them() -> None:
    rule = field("lines.*.product_id", RequiredWithout("lines.*.bar_code"), NotIn([6]))
    await validate(_CamelOrder, {"lines": [{"productId": "5"}]}, rule)
    assert await _errors(_CamelOrder, {"lines": [{"productId": "6"}]}, rule) == [
        "lines.0.productId"
    ]
    decoy = {"note": {"noteText": "evil", "note_text": "ok"}}
    assert await _errors(_CamelOrder, decoy, field("note.note_text", In(["ok"]))) == [
        "note.noteText"
    ]


async def test_aliased_secrets_and_their_confirmations_stay_out_of_old_input() -> None:
    data = {
        "accessPin": "1",
        "accessPinConfirmation": "1",
        "lines": [{"productId": "x", "apiKey": "hush"}],
    }
    with pytest.raises(ValidationError) as caught:
        await validate(_CamelOrder, data)
    assert caught.value.old_input == {"lines": [{"productId": "x"}]}


async def test_only_the_value_that_should_be_a_list_is_wrapped() -> None:
    def _loads(value: Any) -> Any:
        return json.loads(value)

    class _Tagged(BaseModel):
        tags: list[str]

    class _Form(BaseModel):
        items: Annotated[list[_Tagged], BeforeValidator(_loads)]
        names: Annotated[list[str], BeforeValidator(lambda value: value.strip())] = []

    async def handler(request: Request) -> Response:
        return json_response((await request.validate(_Form)).model_dump())

    routes = Routes(api=lambda router: cast(None, router.post("/x", handler)))
    async with TestClient(Options(routes=routes)) as client:
        for data in ({"items": '[{"tags":"x"}]'}, {"items": "[]", "names": "x"}):
            (await client.request("POST", "/api/x", data=data)).assert_status(422)


async def test_an_empty_json_body_is_no_input() -> None:
    async def handler(request: Request) -> Response:
        return json_response((await request.validate(_Line)).kind)

    routes = Routes(api=lambda router: cast(None, router.post("/x", handler)))
    headers = {"content-type": "application/json", "accept": "application/json"}
    async with TestClient(Options(routes=routes)) as client:
        for path, kind in (("/api/x", ""), ("/api/x?kind=a", "a")):
            res = await client.request("POST", path, content=b"", headers=headers)
            assert res.json() == kind


async def test_unhashable_annotation_metadata_is_fine() -> None:
    class _Marked(BaseModel):
        t: Annotated[str, {"any": "thing"}]
        n: list[Annotated[int, ["x"]]]

    assert await _errors(_Marked, {"t": "x", "n": ["x"]}) == ["n.0"]


async def test_a_rule_gets_a_default_model_as_a_mapping() -> None:
    seen: list[Any] = []

    class _Parent(BaseModel):
        line: _Line = _Line(kind="a")

    rule = field("line", lambda value: seen.append(value["kind"]))
    await validate(_Parent, {}, rule)
    await validate(_Parent, {"line": {"kind": "b"}}, rule)
    assert seen == ["a", "b"]


async def test_rules_skip_a_failed_field_whichever_name_the_error_has() -> None:
    class _ByName(BaseModel):
        model_config = ConfigDict(loc_by_alias=False)
        age: int = Field(alias="ageAlias")

    assert await _errors(_ByName, {"ageAlias": "x"}, field("age", In([1]))) == ["age"]


async def test_text_that_is_a_json_string_is_decoded_once() -> None:
    async def handler(request: Request) -> Response:
        rule = field("a", lambda _value: "never")
        return json_response(await request.validate(dict[str, int], rule))

    routes = Routes(api=lambda router: cast(None, router.post("/x", handler)))
    async with TestClient(Options(routes=routes)) as client:
        res = await client.post_json("/api/x?q=1", '{"a": 1}')
        res.assert_status(422)
        assert list(res.json()["errors"]) == ["__root__"]


async def test_live_validation_answers_under_the_name_that_was_asked_for() -> None:
    class _Company(BaseModel):
        model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)
        kind: str
        vat_id: str | None = None
        full_name: str

    rule = field("vat_id", RequiredIf("kind", "company"))
    for asked in ("vat_id", "vatId", "full_name", "fullName"):
        with pytest.raises(ValidationError) as caught:
            await validate(
                _Company, {"kind": "company"}, rule, validate_only=[asked], precognitive=True
            )
        assert list(caught.value.errors) == [asked]


async def test_messages_use_the_label_of_an_aliased_field() -> None:
    class _Named(BaseModel):
        first_name: str = Field(alias="firstName")

        @classmethod
        def labels(cls) -> dict[str, str]:
            return {"first_name": "First name"}

    with pytest.raises(ValidationError) as caught:
        await validate(_Named, {"firstName": "a"}, field("first_name", MinLen(3)))
    assert caught.value.errors == {"firstName": ["The First name must be at least 3."]}


class _Late(BaseModel):
    creds: _DefinedBelow


class _LateParent(BaseModel):
    late: _Late
    n: int


class _DefinedBelow(BaseModel):
    pin: SecretStr


async def test_secrets_behind_a_class_defined_later_stay_out_of_old_input() -> None:
    with pytest.raises(ValidationError) as caught:
        await validate(_LateParent, {"late": {"creds": {"pin": "1234"}}, "n": "x"})
    assert caught.value.old_input == {"late": {"creds": {}}, "n": "x"}


async def test_validating_inside_a_rule_does_not_end_live_validation() -> None:
    class _Signup(BaseModel):
        extra: dict[str, Any]
        email: str

    async def _is_line(value: Any) -> None:
        await validate(_Line, value)

    async def handler(request: Request) -> Response:
        rules = (field("extra", _is_line), field("email", lambda _value: "Taken."))
        return json_response((await request.validate(_Signup, *rules)).model_dump())

    routes = Routes(api=lambda router: cast(None, router.post("/x", handler)))
    data = {"extra": {"kind": "a"}, "email": "a@example.com"}
    async with TestClient(Options(routes=routes)) as client:
        res = await client.post_json("/api/x", data, headers={"Precognition": "true"})
        res.assert_status(422)
        assert res.json()["errors"] == {"email": ["Taken."]}


async def test_precognition_can_be_turned_off_for_one_call() -> None:
    async def handler(request: Request) -> Response:
        line = await validate(_Line, {"kind": "a"}, request=request, precognitive=False)
        return json_response(line.kind)

    routes = Routes(api=lambda router: cast(None, router.post("/x", handler)))
    async with TestClient(Options(routes=routes)) as client:
        res = await client.post_json("/api/x", {}, headers={"Precognition": "true"})
        assert res.json() == "a"


async def test_secrets_of_a_named_tuple_stay_out_of_old_input() -> None:
    class _Card(NamedTuple):
        n: int
        pin: SecretStr
        note: str = ""

    with pytest.raises(ValidationError) as caught:
        await validate(_Card, {"n": "x", "pin": "1234"})
    assert caught.value.old_input == {"n": "x"}
    seen: list[Any] = []
    await validate(_Card, {"n": "1", "pin": "1234"}, field("note", seen.append))
    assert seen == [""]


async def test_a_repeated_password_stays_out_of_old_input_under_any_name() -> None:
    class _Signup(BaseModel):
        password: str
        again: str = Field(alias="passwordAgain")

    data = {"password": "s3cret", "passwordAgain": "s3cre", "x": 1}
    with pytest.raises(ValidationError) as caught:
        await validate(_Signup, data, field("password", Confirmed("again")))
    assert caught.value.old_input == {"x": 1}


async def test_the_order_of_a_union_decides_also_after_the_other_order() -> None:
    for tp, expected in ((Decimal | float, Decimal), (float | Decimal, float)):
        (value,) = await validate(cast(Any, list[tp]), ["1.5"])
        assert type(value) is expected


async def test_a_key_named_like_a_method_is_absent_when_left_out() -> None:
    seen: list[Any] = []
    await validate(_Line, {"kind": "a"}, field("copy", seen.append))
    assert seen == [None]
    with pytest.raises(ValidationError):
        await validate(_Line, {"kind": ""}, field("kind", RequiredWithout("json")))


@pytest.mark.parametrize("streamed", [False, True])
def test_a_document_inside_a_zip_does_not_make_it_a_document(streamed: bool) -> None:
    class _Stream(io.BytesIO):
        def seekable(self) -> bool:
            return not streamed

        def tell(self) -> int:
            if streamed:
                raise OSError
            return super().tell()

    def _zip(**files: bytes) -> bytes:
        out = _Stream()
        with zipfile.ZipFile(out, "w") as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        return out.getvalue()

    document = _zip(**{"[Content_Types].xml": b"<Types/>", "word/document.xml": b"<w/>"})
    assert str(sniff_mime(document)).endswith("wordprocessingml.document")
    size_at = 18  # of a ZIP64 entry, which has its size elsewhere
    zip64 = document[:size_at] + b"\xff" * 8 + document[size_at + 8 :]
    assert sniff_mime(zip64) == sniff_mime(document)
    second = document.index(b"PK\x03\x04", 4)
    descriptor = b"PK\x07\x08" + document[14:26]
    flagged = document[:6] + b"\x08" + document[7:second] + descriptor + document[second:]
    assert sniff_mime(flagged) == sniff_mime(document)
    if not streamed:  # a stream has no sizes to skip the inner file with
        assert sniff_mime(_zip(**{"a.txt": b"x", "a.docx": document})) == "application/zip"


async def test_rules_get_the_declared_default_when_another_field_fails() -> None:
    class _Item(BaseModel):
        price: int
        qty: int = 1

    class _Order(_Item):
        items: list[_Item]
        tags: list[str] = Field(default_factory=list)

    seen: list[Any] = []
    rules = [field(name, seen.append) for name in ("items.*.qty", "qty", "tags")]
    assert await _errors(_Order, {"price": 1, "items": [{"price": "x"}]}, *rules) == [
        "items.0.price"
    ]
    assert seen == [1, 1, []]


async def test_secrets_behind_a_new_type_or_root_model_stay_out_of_old_input() -> None:
    key_type = NewType("key_type", SecretStr)
    pin_type = NewType("pin_type", key_type)

    class _Pin(RootModel[SecretStr]):
        pass

    class _Card(BaseModel):
        first: pin_type
        second: _Pin
        n: int

    with pytest.raises(ValidationError) as caught:
        await validate(_Card, {"first": "1", "second": "2", "n": "x"})
    assert caught.value.old_input == {"n": "x"}


async def test_unhashable_metadata_on_the_validated_type_itself_is_fine() -> None:
    assert await _errors(Annotated[_Line, {"doc": 1}], {"kind": 1}) == ["kind"]


async def test_a_null_parent_has_no_defaults_for_rules() -> None:
    class _Address(BaseModel):
        kind: str = "home"

    class _Person(BaseModel):
        address: _Address | None = None
        note: str | None = None

    rules = [field("address.kind", MinLen(9)), field("note", RequiredIf("address.kind", "home"))]
    await validate(_Person, {"address": None}, *rules)


async def test_a_transform_may_return_what_json_cannot_hold() -> None:
    class _Login(BaseModel):
        password: SecretStr

    async def handler(request: Request) -> Response:
        request.transform(lambda _key, value: SecretStr(value))
        return json_response((await request.validate(_Login)).password.get_secret_value())

    routes = Routes(api=lambda router: cast(None, router.post("/x", handler)))
    async with TestClient(Options(routes=routes)) as client:
        assert (await client.post_json("/api/x", {"password": "hunter2"})).json() == "hunter2"


def test_every_spelling_of_a_password_field_stays_out_of_old_input() -> None:
    names = ("newPassword", "new-password", "new_password", "NewPasswordConfirmation", "name")
    assert scrub_old_input(dict.fromkeys(names, "x")) == {"name": "x"}
    assert scrub_old_input({"_method": "PUT", "method": "card"}) == {"method": "card"}


async def test_other_names_of_a_password_field_stay_out_of_old_input() -> None:
    class _Change(BaseModel):
        newPassword: str = Field(alias="np")  # noqa: N815
        repeat: str

    rule = field("newPassword", Confirmed("repeat"))
    with pytest.raises(ValidationError) as caught:
        await validate(_Change, {"np": "s3", "repeat": "s4", "x": 1}, rule)
    assert caught.value.old_input == {"x": 1}


async def test_a_value_that_the_model_fills_in_for_null_is_checked() -> None:
    class _Plan(BaseModel):
        plan: str | None = None
        legacy: str | None = None

        @model_validator(mode="after")
        def _fill(self) -> _Plan:
            self.plan = self.plan or self.legacy
            return self

    for rule in (In(["free"]), Contains("free"), Password(PasswordRule().min(12))):
        data = {"plan": None, "legacy": "internal"}
        assert await _errors(_Plan, data, field("plan", rule)) == ["plan"]
        await validate(_Plan, {"plan": None}, field("plan", rule))


async def test_a_union_member_that_fails_in_its_own_way_is_passed_over() -> None:
    class _Cat(BaseModel):
        kind: Literal["cat"]

        @model_validator(mode="before")
        @classmethod
        def _read(cls, data: Any) -> Any:
            return {**data, "lives": data["lives"]}

    class _Dog(BaseModel):
        kind: Literal["dog"]
        name: str

    class _Owner(BaseModel):
        pet: Annotated[_Cat | _Dog, Field(discriminator="kind")]

    data = {"pet": {"kind": "dog", "name": "x"}}
    assert await _errors(_Owner, data, field("pet.name", MinLen(2))) == ["pet.name"]


async def test_an_undeclared_key_with_a_dot_is_found() -> None:
    class _Open(BaseModel, extra="allow"):
        pass

    for tp in (dict[str, str], _Open):
        assert await _errors(tp, {"a.b": "x"}, field("a.b", NotIn(["x"]))) == ["a.b"]


async def test_secrets_under_keys_that_the_client_chooses_are_never_kept() -> None:
    class _Secrets(RootModel[dict[str, SecretStr]]):
        pass

    with pytest.raises(ValidationError) as caught:
        await validate(_Secrets, {"a": "b", "c": ["zz"]})
    assert caught.value.old_input == {}


async def test_the_field_that_repeats_a_secret_is_one_too() -> None:
    class _Signup(BaseModel):
        pin: SecretStr
        again: str

    with pytest.raises(ValidationError) as caught:
        await validate(
            _Signup, {"pin": "1", "again": "2", "x": 1}, field("again", Confirmed("pin"))
        )
    assert caught.value.old_input == {"x": 1}


async def test_a_form_can_confirm_a_list_of_one_item() -> None:
    class _Tags(BaseModel):
        tags: list[str]

    rule = field("tags", Confirmed())
    await validate(_Tags, {"tags": ["a"], "tags_confirmation": "a"}, rule)
    with pytest.raises(ValidationError):
        await validate(_Tags, {"tags": ["a"], "tags_confirmation": "b"}, rule)
