"""A form field left blank takes the model's default."""

from __future__ import annotations

from typing import Annotated, Any, Literal

import pytest
from pydantic import MISSING, AliasPath, BaseModel, FailFast, Field, RootModel, field_validator

from karu import App, Options, Routes
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.testing import TestClient
from karu.validation import Confirmed, ValidationError, field, validate, validator
from karu.validation._blank import with_defaults
from karu.validation.validator import _Input
from karu.web import Request, Response, json_response


class _Row(BaseModel):
    name: str
    note: str = ""


class _Form(BaseModel):
    title: str
    slug: str = ""
    preset: str = "blank"
    count: int = 7
    nickname: str | None = None
    rows: list[_Row] = Field(default_factory=list)


class _Patch(BaseModel):
    title: str | MISSING = MISSING


class _Secret(BaseModel):
    password: str = ""

    @staticmethod
    def rules() -> list[Any]:
        return [field("password", Confirmed())]


async def _sent(request: Request, model: type[BaseModel]) -> Response:
    form = await request.validate(model)
    return json_response({"data": form.model_dump(), "set": sorted(form.model_fields_set)})


async def _store(request: Request) -> Response:
    return await _sent(request, _Form)


async def _update(request: Request) -> Response:
    return await _sent(request, _Patch)


async def _change(request: Request) -> Response:
    return await _sent(request, _Secret)


def _options() -> Options:
    def routes(r: Any, cfg: Any) -> None:
        r.post("/store", _store)
        r.get("/search", _store)
        r.post("/update", _update)
        r.post("/password", _change)
        r.post("/tags", _tags)

    env = read_testing_env({"APP_KEY": generate_key()})
    return Options(env=env, routes=Routes(api=routes))


_BLANK = {"slug": "", "preset": "", "count": "", "nickname": ""}
_EXPECTED = {"title": "a", "slug": "", "preset": "blank", "count": 7, "nickname": None, "rows": []}


@pytest.mark.parametrize("encoding", ["data", "json"])
async def test_a_blank_field_takes_its_default(encoding: str) -> None:
    async with TestClient(_options()) as client:
        body: dict[str, Any] = {encoding: {"title": "a", **_BLANK}}
        response = await client.post("/api/store", **body)
        assert response.status_code == 200, response.text
        assert response.json()["data"] == _EXPECTED
        # The client's own "" counts as sent, so a partial update clears the field.
        assert response.json()["set"] == ["nickname", "slug", "title"]


async def test_blank_fields_in_a_query_and_in_list_items() -> None:
    async with TestClient(_options()) as client:
        response = await client.get("/api/search?title=a&slug=&count=")
        assert response.json()["data"] == {**_EXPECTED}
        body = {"title": "a", "rows": [{"name": "x", "note": ""}]}
        response = await client.post("/api/store", json=body)
        assert response.json()["data"]["rows"] == [{"name": "x", "note": ""}]


async def test_a_blank_required_or_missing_field_and_a_json_null_are_refused() -> None:
    async with TestClient(_options()) as client:
        response = await client.post("/api/store", data={"title": "", "count": ""})
        assert response.json()["errors"] == {"title": ["The title field is required."]}
        response = await client.post("/api/store", json={"title": "a", "count": None})
        assert response.json()["errors"] == {"count": ["The count field is required."]}
        response = await client.post("/api/update", data={"title": ""})
        assert response.json()["errors"] == {"title": ["The title field is required."]}


async def test_a_password_left_blank_twice_is_confirmed() -> None:
    async with TestClient(_options()) as client:
        body = {"password": "", "password_confirmation": ""}
        response = await client.post("/api/password", data=body)
        assert response.status_code == 200, response.text


class _Cat(BaseModel):
    kind: Literal["cat"]
    note: str = "purrs"


class _Dog(BaseModel):
    kind: Literal["dog"]
    note: str = "barks"


class _Note(BaseModel):
    note: str = ""


class _Shapes(BaseModel):
    rows: dict[str, _Note] = Field(default_factory=dict)
    count: int = Field(1, validation_alias=AliasPath("meta", "c"))
    dotted: int = Field(2, alias="item.count")
    code: str = Field("", min_length=2)


async def test_blank_fields_in_dicts_aliases_and_keys_with_dots() -> None:
    sent = {"rows": {"x.y": {"note": None}}, "meta": {"c": None}, "item.count": None, "code": None}
    read = await _validated(_Shapes, sent, {"rows.x.y.note", "meta.c", "item.count", "code"})
    assert read.model_dump() == {"rows": {"x.y": {"note": ""}}, "count": 1, "dotted": 2, "code": ""}


class _Mode(BaseModel):
    mode: Literal["a", "b"] = "a"
    name: str = "x"


async def test_a_blank_choice_takes_its_default() -> None:
    read = await _validated(_Mode, {"mode": None, "name": None}, {"mode", "name"})
    assert (read.mode, read.name) == ("a", "x")


class _Pets(BaseModel):
    pet: _Cat | _Dog


async def test_a_blank_field_inside_a_union_stays_required() -> None:
    with pytest.raises(ValidationError):
        await _validated(_Pets, {"pet": {"kind": "cat", "note": None}}, {"pet.note"})


async def test_a_blank_entry_of_a_dict_or_list_is_not_dropped() -> None:
    env = read_testing_env({"APP_KEY": generate_key()})
    async with App(Options(env=env)) as app, app.scope():
        with pytest.raises(ValidationError) as caught:
            await validate(_Counts, _blank_input({"by": {"a": None}}, {"by.a"}))
    assert list(caught.value.errors) == ["by.a"]


async def test_many_blank_rows_are_read_in_one_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    passes: list[int] = []

    def counted(*args: Any) -> Any:
        passes.append(1)
        return with_defaults(*args)

    monkeypatch.setattr(validator, "with_defaults", counted)
    rows = [{"name": "x", "note": None} for _ in range(2_000)]
    blanks = {f"rows.{index}.note" for index in range(len(rows))}
    read = await _validated(_Rows, {"rows": rows}, blanks)
    assert len(read.rows) == len(rows)
    assert len(passes) == 1
    assert rows[0]["note"] is None  # the input is copied, not changed


async def test_old_input_keeps_a_lone_list_value_beside_a_blank_field() -> None:
    async with TestClient(_options()) as client:
        response = await client.post("/api/tags", data={"tags": "12", "count": "", "title": ""})
        assert response.json() == {"tags": ["12"], "count": None}


def _blank_input(content: dict[str, Any], blanks: set[str]) -> Any:
    return _Input(content, blanks=blanks)


class _Counts(BaseModel):
    by: dict[str, int] = Field(default_factory=dict)


class _Rows(BaseModel):
    rows: list[_Row]


class _Tags(BaseModel):
    tags: list[str]
    count: int = 1
    title: str


async def _tags(request: Request) -> Response:
    try:
        await request.validate(_Tags)
    except ValidationError as exc:
        return json_response({key: exc.old_input[key] for key in ("tags", "count")})
    return json_response({})


class _Root(RootModel[list[_Row]]):
    pass


class _Code(BaseModel):
    code: str = Field("", min_length=2)


class _Plain(BaseModel):
    a: str = "m"


class _Either(BaseModel):
    v: _Plain | dict[str, int]


class _Strict(BaseModel):
    note: str | MISSING = MISSING


class _Holder(BaseModel):
    pet: _Strict


class _FailFast(BaseModel):
    rows: Annotated[list[_Row], FailFast()]


class _Pair(BaseModel):
    pw: str = ""


class _Pairs(BaseModel):
    rows: list[_Pair]

    @staticmethod
    def rules() -> list[Any]:
        return [field("rows.*.pw", Confirmed("rows.*.pw2"))]


async def _validated(model: type[Any], content: Any, blanks: set[str]) -> Any:
    env = read_testing_env({"APP_KEY": generate_key()})
    async with App(Options(env=env)) as app, app.scope():
        return await validate(model, _blank_input(content, blanks))


async def test_a_list_as_the_whole_body_takes_defaults() -> None:
    read = await _validated(_Root, [{"name": "a", "note": None}], {"0.note"})
    assert read.root[0].note == ""


async def test_a_default_that_the_type_refuses_is_used_when_it_is_the_only_blank() -> None:
    assert (await _validated(_Code, {"code": None}, {"code"})).code == ""


@pytest.mark.parametrize(
    ("model", "content", "blank"),
    [
        (_Either, {"v": {"a": None}}, "v.a"),
        (_Holder, {"pet": {"note": None}}, "pet.note"),
    ],
)
async def test_a_union_or_missing_field_does_not_let_a_blank_through(
    model: type[BaseModel], content: dict[str, Any], blank: str
) -> None:
    with pytest.raises(ValidationError):
        await _validated(model, content, {blank})


async def test_a_fail_fast_list_does_not_exhaust_the_stack() -> None:
    rows = [{"name": "a", "note": None} for _ in range(3000)]
    blanks = {f"rows.{index}.note" for index in range(len(rows))}
    with pytest.raises(ValidationError):
        await _validated(_FailFast, {"rows": rows}, blanks)
    assert len((await _validated(_FailFast, {"rows": rows[:5]}, blanks)).rows) == 5


@pytest.mark.parametrize("order", [1, -1])
async def test_a_blank_confirmation_is_looked_for_in_its_own_row(order: int) -> None:
    rows = [{"pw": "", "pw2": ""}, {"pw": ""}][::order]
    with pytest.raises(ValidationError) as caught:
        await _validated(_Pairs, {"rows": rows}, set())
    assert list(caught.value.errors) == [f"rows.{1 if order == 1 else 0}.pw"]


class _Kept(BaseModel):
    x: str = ""


class _Needed(BaseModel):
    x: str


class _Both(BaseModel):
    pair: tuple[_Kept, _Needed]


async def test_each_place_of_a_tuple_keeps_its_own_rules() -> None:
    sent = {"pair": [{"x": None}, {"x": None}]}
    with pytest.raises(ValidationError) as caught:
        await _validated(_Both, sent, {"pair.0.x", "pair.1.x"})
    assert list(caught.value.errors) == ["pair.1.x"]


class _Lists(BaseModel):
    x: list[str] = Field(None, validate_default=True)


async def test_a_left_out_field_whose_default_is_refused_is_no_crash() -> None:
    env = read_testing_env({"APP_KEY": generate_key()})
    async with App(Options(env=env)) as app, app.scope():
        with pytest.raises(ValidationError):
            await validate(_Lists, _Input({"x": None}, repeatable={"x"}, blanks={"x"}))


class _Made(BaseModel):
    pair: tuple[_Kept, _Kept]

    @field_validator("pair", mode="before")
    @classmethod
    def _wrap(cls, value: Any) -> Any:
        return (value, {})


async def test_a_tuple_made_by_a_validator_is_no_crash() -> None:
    with pytest.raises(ValidationError):
        await _validated(_Made, {"pair": {"x": None}}, {"pair.x"})
