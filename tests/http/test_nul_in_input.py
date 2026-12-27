"""Text with a NUL character is refused by name, before PostgreSQL refuses it with an error."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from typing import Annotated, Any

import pytest
from pydantic import BaseModel, BeforeValidator, Field

from karu import Options, Routes
from karu.config import DatabaseConfig, SecretStr
from karu.db import DB, JSON, open_db
from karu.testing import TestClient
from karu.validation import Custom, ValidationError, field, validate, validate_request
from karu.web import Errors, Request, Response, json_response


class _Line(BaseModel):
    label: str = Field("", alias="lineLabel")


class _Order(BaseModel):
    name: str = ""
    lines: list[_Line] = []
    tags: set[str] = set()
    names: dict[str, str] = {}
    parts: Annotated[list[str], BeforeValidator(lambda text: text.split(","))] = []
    meta: Any = None
    secret: SecretStr = SecretStr("")
    code: str = ""
    separator: str = "\x00"  # the model's own, which no client sent

    @classmethod
    def messages(cls) -> dict[str, str]:
        return {"code.nul_character": "Not this :attribute."}


async def _errors(data: Any, *rules: Any) -> dict[str, list[str]]:
    with pytest.raises(ValidationError) as caught:
        await validate(_Order, data, *rules)
    return caught.value.errors


@pytest.mark.parametrize(
    ("raw", "path"),
    [
        (rb'{"name": "a\u0000b"}', "name"),
        (rb'{"lines": [{}, {"lineLabel": "\u0000"}]}', "lines.1.lineLabel"),
        (rb'{"tags": ["\u0000"]}', "tags.0"),
        (rb'{"names": {"a.b": "\u0000"}}', "names.a.b"),
        (rb'{"names": {"a\u0000b": "x"}}', "names.ab"),
        (rb'{"parts": "a\u0000,b"}', "parts"),
        (rb'{"meta": {"a": ["\u0000"]}}', "meta.a.0"),
        (rb'{"secret": "\u0000"}', "secret"),
        (rb'{"unknown": "\u0000"}', "unknown"),
    ],
)
async def test_a_nul_is_refused_under_the_name_that_was_sent(raw: bytes, path: str) -> None:
    errors = await _errors(raw)
    named = path.replace("_", " ")
    assert errors == {path: [f"The {named} field must not contain a NUL character."]}


async def test_an_escaped_backslash_is_no_nul() -> None:
    assert (await validate(_Order, rb'{"name": "\\u0000"}')).name == r"\u0000"
    assert (await validate(_Order, {"name": r"\u0000"})).name == r"\u0000"


async def test_the_message_can_be_replaced() -> None:
    assert await _errors({"code": "\x00"}) == {"code": ["Not this code."]}


async def test_no_rule_sees_a_nul_also_next_to_another_error() -> None:
    seen: list[Any] = []

    async def look_up(value: Any, ctx: Any) -> None:
        seen.append(value)

    errors = await _errors({"name": "\x00", "lines": "x"}, field("name", Custom(look_up)))
    assert set(errors) == {"name", "lines"}
    assert seen == []


@pytest.fixture
async def orders_db(db_url: str) -> AsyncGenerator[DB]:
    handle = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await handle.exec("CREATE TABLE nul_orders (name text)")
        yield handle
    finally:
        await handle.close()


type _Send = Callable[[TestClient], Any]


@pytest.mark.parametrize(
    "send",
    [
        lambda client: client.post("/api/orders", json={"name": "a\x00b"}),
        lambda client: client.post("/api/orders?x=1", json={"name": "a\x00b"}),
        lambda client: client.post("/api/orders", data={"name": "a\x00b"}),
    ],
    ids=["json", "json-and-query", "form"],
)
async def test_a_request_with_a_nul_is_unprocessable(orders_db: DB, send: _Send) -> None:
    async def store(request: Request) -> Response:
        order = await validate_request(request, _Order)
        await orders_db.table("nul_orders").insert({"name": order.name})
        return json_response({})

    def register(r: Any) -> None:
        r.post("/orders", store)

    async with TestClient(Options(db=orders_db, routes=Routes(api=register))) as client:
        response = await send(client)
    response.assert_status(422)
    assert list(response.json()["errors"]) == ["name"]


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
