"""Tests for OpenAPI runtime AST validation inference and route middleware introspection."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, OpenAPIConfig, Options, Routes, db, orm
from karu.auth import Authenticate, via
from karu.openapi import generate_openapi, openapi
from karu.pagination import cursor_paginate_query
from karu.rate import Throttle
from karu.routing import Router
from karu.validation import HandlePrecognition
from karu.web import Request, Response, json_response


class ArticleCreate(BaseModel):
    title: str
    body: str


class ArticleFilter(BaseModel):
    tag: str | None = None
    page: int = 1


class ExplicitBody(BaseModel):
    custom: str


async def _dummy_user(request: Request) -> dict[str, int]:
    del request
    return {"id": 1}


async def test_openapi_infers_in_body_validate_and_validate_query_models() -> None:
    class LocalQuery(BaseModel):
        q: str

    async def create_article(request: Request) -> Response:
        data = await request.validate(ArticleCreate)
        return json_response({"title": data.title}, status=201)

    async def search_articles(request: Request) -> Response:
        query = await request.validate_query(ArticleFilter)
        return json_response({"page": query.page})

    async def local_search(request: Request) -> Response:
        query = await request.validate_query(LocalQuery)
        return json_response({"q": query.q})

    async def non_pydantic_validate(request: Request) -> Response:
        # Must not crash or emit a schema when the argument is not a BaseModel subclass
        data = await request.validate(dict)  # type: ignore[arg-type]
        return json_response({"ok": bool(data)})

    async def multi_validate(request: Request) -> Response:
        first = await request.validate(ArticleCreate)
        _second = await request.validate(ExplicitBody)
        return json_response({"title": first.title})

    def _api(router: Router) -> None:
        router.post("/articles", create_article)
        router.get("/articles", search_articles)
        router.get("/local-search", local_search)
        router.post("/raw", non_pydantic_validate)
        router.post("/multi", multi_validate)
        router.match(("GET", "POST"), "/dual", create_article)

    app = App(Options(routes=Routes(api=_api), openapi=OpenAPIConfig(title="Introspect API")))
    try:
        spec = generate_openapi(app)
        paths = spec["paths"]

        post_op = paths["/api/articles"]["post"]
        assert post_op["requestBody"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ArticleCreate"
        }
        assert "422" in post_op["responses"]
        assert "ArticleCreate" in spec["components"]["schemas"]

        get_op = paths["/api/articles"]["get"]
        param_names = {p["name"] for p in get_op["parameters"]}
        assert param_names == {"tag", "page"}
        assert "422" in get_op["responses"]

        local_op = paths["/api/local-search"]["get"]
        assert [p["name"] for p in local_op["parameters"]] == ["q"]
        assert "422" in local_op["responses"]

        raw_op = paths["/api/raw"]["post"]
        assert "requestBody" not in raw_op

        multi_op = paths["/api/multi"]["post"]
        assert multi_op["requestBody"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ArticleCreate"
        }

        # Multi-method route with body validation only emits 422 on body methods
        assert "422" in paths["/api/dual"]["post"]["responses"]
        assert "422" not in paths["/api/dual"]["get"]["responses"]
    finally:
        await app.close()


async def test_openapi_middleware_introspection_and_explicit_override_precedence() -> None:
    async def protected_handler(request: Request) -> Response:
        del request
        return json_response({"ok": True})

    async def via_protected(request: Request) -> Response:
        del request
        return json_response({"ok": True})

    async def via_optional(request: Request) -> Response:
        del request
        return json_response({"ok": True})

    async def throttled_precog(request: Request) -> Response:
        del request
        return json_response({"ok": True})

    @openapi(
        request_body=ExplicitBody,
        security=(),
        responses={401: {"description": "Custom 401"}},
    )
    async def overridden_handler(request: Request) -> Response:
        data = await request.validate(ArticleCreate)
        return json_response({"title": data.title})

    def _api(router: Router) -> None:
        router.get("/protected", protected_handler).middleware(Authenticate())
        router.get("/via-auth", via_protected).middleware(via(_dummy_user))
        router.get("/via-opt", via_optional).middleware(via(_dummy_user).optional())
        router.post("/limited", throttled_precog).middleware(
            Throttle(60, 60),
            HandlePrecognition(),
        )
        router.post("/override", overridden_handler).middleware(Authenticate())

    app = App(Options(routes=Routes(api=_api), openapi=OpenAPIConfig(title="Middleware API")))
    try:
        spec = generate_openapi(app)
        paths = spec["paths"]

        # Authenticate reads the session cookie, so it attaches that scheme and 401
        prot = paths["/api/protected"]["get"]
        assert prot["security"] == [{"sessionAuth": []}]
        assert "401" in prot["responses"]
        assert spec["components"]["securitySchemes"]["sessionAuth"] == {
            "type": "apiKey",
            "in": "cookie",
            "name": app.config.session.cookie,
        }
        assert spec["components"]["securitySchemes"]["bearerAuth"] == {
            "type": "http",
            "scheme": "bearer",
        }

        # Required ViaGuard attaches bearerAuth and 401; optional ViaGuard does not
        via_op = paths["/api/via-auth"]["get"]
        assert via_op["security"] == [{"bearerAuth": []}]
        assert "401" in via_op["responses"]

        opt_op = paths["/api/via-opt"]["get"]
        assert "security" not in opt_op
        assert "401" not in opt_op["responses"]

        # Throttle adds 429; HandlePrecognition adds 422
        lim_op = paths["/api/limited"]["post"]
        assert "429" in lim_op["responses"]
        assert "422" in lim_op["responses"]

        # Explicit @openapi(...) takes precedence over AST and middleware defaults
        ov_op = paths["/api/override"]["post"]
        assert ov_op["requestBody"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ExplicitBody"
        }
        assert ov_op["security"] == []
        assert ov_op["responses"]["401"] == {"description": "Custom 401"}
    finally:
        await app.close()


async def test_openapi_infers_the_404_of_a_lookup_by_key() -> None:
    class Base(orm.Model, DeclarativeBase):
        pass

    class Post(Base):
        __tablename__ = "openapi_posts"

        id: Mapped[int] = mapped_column(primary_key=True, init=False)

    async def find_post(request: Request) -> Response:
        async with db.session() as session:
            return json_response(await orm.from_key(session, Post, request.query_params.get("id")))

    def routes(router: Router) -> None:
        router.get("/post", find_post)

    application = App(Options(routes=Routes(web=routes)))
    try:
        assert "404" in generate_openapi(application)["paths"]["/post"]["get"]["responses"]
    finally:
        await application.close()


async def _parameters(handler: Any, **meta: Any) -> dict[str, Any]:
    app = App(Options(routes=Routes(api=lambda r: r.get("/items", handler).openapi(**meta))))
    operation = generate_openapi(app, OpenAPIConfig())["paths"]["/api/items"]["get"]
    return {param["name"]: param for param in operation["parameters"]}


async def test_query_parameters_keep_their_defaults() -> None:
    class Filter(BaseModel):
        per_page: Annotated[int, Field(ge=1, le=100)] = 15
        order: Literal["asc", "desc"] = "desc"
        tag: str | None = None
        page: int

    class OtherFilter(BaseModel):
        per_page: Annotated[int, Field(ge=1, le=100)] = 30

    async def index(request: Request) -> Response:
        return json_response((await request.validate_query(Filter)).model_dump())

    async def other(request: Request) -> Response:
        return json_response((await request.validate_query(OtherFilter)).model_dump())

    found = await _parameters(index)
    assert found["per_page"]["schema"] == {
        "type": "integer",
        "minimum": 1,
        "maximum": 100,
        "default": 15,
    }
    assert found["order"]["schema"]["default"] == "desc"
    assert "default" not in found["tag"]["schema"]
    assert found["page"] == {
        "name": "page",
        "in": "query",
        "required": True,
        "schema": {"type": "integer"},
    }
    assert (await _parameters(other))["per_page"]["schema"]["default"] == 30


async def test_the_cursor_of_a_list_is_a_query_parameter() -> None:
    async def direct(request: Request) -> Response:
        page = await cursor_paginate_query(
            db.table("items"), cursor=request.query_params.get("cursor")
        )
        return json_response(page)

    class Base(DeclarativeBase):
        pass

    class Item(orm.Model, Base):
        __tablename__ = "items"
        id: Mapped[int] = mapped_column(primary_key=True)

    async def named(request: Request) -> Response:
        after = request.query_params.get("after")
        async with db.session() as session:
            return json_response(await orm.cursor_paginate(session, select(Item), cursor=after))

    class Filter(BaseModel):
        cursor: str | None = None

    async def validated(request: Request) -> Response:
        wanted = await request.validate_query(Filter)
        page = await cursor_paginate_query(db.table("items"), cursor=wanted.cursor)
        return json_response(page)

    cursor = (await _parameters(direct))["cursor"]
    assert cursor == {
        "name": "cursor",
        "in": "query",
        "required": False,
        "schema": {"type": "string"},
    }
    assert list(await _parameters(direct, query={"cursor": str, "size": int})) == ["cursor", "size"]
    assert list(await _parameters(named)) == ["after"]
    assert list(await _parameters(validated)) == ["cursor"]


async def test_openapi_source_cache_with_shared_helper_and_unhashable_callable() -> None:
    class FirstBody(BaseModel):
        a: str

    class SecondBody(BaseModel):
        b: int

    async def _validate_with(request: Request, model: type[BaseModel]) -> Response:
        data = await request.validate(model)
        return json_response(data.model_dump())

    async def first(request: Request) -> Response:
        return await _validate_with(request, FirstBody)

    async def second(request: Request) -> Response:
        return await _validate_with(request, SecondBody)

    class UnhashableHandler:
        __hash__ = None  # type: ignore[assignment]

        def __eq__(self, other: object) -> bool:
            return self is other

        async def __call__(self, request: Request) -> Response:
            del request
            return json_response({"ok": True})

    def routes(router: Router) -> None:
        router.post("/first", first)
        router.post("/second", second)
        router.get("/unhashable", UnhashableHandler())

    app = App(Options(routes=Routes(api=routes)))
    try:
        spec = generate_openapi(app, OpenAPIConfig())
        paths = spec["paths"]
        assert paths["/api/first"]["post"]["requestBody"]["content"]["application/json"][
            "schema"
        ] == {"$ref": "#/components/schemas/FirstBody"}
        assert paths["/api/second"]["post"]["requestBody"]["content"]["application/json"][
            "schema"
        ] == {"$ref": "#/components/schemas/SecondBody"}
        assert "get" in paths["/api/unhashable"]
    finally:
        await app.close()
