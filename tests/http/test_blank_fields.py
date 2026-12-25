"""A form field left blank takes the model's default, and messages name their field."""

from __future__ import annotations

import time
from typing import Any, Literal

import pytest
from pydantic import MISSING, AliasPath, BaseModel, Field, field_validator

from karu import App, Options, Routes
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.testing import TestClient
from karu.validation import Confirmed, ValidationError, field, validate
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


class _Line(BaseModel):
    unit_price: float = Field(gt=0)
    line_code: str

    @field_validator("line_code")
    @classmethod
    def _known(cls, value: str) -> str:
        if value != "a":
            raise ValueError("That code is not known.")
        return value


async def test_messages_name_their_field_in_one_style() -> None:
    env = read_testing_env({"APP_KEY": generate_key()})
    async with App(Options(env=env)) as app, app.scope():
        with pytest.raises(ValidationError) as caught:
            await validate(_Line, {"unit_price": 0, "line_code": "b"})
    assert caught.value.errors == {
        "unit_price": ["The unit price field: Input should be greater than 0"],
        "line_code": ["That code is not known."],
    }


async def test_validate_refuses_its_arguments_the_wrong_way_round() -> None:
    for data, model in (({"name": "x"}, _Row), (_Row(name="x"), _Row), ("{}", _Row)):
        with pytest.raises(TypeError, match=r"expects \(model_cls, data\)"):
            await validate(data, model)  # ty: ignore[invalid-argument-type]


class _Cat(BaseModel):
    kind: Literal["cat"]
    note: str = "purrs"


class _Dog(BaseModel):
    kind: Literal["dog"]
    note: str = "barks"


class _Note(BaseModel):
    note: str = ""


class _Shapes(BaseModel):
    pet: _Cat | _Dog
    tagged: _Cat | _Dog = Field(discriminator="kind")
    rows: dict[str, _Note] = Field(default_factory=dict)
    count: int = Field(1, validation_alias=AliasPath("meta", "c"))
    dotted: int = Field(2, alias="item.count")
    code: str = Field("", min_length=2)


async def test_blank_fields_in_unions_aliases_and_keys_with_dots() -> None:
    env = read_testing_env({"APP_KEY": generate_key()})
    async with App(Options(env=env)) as app, app.scope():
        sent = {
            "pet": {"kind": "cat", "note": None},
            "tagged": {"kind": "dog", "note": None},
            "rows": {"x.y": {"note": None}},
            "meta": {"c": None},
            "item.count": None,
            "code": None,
        }
        blanks = {"pet.note", "tagged.note", "rows.x.y.note", "meta.c", "item.count", "code"}
        read = await validate(_Shapes, _blank_input(sent, blanks))
    assert read.model_dump() == {
        "pet": {"kind": "cat", "note": "purrs"},
        "tagged": {"kind": "dog", "note": "barks"},
        "rows": {"x.y": {"note": ""}},
        "count": 1,
        "dotted": 2,
        "code": "",
    }


async def test_a_blank_entry_of_a_dict_or_list_is_not_dropped() -> None:
    env = read_testing_env({"APP_KEY": generate_key()})
    async with App(Options(env=env)) as app, app.scope():
        with pytest.raises(ValidationError) as caught:
            await validate(_Counts, _blank_input({"by": {"a": None}}, {"by.a"}))
    assert list(caught.value.errors) == ["by.a"]


async def test_many_blank_rows_are_read_in_one_pass() -> None:
    env = read_testing_env({"APP_KEY": generate_key()})
    rows: list[dict[str, Any]] = [{"name": "x", "note": None} for _ in range(20_000)]
    async with App(Options(env=env)) as app, app.scope():
        started = time.perf_counter()
        read = await validate(
            _Rows,
            _blank_input({"rows": rows}, {f"rows.{index}.note" for index in range(len(rows))}),
        )
    assert len(read.rows) == len(rows) and time.perf_counter() - started < 3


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
