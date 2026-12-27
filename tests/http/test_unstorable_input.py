"""Text with a NUL character and numbers of more than 64 bits are refused by name.

No database column holds them: PostgreSQL answered with an error, and SQLite did for the numbers.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Annotated, Any

import pytest
from pydantic import BaseModel, BeforeValidator, Field, RootModel, model_validator

from karu import Options, Routes
from karu.config import DatabaseConfig, SecretStr
from karu.db import DB, JSON, open_db
from karu.testing import TestClient
from karu.validation import Custom, ValidationError, field, validate, validate_request
from karu.web import Errors, Request, Response, json_response

_BIG = 2**63
_MAX = 2**63 - 1


class _Line(BaseModel):
    label: str = Field("", alias="lineLabel")
    count: int = 0


class _Order(BaseModel):
    name: str = ""
    category_id: int | None = Field(None, ge=1)
    lines: list[_Line] = []
    tags: set[str] = set()
    ids: list[int] = []
    names: dict[str, str] = {}
    meta: Any = None
    code: int | str = ""
    root: str = ""
    decimals: Decimal = Decimal(0)
    either: list[int] | str = ""
    number_of_the_model: int = 2**64
    separator: str = "\x00"
    checksum: int = Field(0, le=2**128)
    checksums: list[Annotated[int, Field(lt=2**128)]] = []
    secret: SecretStr = SecretStr("")

    @classmethod
    def messages(cls) -> dict[str, str]:
        return {"code.nul_character": "Not this :attribute."}


async def _errors(data: Any) -> dict[str, list[str]]:
    with pytest.raises(ValidationError) as caught:
        await validate(_Order, data)
    return caught.value.errors


@pytest.mark.parametrize(
    ("raw", "path"),
    [
        (rb'{"name": "a\u0000b"}', "name"),
        (rb'{"lines": [{}, {"lineLabel": "\u0000"}]}', "lines.1.lineLabel"),
        (rb'{"tags": ["\u0000"]}', "tags.0"),
        (rb'{"names": {"a.b": "\u0000"}}', "names.a.b"),
        (rb'{"names": {"a\u0000b": "x"}}', "names.ab"),
        (rb'{"meta": {"a": ["\u0000"]}}', "meta.a.0"),
        (rb'{"root": "\u0000"}', "root"),
        (rb'{"secret": "\u0000"}', "secret"),
    ],
)
async def test_a_nul_is_refused_under_the_name_that_was_sent(raw: bytes, path: str) -> None:
    errors = await _errors(raw)
    named = path.replace("_", " ")
    assert errors == {path: [f"The {named} field must not contain a NUL character."]}


@pytest.mark.parametrize(
    ("data", "path"),
    [
        ({"category_id": _BIG}, "category_id"),
        ({"category_id": str(_BIG)}, "category_id"),
        (b'{"category_id": 99999999999999999999}', "category_id"),
        (b'{"category_id": "9_999_999_999_999_999_999"}', "category_id"),
        ({"lines": [{"count": -_BIG - 1}]}, "lines.0.count"),
        ({"ids": [1, _BIG]}, "ids.1"),
        ({"code": _BIG}, "code"),
        ({"either": [_BIG]}, "either.0"),
        ({"checksum": -_BIG - 1}, "checksum"),
    ],
)
async def test_a_number_of_more_than_64_bits_is_out_of_range(data: Any, path: str) -> None:
    named = path.replace("_", " ")
    assert await _errors(data) == {path: [f"The {named} field is out of range."]}


async def test_what_a_column_can_hold_is_accepted() -> None:
    order = await validate(_Order, {"category_id": _MAX, "ids": [-_BIG], "name": r"\u0000"})
    assert (order.category_id, order.ids, order.name) == (_MAX, [-_BIG], r"\u0000")
    order = await validate(_Order, rb'{"name": "\\u0000", "category_id": 9223372036854775807}')
    assert (order.category_id, order.name) == (_MAX, r"\u0000")


async def test_a_field_may_set_a_higher_limit_and_json_has_none() -> None:
    data = {"checksum": _BIG, "checksums": [_BIG], "meta": {"n": _BIG}}
    order = await validate(_Order, data)
    assert (order.checksum, order.checksums, order.meta) == (_BIG, [_BIG], {"n": _BIG})


async def test_a_long_number_is_fine_where_the_model_has_no_integer() -> None:
    data = {"unknown": _BIG, "code": "9" * 20, "decimals": str(_BIG), "names": {"a": "9" * 20}}
    order = await validate(_Order, data)
    assert (order.code, order.decimals) == ("9" * 20, _BIG)


async def test_many_long_numbers_hide_no_problem_and_take_no_time() -> None:
    lines = [{"lineLabel": "9" * 20} for _ in range(2000)]
    data = {"unknown": ["9" * 20] * 2000, "lines": [*lines, {"count": _BIG}], "name": "\x00"}
    assert set(await _errors(data)) == {"lines.2000.count", "name"}


async def test_a_text_that_the_model_takes_apart_is_checked() -> None:
    class Parts(BaseModel):
        parts: Annotated[list[str], BeforeValidator(lambda text: text.split(","))]

    with pytest.raises(ValidationError) as caught:
        await validate(Parts, {"parts": "a\x00,b"})
    assert list(caught.value.errors) == ["parts"]


async def test_only_what_was_sent_is_searched() -> None:
    class Tree(BaseModel):
        name: str
        parent: Any = None
        kids: list[Tree] = []

        @model_validator(mode="after")
        def _link(self) -> Tree:
            for kid in self.kids:
                kid.parent = self
            return self

    tree = await validate(Tree, {"name": "a", "kids": [{"name": "b"}]})
    assert tree.kids[0].parent is tree
    with pytest.raises(ValidationError) as caught:
        await validate(Tree, {"name": "a", "kids": [{"name": "\x00"}]})
    assert list(caught.value.errors) == ["kids.0.name"]


async def test_input_without_an_object_is_checked_too() -> None:
    for data, path in (([1, _BIG], "1"), ([_BIG], "0")):
        with pytest.raises(ValidationError) as caught:
            await validate(RootModel[list[int]], data)
        assert list(caught.value.errors) == [path]


async def test_the_message_can_be_replaced() -> None:
    assert await _errors({"code": "\x00"}) == {"code": ["Not this code."]}


async def test_no_rule_sees_a_nul_also_next_to_another_error() -> None:
    seen: list[Any] = []

    async def look_up(value: Any, ctx: Any) -> None:
        seen.append(value)

    with pytest.raises(ValidationError) as caught:
        await validate(_Order, {"name": "\x00", "ids": "x"}, field("name", Custom(look_up)))
    assert set(caught.value.errors) == {"name", "ids"}
    assert seen == []


@pytest.fixture
async def orders_db(db_url: str) -> Any:
    handle = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await handle.exec("CREATE TABLE nul_orders (name text, category_id bigint)")
        yield handle
    finally:
        await handle.close()


type _Send = Callable[[TestClient], Any]


@pytest.mark.parametrize(
    ("send", "path"),
    [
        (lambda c: c.post("/api/orders", json={"name": "a\x00b"}), "name"),
        (lambda c: c.post("/api/orders?x=1", json={"name": "a\x00b"}), "name"),
        (lambda c: c.post("/api/orders", json={"category_id": 10**20}), "category_id"),
        (lambda c: c.post("/api/orders", data={"name": "a\x00b"}), "name"),
        (lambda c: c.post("/api/orders", data={"category_id": "9" * 20}), "category_id"),
        (lambda c: c.get("/api/orders?category_id=99999999999999999999"), "category_id"),
    ],
)
async def test_a_request_with_such_a_value_is_unprocessable(
    orders_db: DB, send: _Send, path: str
) -> None:
    async def store(request: Request) -> Response:
        order = await validate_request(request, _Order)
        row = {"name": order.name, "category_id": order.category_id}
        await orders_db.table("nul_orders").insert(row)
        return json_response(row)

    def register(r: Any) -> None:
        r.post("/orders", store)
        r.get("/orders", store)

    async with TestClient(Options(db=orders_db, routes=Routes(api=register))) as client:
        response = await send(client)
    response.assert_status(422)
    assert list(response.json()["errors"]) == [path]


async def test_what_is_read_without_a_model_answers_400_on_postgresql(pg_schema_url: str) -> None:
    handle = open_db(DatabaseConfig(url=SecretStr(pg_schema_url)))
    reported: list[BaseException] = []

    async def report(exc: BaseException, request: Request) -> None:
        reported.append(exc)

    async def store(request: Request) -> Response:
        column = request.path_value("column")
        value = await request.input("value")
        await handle.table("nul_raw").insert({column: JSON([value]) if column == "j" else value})
        return json_response({})

    def register(r: Any) -> None:
        r.post("/raw/{column}", store)

    try:
        await handle.exec("CREATE TABLE nul_raw (t text, j jsonb)")
        options = Options(db=handle, routes=Routes(api=register), errors=Errors(report=report))
        async with TestClient(options) as client:
            for column in ("t", "j"):
                response = await client.post(f"/api/raw/{column}", data={"value": "a\x00b"})
                response.assert_status(400)
                assert response.json() == {"message": "The input holds a NUL character."}
    finally:
        await handle.close()
    assert reported == []
