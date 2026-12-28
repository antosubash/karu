"""Regression tests: the OpenAPI document describes what the app accepts and returns."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, ClassVar

import pytest
from pydantic import MISSING, BaseModel, Field, computed_field
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, OpenAPIConfig, Options, Routes, orm
from karu.auth import Authenticate, via
from karu.console import Console
from karu.openapi import generate_openapi, render_scalar_ui, render_swagger_ui
from karu.openapi.generator import _infer_return_type
from karu.openapi.schema import SchemaRegistry, is_schema_candidate
from karu.pagination import Paginator
from karu.testing import TestClient
from karu.validation import UploadedFile, validate_request
from karu.web import Request, Response, json_response


class Note(BaseModel):
    title: str


class Person(BaseModel):
    first_name: str = Field(alias="firstName")

    @computed_field
    @property
    def full(self) -> str:
        return self.first_name


class Page[T](BaseModel):
    items: list[T]


class Upload(BaseModel):
    title: str
    files: list[UploadedFile]


class Filters(BaseModel):
    search: str = Field(validation_alias="q", default="")
    tag: str | MISSING = MISSING
    page: int


@dataclass
class Form:
    title: str


@dataclass
class Search:
    dont_flash: ClassVar[set[str]] = {"q"}
    term: str = Field(alias="q")
    tags: list[str] = field(default_factory=list)


async def store(request: Request) -> Response:
    return json_response((await validate_request(request, Note)).title)


async def index(request: Request) -> Response:
    await validate_request(request, Filters, query_only=True)
    return json_response([])


async def form(request: Request) -> Response:
    return json_response((await request.validate(Form)).title)


async def upload(request: Request) -> Response:
    return json_response((await request.validate(Upload)).title)


async def search(request: Request) -> Response:
    return json_response((await request.validate_query(Search)).term)


async def as_dataclass(request: Request) -> Form:
    raise NotImplementedError


async def paged(request: Request) -> Page[Note]:
    raise NotImplementedError


async def person(request: Request) -> Response:
    return json_response(await request.validate(Person))


async def _document(register: Any, **options: Any) -> dict[str, Any]:
    app = App(Options(routes=Routes(api=register), **options))
    try:
        return generate_openapi(app)
    finally:
        await app.close()


async def test_bodies_queries_and_responses_match_the_handlers() -> None:
    def _api(router: Any) -> None:
        router.post("/notes", store)
        router.get("/notes", index)
        router.post("/form", form)
        router.post("/upload", upload)
        router.get("/paged", paged)
        router.get("/form", as_dataclass)
        router.get("/search", search)
        router.post("/person", person).openapi(response=Person)

    spec = await _document(_api)
    paths, schemas = spec["paths"], spec["components"]["schemas"]

    body = paths["/api/notes"]["post"]["requestBody"]["content"]["application/json"]["schema"]
    assert body == {"$ref": "#/components/schemas/Note"}
    assert "422" in paths["/api/notes"]["post"]["responses"]
    query = {param["name"]: param["required"] for param in paths["/api/notes"]["get"]["parameters"]}
    assert query == {"q": False, "tag": False, "page": True}
    assert "requestBody" in paths["/api/form"]["post"]
    params = paths["/api/search"]["get"]["parameters"]
    assert {param["name"]: param["required"] for param in params} == {"q": True, "tags": False}

    returned = paths["/api/form"]["get"]["responses"]["200"]["content"]["application/json"]
    assert returned["schema"] == {"$ref": "#/components/schemas/Form"}

    content = paths["/api/upload"]["post"]["requestBody"]["content"]
    assert list(content) == ["multipart/form-data"]
    item = schemas["Upload"]["properties"]["files"]["items"]
    assert item == {"type": "string", "format": "binary"}

    assert all(re.fullmatch(r"[A-Za-z0-9._-]+", name) for name in schemas)
    assert set(schemas["Person-Input"]["properties"]) == {"firstName"}
    assert set(schemas["Person-Output"]["properties"]) == {"first_name", "full"}


class _Client:
    @property
    def conn(self) -> Any:
        raise RuntimeError("not connected yet")


client = _Client()


async def ping(request: Request) -> Response:
    await client.conn.ping()
    return json_response([])


async def test_building_the_document_does_not_need_live_objects() -> None:
    spec = await _document(lambda router: router.post("/ping", ping) and None)
    assert "/api/ping" in spec["paths"]


class _Base(orm.Model, DeclarativeBase):
    pass


class Account(_Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN, default="")


async def account(request: Request) -> Account:
    raise NotImplementedError


async def test_hidden_columns_stay_out_of_responses() -> None:
    spec = await _document(lambda router: router.get("/me", account) and None)
    content = spec["paths"]["/api/me"]["get"]["responses"]["200"]["content"]
    schema = content["application/json"]["schema"]
    assert "email" in schema["properties"]
    assert "password" not in schema["properties"]
    assert "password" not in schema["required"]


class Opaque:
    pass


class Broken(BaseModel):
    @classmethod
    def __get_pydantic_json_schema__(cls, schema: Any, handler: Any) -> Any:
        raise RuntimeError("no schema")


def test_a_paginator_is_not_described_by_its_fields() -> None:
    assert not is_schema_candidate(Paginator[Note])
    assert is_schema_candidate(Page[Note])


def test_an_undescribable_type_keeps_its_outer_shape() -> None:
    registry = SchemaRegistry()
    schemas = [registry.schema_for(tp) for tp in (dict[str, Opaque], list[Broken], Note)]
    registry.resolve()
    assert schemas == [
        {"type": "object", "additionalProperties": {}},
        {"type": "array", "items": {"title": "Broken", "type": "object"}},
        {"$ref": "#/components/schemas/Note"},
    ]


async def test_response_schema_has_the_keys_that_are_sent() -> None:
    routes = Routes(api=lambda router: router.post("/person", person) and None)
    async with TestClient(Options(routes=routes)) as client:
        res = await client.post_json("/api/person", {"firstName": "a"})
        assert res.json() == {"first_name": "a", "full": "a"}


async def test_routes_that_differ_only_by_domain_warn() -> None:
    def _api(router: Any) -> None:
        router.domain("a.test").get("/x", index)
        router.domain("b.test").get("/x", paged)

    with pytest.warns(UserWarning, match="GET /api/x"):
        spec = await _document(_api)
    assert "parameters" in spec["paths"]["/api/x"]["get"]


async def test_export_uses_the_environment_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    monkeypatch.setenv("OPENAPI_ENABLED", "true")
    spec = await _document(
        lambda router: None,
        configure=lambda cfg, _: replace(cfg, openapi=replace(cfg.openapi, title="Env title")),
    )
    assert spec["info"]["title"] == "Env title"


async def test_export_works_while_the_docs_routes_are_off(tmp_path: Path) -> None:
    out = tmp_path / "openapi.json"
    app = App(Options(openapi=OpenAPIConfig(title="Private API", enabled=False)))
    try:
        assert await Console(app=app).arun(["openapi:export", "-o", str(out)], enter_app=False) == 0
    finally:
        await app.close()
    assert json.loads(out.read_text())["info"]["title"] == "Private API"


async def test_a_token_or_a_session_is_enough_when_the_route_accepts_both() -> None:
    token = via(lambda _request: None)

    def _api(router: Any) -> None:
        router.get("/either", index).middleware(token.optional(), Authenticate())
        router.get("/token", index).middleware(token, Authenticate())
        router.get("/fallback", index).middleware(token.or_session(object()).or_(lambda _: None))

    paths = (await _document(_api))["paths"]
    either = [{"bearerAuth": []}, {"sessionAuth": []}]
    assert paths["/api/either"]["get"]["security"] == either
    assert paths["/api/fallback"]["get"]["security"] == either
    assert paths["/api/token"]["get"]["security"] == [{"bearerAuth": []}]


async def test_document_is_built_once(monkeypatch: pytest.MonkeyPatch) -> None:
    import karu.openapi.ui as ui

    built: list[int] = []
    original = ui.generate_openapi
    monkeypatch.setattr(
        ui, "generate_openapi", lambda *a, **kw: built.append(1) or original(*a, **kw)
    )
    routes = Routes(api=lambda router: router.post("/notes", store) and None)
    async with TestClient(Options(routes=routes, openapi=OpenAPIConfig())) as client:
        first, second = await client.get("/openapi.json"), await client.get("/openapi.json")
        assert first.json() == second.json()
        assert first.headers["content-type"] == "application/json"
    assert built == [1]


def test_docs_pages_load_pinned_scripts_with_a_checksum() -> None:
    pages = render_swagger_ui(title="x", spec_url="/s") + render_scalar_ui(title="x", spec_url="/s")
    tags = re.findall(r"<(?:script|link)[^>]*jsdelivr[^>]*>", pages)
    assert len(tags) == 3
    for tag in tags:
        assert re.search(r"@\d+\.\d+\.\d+/", tag)
        assert re.search(r'integrity="sha384-[A-Za-z0-9+/]{64}" crossorigin="anonymous"', tag)


class _Special(Response):
    pass


def test_a_response_among_the_return_types_is_not_described() -> None:
    assert _infer_return_type({"return": Response | None}) is None
    assert _infer_return_type({"return": Annotated[Response, "x"]}) is None
    assert _infer_return_type({"return": Response | _Special}) is None
    assert _infer_return_type({"return": Note | Response}) is Note
    assert _infer_return_type({"return": Note | None}) == Note | None


async def test_the_served_document_is_strict_json() -> None:
    class _Limits(BaseModel):
        top: float = float("inf")

    async def save(request: Request, body: _Limits) -> Response:
        return json_response(None)

    options = Options(
        openapi=OpenAPIConfig(enabled=True), routes=Routes(api=lambda r: r.post("/limits", save))
    )
    async with TestClient(options) as client:
        text = (await client.get("/openapi.json")).text
    assert "/api/limits" in text
    assert "Infinity" not in text
