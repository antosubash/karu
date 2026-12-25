"""A client that is generated from the document works against the app."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, OpenAPIConfig, Options, Routes, auth, orm
from karu.auth import RequireVerifiedEmail, authorize
from karu.openapi import generate_openapi
from karu.pagination import CursorPaginator, Paginator
from karu.routing import Router
from karu.testing import TestClient
from karu.validation import validate_request
from karu.web import (
    ForbiddenError,
    HttpError,
    Request,
    Response,
    abort,
    created,
    json_response,
    no_content,
)
from karu.web.errors import Errors


class Entry(BaseModel):
    minutes: int


class Filters(BaseModel):
    project: str = ""
    limit: int = 10


class _Base(orm.Model, DeclarativeBase):
    pass


class Record(_Base):
    __tablename__ = "openapi_client_records"

    id: Mapped[int] = mapped_column(primary_key=True, default=None)
    secret: Mapped[str] = mapped_column(default="", info=orm.HIDDEN)


def _document(register: Any, **options: Any) -> dict[str, Any]:
    app = App(Options(routes=Routes(api=register), openapi=OpenAPIConfig(), **options))
    return generate_openapi(app)


def _operation(handler: Any, method: str = "get") -> dict[str, Any]:
    doc = _document(lambda r: getattr(r, method)("/things", handler))
    return doc["paths"]["/api/things"][method]


def _schema(response: dict[str, Any]) -> str:
    return response["content"]["application/json"]["schema"]["$ref"].rpartition("/")[2]


async def _filters(request: Request) -> Filters:
    return await request.validate_query(Filters)


async def _validated(request: Request, model: type[Any]) -> Any:
    return await request.validate_query(model)


def _stored(entry: Entry) -> Response:
    return created({"minutes": entry.minutes})


def _find_or_404(found: object) -> None:
    if found is None:
        abort(404)


def _passed_on(response: Response) -> Response:
    return response


async def _index(request: Request) -> Response:
    return json_response([])


def _names(operation: dict[str, Any]) -> list[str]:
    return [parameter["name"] for parameter in operation.get("parameters", [])]


async def test_the_status_of_created_and_no_content_is_read_from_the_handler() -> None:
    async def store(request: Request) -> Response:
        return created({}).with_header("x-thing", "1")

    async def through_a_name(request: Request) -> Response:
        response = created({})
        return _passed_on(response)

    async def through_a_helper(request: Request) -> Response:
        return _stored(await request.validate(Entry))

    async def destroy(request: Request) -> Response:
        return no_content()

    async def upsert(request: Request) -> Response:
        if request.query_params.get("new"):
            return json_response({}, status=201)
        return json_response({})

    for handler in (store, through_a_name, through_a_helper):
        assert "201" in _operation(handler, "post")["responses"]
        assert "200" not in _operation(handler, "post")["responses"]
    assert list(_operation(destroy, "delete")["responses"]) == ["204"]
    assert list(_operation(upsert)["responses"]) == ["200", "201"]


async def test_a_declared_model_goes_to_the_status_that_the_handler_returns() -> None:
    async def store(request: Request) -> Response:
        return created({})

    doc = _document(lambda r: r.post("/things", store).openapi(response=Entry))
    responses = doc["paths"]["/api/things"]["post"]["responses"]
    assert _schema(responses["201"]) == "Entry"
    assert "200" not in responses


async def test_a_declared_status_wins() -> None:
    async def store(request: Request) -> Response:
        return created({})

    doc = _document(lambda r: r.post("/things", store).openapi(response_status=202))
    assert list(doc["paths"]["/api/things"]["post"]["responses"]) == ["202"]


async def test_a_bodiless_status_refuses_a_response_model() -> None:
    with pytest.raises(ValueError, match="no body"):
        Router().get("/things", _index).openapi(response=Entry, response_status=204)


async def test_query_models_are_found_in_helpers() -> None:
    async def direct(request: Request) -> Response:
        return json_response((await _filters(request)).project)

    async def given(request: Request) -> Response:
        return json_response(await _validated(request, Filters))

    async def on_get(request: Request) -> Response:
        return json_response(await request.validate(Filters))

    for handler in (direct, given, on_get):
        operation = _operation(handler)
        assert _names(operation) == ["project", "limit"]
        assert "422" in operation["responses"]


async def test_a_model_that_cannot_be_told_warns_unless_declared() -> None:
    async def unknown(request: Request) -> Response:
        model = Filters if request.query_params else Entry
        return json_response(await request.validate_query(model))

    with pytest.warns(UserWarning, match=r"openapi\(query=Model\)"):
        _operation(unknown)
    doc = _document(lambda r: r.get("/things", unknown).openapi(query=Filters))
    assert _names(doc["paths"]["/api/things"]["get"]) == ["project", "limit"]


async def test_errors_are_listed_with_their_json() -> None:
    async def policy_free(request: Request) -> Response:
        _find_or_404(None)
        if request.query_params:
            raise ForbiddenError()
        abort(409)

    responses = _operation(policy_free)["responses"]
    for code in ("403", "404", "409"):
        assert _schema(responses[code]) == "KaruError"

    doc = _document(
        lambda r: r.post("/things/{id:int}", _store_entry).middleware(RequireVerifiedEmail)
    )
    responses = doc["paths"]["/api/things/{id}"]["post"]["responses"]
    assert {"401", "403", "404", "422"} <= set(responses)
    assert _schema(responses["422"]) == "KaruValidationError"


async def test_a_handler_that_needs_a_signed_in_user_lists_the_401() -> None:
    async def profile(request: Request) -> Response:
        return json_response({"id": auth.require_user().id})

    assert _schema(_operation(profile)["responses"]["401"]) == "KaruError"


async def _store_entry(request: Request) -> Response:
    await authorize(_ability)
    return created(await validate_request(request, Entry))


_ability: Any = None


async def test_errors_of_an_app_that_renders_its_own_have_no_schema() -> None:
    async def show(request: Request) -> Response:
        abort(404)

    async def render(request: Request, exc: BaseException) -> Response | None:
        return None

    doc = _document(lambda r: r.get("/things", show), errors=Errors(render=render))
    assert "content" not in doc["paths"]["/api/things"]["get"]["responses"]["404"]


async def test_paginators_and_models_have_the_shape_of_their_json() -> None:
    def register(r: Router) -> None:
        r.get("/cursor", _index).openapi(response=CursorPaginator[Record])
        r.get("/pages", _index).openapi(response=Paginator[Entry])

    doc = _document(register)
    schemas = doc["components"]["schemas"]
    for path, model, paginator in (
        ("/api/cursor", "Record", CursorPaginator([], 1, None, None, False)),
        ("/api/pages", "Entry", Paginator([], 0, 1, 1)),
    ):
        responses = doc["paths"][path]["get"]["responses"]
        page = schemas[_schema(responses["200"])]
        assert set(page["properties"]) == set(paginator.to_dict())
        item = page["properties"]["items"]["items"]
        if "$ref" in item:  # a database model is written out where it is used
            item = schemas[item["$ref"].rpartition("/")[2]]
        assert item["title"] == model
        assert "secret" not in item["properties"]
    assert "400" in doc["paths"]["/api/cursor"]["get"]["responses"]


async def test_operations_are_named_and_tagged_after_their_routes() -> None:
    def register(r: Router) -> None:
        r.name("api.v1.").prefix("v1").group(lambda g: g.get("/entries", _index).name("list"))
        r.get("/reports", _index)
        r.match(("PUT", "PATCH"), "/notes", _index).name("notes.update")

    paths = _document(register)["paths"]
    listed = paths["/api/v1/entries"]["get"]
    assert (listed["operationId"], listed["tags"]) == ("api_v1_list", ["v1"])
    assert paths["/api/reports"]["get"]["tags"] == ["reports"]
    assert paths["/api/notes"]["put"]["operationId"] == "put_notes_update"
    assert paths["/api/notes"]["patch"]["operationId"] == "patch_notes_update"


async def test_the_app_answers_as_the_document_says() -> None:
    async def store(request: Request) -> Response:
        entry = await request.validate(Entry)
        return created({"minutes": entry.minutes})

    def register(r: Router) -> None:
        r.post("/things", store).openapi(response=Entry)

    app = App(Options(routes=Routes(api=register), openapi=OpenAPIConfig()))
    responses = generate_openapi(app)["paths"]["/api/things"]["post"]["responses"]
    async with TestClient(app) as client:
        made = await client.post_json("/api/things", {"minutes": 5})
        refused = await client.post_json("/api/things", {})
    assert str(made.status_code) in responses
    assert Entry.model_validate(made.json())
    assert set(refused.json()) == {"message", "errors"}
    assert str(refused.status_code) in responses


async def test_a_response_that_is_changed_keeps_its_status() -> None:
    async def store(request: Request) -> Response:
        response = created({})
        response = response.with_header("x-thing", "1")
        return response  # noqa: RET504

    async def destroy(request: Request) -> Response:
        return Response(status=204)

    assert "200" not in _operation(store, "post")["responses"]
    assert list(_operation(destroy, "delete")["responses"]) == ["204"]


class _Unready:
    def __getattr__(self, name: str) -> Any:
        raise RuntimeError("not configured yet")


_lazy = _Unready()


async def test_reading_a_handler_runs_none_of_the_apps_code() -> None:
    async def ping(request: Request) -> Response:
        _lazy.client.ping()
        return json_response({})

    assert "200" in _operation(ping)["responses"]


async def test_an_error_with_a_computed_status_is_not_listed_as_a_500() -> None:
    async def show(request: Request) -> Response:
        code = 409
        raise HttpError("taken", status_code=code)

    assert "500" not in _operation(show)["responses"]


async def test_a_validate_model_that_cannot_be_told_warns_on_get() -> None:
    async def show(request: Request) -> Response:
        model = Filters if request.query_params else Entry
        return json_response(await request.validate(model))

    with pytest.warns(UserWarning, match=r"openapi\(query=Model\)"):
        _operation(show)


async def test_a_query_mapping_adds_to_the_validated_model() -> None:
    async def show(request: Request) -> Response:
        return json_response(await request.validate_query(Filters))

    doc = _document(lambda r: r.get("/things", show).openapi(query={"cursor": str}))
    operation = doc["paths"]["/api/things"]["get"]
    assert _names(operation) == ["cursor", "project", "limit"]
    assert "422" in operation["responses"]


async def test_a_paginator_inside_another_type_has_the_shape_of_its_json() -> None:
    def register(r: Router) -> None:
        r.get("/maybe", _index).openapi(response=Paginator[Entry] | None)
        r.get("/many", _index).openapi(response=list[Paginator[Entry]])

    schemas = _document(register)["components"]["schemas"]
    page = next(schema for name, schema in schemas.items() if name.startswith("Page"))
    assert {"from", "to", "last_page", "has_more_pages"} <= set(page["properties"])


async def test_an_apps_own_error_model_keeps_its_name() -> None:
    class ErrorResponse(BaseModel):
        code: str

    async def show(request: Request) -> Response:
        abort(404)

    doc = _document(lambda r: r.get("/things", show).openapi(response=ErrorResponse))
    assert "ErrorResponse" in doc["components"]["schemas"]


class _Saver:
    async def make(self, request: Request) -> object:
        return await request.validate(Entry)


@dataclass(slots=True)
class _Handlers:
    saver: _Saver

    async def store(self, request: Request) -> Response:
        return created(await self.saver.make(request))


async def test_helpers_are_found_through_slots() -> None:
    assert "requestBody" in _operation(_Handlers(_Saver()).store, "post")


async def _build() -> tuple[Response, str]:
    return json_response({}), "v1"


async def test_a_response_from_unpacking_is_not_forgotten() -> None:
    async def show(request: Request) -> Response:
        if request.query_params:
            return no_content()
        response, etag = await _build()
        response = response.with_header("etag", etag)
        return response  # noqa: RET504

    assert list(_operation(show)["responses"]) == ["200", "204"]


class _UnsetSlot(_Unready):
    __slots__ = ("client",)


_unset = _UnsetSlot()


async def test_an_unset_slot_runs_none_of_the_apps_code() -> None:
    async def ping(request: Request) -> Response:
        await _unset.client.send()
        return json_response({})

    assert "200" in _operation(ping)["responses"]
