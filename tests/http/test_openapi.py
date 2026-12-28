"""Tests for OpenAPI 3.1.0 generation, route metadata, Swagger UI, Scalar UI, and CLI export."""

from __future__ import annotations

import io
import json
from typing import Annotated, Any, cast
from uuid import UUID

from pydantic import MISSING, BaseModel, ConfigDict, Field
from rich.console import Console as RichConsole

from karu import App, OpenAPIConfig, Options, Routes, SecretStr
from karu.console import Console
from karu.crypt.types import Encrypted, Hidden
from karu.openapi import generate_openapi, openapi, render_scalar_ui, render_swagger_ui
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, Response, json_response, text


class Address(BaseModel):
    city: str
    zip_code: str = Field(description="Postal code")


class UserCreate(BaseModel):
    email: str
    password: SecretStr
    address: Address
    nickname: str | MISSING = MISSING


class UserOut(BaseModel):
    id: int
    email: str
    address: Address


class VaultPayload(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    token: SecretStr
    secret_blob: Encrypted[str]
    internal_note: Hidden[str]
    opaque: object


class ListQuery(BaseModel):
    page: int = 1
    search: str | None = Field(default=None, description="Search query")
    limit: int = Field(default=20, alias="per_page")


async def _ok(request: Request) -> Response:
    del request
    return text("ok")


async def test_openapi_disabled_by_default_and_when_enabled_false() -> None:
    async with TestClient(Options()) as client:
        (await client.get("/openapi.json")).assert_not_found()
        (await client.get("/docs")).assert_not_found()
        (await client.get("/scalar")).assert_not_found()

    disabled_opts = Options(openapi=OpenAPIConfig(title="Disabled", enabled=False))
    async with TestClient(disabled_opts) as client:
        (await client.get("/openapi.json")).assert_not_found()
        (await client.get("/docs")).assert_not_found()
        (await client.get("/scalar")).assert_not_found()


async def test_openapi_document_structure_path_params_and_pydantic_hoisting() -> None:
    async def get_user(request: Request) -> UserOut:
        """Fetch a user by ID.

        Returns the full user record including address.
        """
        del request
        return UserOut(id=1, email="a@b.test", address=Address(city="Vienna", zip_code="1010"))

    async def create_user(request: Request, body: UserCreate) -> UserOut:
        del request, body
        return UserOut(id=1, email="a@b.test", address=Address(city="Vienna", zip_code="1010"))

    async def list_users(request: Request) -> list[UserOut]:
        del request
        return []

    async def get_by_uuid(request: Request) -> Response:
        del request
        return json_response({"ok": True})

    async def get_by_slug(request: Request, token: UUID) -> Response:
        del request, token
        return json_response({"ok": True})

    async def ws_echo(ws: Any) -> None:
        del ws

    def _api(router: Router) -> None:
        router.get("/users", cast(Any, list_users)).name("users.index")
        router.post("/users", cast(Any, create_user)).name("users.store")
        router.get("/users/{id:int}", cast(Any, get_user)).name("users.show")
        router.get("/items/{uuid:uuid}", get_by_uuid).name("items.show")
        router.get("/articles/{slug}", _ok).name("articles.show")
        router.get("/tokens/{token}", cast(Any, get_by_slug)).name("tokens.show")
        router.get("/orders/{order_id}", _ok).where_number("order_id").name("orders.show")
        router.get("/codes/{code}", _ok).where_alpha("code").name("codes.show")
        router.websocket("/ws/chat", ws_echo)

    opts = Options(
        routes=Routes(api=_api, ready="/ready"),
        openapi=OpenAPIConfig(
            title="Karu Demo API",
            version="2.3.0",
            description="Demo specification",
            servers=(
                "https://api.example.com",
                {"url": "http://localhost:8000", "description": "Local"},
            ),
            tags=({"name": "users", "description": "User operations"},),
            security_schemes={
                "bearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
            },
        ),
    )

    async with TestClient(opts) as client:
        # Runtime typed path param constraint works for {id:int}
        (await client.get("/api/users/not-an-int")).assert_not_found()

        res = await client.get("/openapi.json")
        res.assert_ok()
        spec = res.json()

        assert spec["openapi"] == "3.1.0"
        assert spec["info"] == {
            "title": "Karu Demo API",
            "version": "2.3.0",
            "description": "Demo specification",
        }
        assert spec["servers"] == [
            {"url": "https://api.example.com"},
            {"url": "http://localhost:8000", "description": "Local"},
        ]
        assert spec["tags"] == [{"name": "users", "description": "User operations"}]
        assert spec["components"]["securitySchemes"]["bearerAuth"]["scheme"] == "bearer"

        # Paths are sorted and exclude internal/probe/UI/WS routes
        paths = spec["paths"]
        assert list(paths.keys()) == sorted(paths.keys())
        for excluded in ("/up", "/ready", "/openapi.json", "/docs", "/scalar", "/api/ws/chat"):
            assert excluded not in paths

        # HEAD/OPTIONS auto-methods are excluded
        assert set(paths["/api/users"].keys()) == {"get", "post"}

        # Path param schemas inferred from {id:int}, {uuid:uuid}, {slug}, where_number, hints
        user_get = paths["/api/users/{id}"]["get"]
        assert user_get["summary"] == "Fetch a user by ID."
        assert user_get["description"] == "Returns the full user record including address."
        assert user_get["parameters"] == [
            {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}
        ]
        assert user_get["responses"]["200"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/UserOut"
        }

        assert paths["/api/items/{uuid}"]["get"]["parameters"][0]["schema"] == {
            "type": "string",
            "format": "uuid",
        }
        assert paths["/api/articles/{slug}"]["get"]["parameters"][0]["schema"] == {"type": "string"}
        assert paths["/api/tokens/{token}"]["get"]["parameters"][0]["schema"] == {
            "type": "string",
            "format": "uuid",
        }
        assert paths["/api/orders/{order_id}"]["get"]["parameters"][0]["schema"] == {
            "type": "integer"
        }
        assert paths["/api/codes/{code}"]["get"]["parameters"][0]["schema"] == {
            "type": "string",
            "pattern": "^[A-Za-z]+$",
        }

        # POST requestBody and response hoisted into components.schemas with nested Address hoisted
        user_post = paths["/api/users"]["post"]
        assert user_post["requestBody"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/UserCreate"
        }
        assert paths["/api/users"]["get"]["responses"]["200"]["content"]["application/json"][
            "schema"
        ] == {"type": "array", "items": {"$ref": "#/components/schemas/UserOut"}}

        schemas = spec["components"]["schemas"]
        assert list(schemas.keys()) == sorted(schemas.keys())
        assert "Address" in schemas
        assert "UserCreate" in schemas
        assert "UserOut" in schemas
        assert "$defs" not in schemas["UserCreate"]
        assert schemas["UserCreate"]["properties"]["address"] == {
            "$ref": "#/components/schemas/Address"
        }
        pw_schema = schemas["UserCreate"]["properties"]["password"]
        assert pw_schema["type"] == "string"
        assert pw_schema["format"] == "password"
        assert pw_schema["writeOnly"] is True
        assert schemas["UserCreate"]["properties"]["nickname"]["type"] == "string"


async def test_route_openapi_and_decorator_overrides_and_safe_secret_types() -> None:
    @openapi(
        summary="Decorator summary",
        description="Decorator description",
        tags=("vault",),
        deprecated=True,
        security=({"bearerAuth": ()},),
    )
    async def store_secret(request: Request) -> Response:
        del request
        return json_response({"ok": True}, status=201)

    @openapi(include_in_schema=False)
    async def hidden_handler(request: Request) -> Response:
        del request
        return text("secret")

    async def annotated_list(request: Request) -> Response:
        del request
        return json_response([])

    def _api(router: Router) -> None:
        router.post("/vault", store_secret).openapi(
            summary="Route override summary",
            request_body=VaultPayload,
            responses={
                201: UserOut,
                404: {"description": "Vault not found"},
            },
            operation_id="vault_store_custom",
        )
        router.get("/hidden-decorator", hidden_handler)
        router.get("/hidden-route", _ok).openapi(include_in_schema=False)
        router.get("/search", annotated_list).openapi(
            summary="Search records",
            tags=("search",),
            query=ListQuery,
            response=dict[str, Annotated[UserOut, "item"]],
        )

    app = App(
        Options(
            routes=Routes(api=_api),
            openapi=OpenAPIConfig(title="Overrides API", include_unannotated=False),
        )
    )
    try:
        spec = generate_openapi(app)
        paths = spec["paths"]
        assert "/api/hidden-decorator" not in paths
        assert "/api/hidden-route" not in paths
        assert set(paths.keys()) == {"/api/search", "/api/vault"}

        vault_op = paths["/api/vault"]["post"]
        assert vault_op["summary"] == "Route override summary"
        assert vault_op["description"] == "Decorator description"
        assert vault_op["tags"] == ["vault"]
        assert vault_op["deprecated"] is True
        assert vault_op["security"] == [{"bearerAuth": []}]
        assert vault_op["operationId"] == "vault_store_custom"
        assert "201" in vault_op["responses"]
        assert vault_op["responses"]["404"] == {"description": "Vault not found"}

        # SecretStr / Encrypted / Hidden / arbitrary object did not crash schema generation
        vault_schema = spec["components"]["schemas"]["VaultPayload"]
        assert vault_schema["properties"]["token"]["writeOnly"] is True
        assert vault_schema["properties"]["secret_blob"]["writeOnly"] is True
        assert vault_schema["properties"]["internal_note"]["writeOnly"] is True

        # Query parameters extracted from Pydantic model (including alias & description)
        search_params = {p["name"]: p for p in paths["/api/search"]["get"]["parameters"]}
        assert set(search_params.keys()) == {"page", "search", "per_page"}
        assert search_params["search"]["description"] == "Search query"
        assert search_params["per_page"]["in"] == "query"
        assert paths["/api/search"]["get"]["responses"]["200"]["content"]["application/json"][
            "schema"
        ] == {"type": "object", "additionalProperties": {"$ref": "#/components/schemas/UserOut"}}
    finally:
        await app.close()


async def test_swagger_and_scalar_ui_mounting_disable_flags_and_xss_escaping() -> None:
    opts = Options(
        openapi=OpenAPIConfig(
            title='Evil </script><script>alert("xss")</script>',
            spec_path="/schema/openapi.json",
            swagger_path="/swagger",
            scalar_path="/ref",
        )
    )
    async with TestClient(opts) as client:
        spec_res = await client.get("/schema/openapi.json")
        spec_res.assert_ok()
        assert spec_res.json()["openapi"] == "3.1.0"

        swagger_res = await client.get("/swagger")
        swagger_res.assert_ok()
        assert "text/html" in swagger_res.headers["content-type"]
        assert "SwaggerUIBundle" in swagger_res.text
        # Without its CDN the page says why it is empty.
        assert "could not reach" in swagger_res.text
        assert "/schema/openapi.json" in swagger_res.text
        assert "</script><script>alert" not in swagger_res.text

        scalar_res = await client.get("/ref")
        scalar_res.assert_ok()
        assert "could not reach" in scalar_res.text
        assert "text/html" in scalar_res.headers["content-type"]
        assert "@scalar/api-reference" in scalar_res.text
        assert "/schema/openapi.json" in scalar_res.text
        assert "</script><script>alert" not in scalar_res.text

    # Direct renderer XSS check with malicious spec_url
    evil_url = '/openapi.json"</script><script>alert(1)</script>'
    sw_html = render_swagger_ui(title="<b>Title</b>", spec_url=evil_url)
    sc_html = render_scalar_ui(title="<b>Title</b>", spec_url=evil_url)
    assert "<script>alert(1)</script>" not in sw_html
    assert "<script>alert(1)</script>" not in sc_html
    assert "<b>Title</b>" not in sw_html
    assert "<b>Title</b>" not in sc_html

    # Independent disable flags
    only_scalar = Options(openapi=OpenAPIConfig(title="Scalar Only", swagger_path=None))
    async with TestClient(only_scalar) as client:
        (await client.get("/openapi.json")).assert_ok()
        (await client.get("/docs")).assert_not_found()
        (await client.get("/scalar")).assert_ok()

    only_swagger = Options(openapi=OpenAPIConfig(title="Swagger Only", scalar_path=None))
    async with TestClient(only_swagger) as client:
        (await client.get("/openapi.json")).assert_ok()
        (await client.get("/docs")).assert_ok()
        (await client.get("/scalar")).assert_not_found()


async def test_openapi_export_cli_command(tmp_path) -> None:  # type: ignore[no-untyped-def]
    def _api(router: Router) -> None:
        router.get("/ping", _ok).openapi(summary="Health ping")

    app = App(
        Options(
            routes=Routes(api=_api),
            openapi=OpenAPIConfig(title="CLI App", version="1.2.3"),
        )
    )
    try:
        buf = io.StringIO()
        con = RichConsole(file=buf, force_terminal=False, no_color=True, width=120)
        runner = Console(app=app, console=con)

        # Stdout export with title/version overrides
        code = await runner.arun(
            ["openapi:export", "--title=Overridden API", "--version=9.9.9"],
            enter_app=False,
        )
        assert code == 0
        parsed = json.loads(buf.getvalue())
        assert parsed["openapi"] == "3.1.0"
        assert parsed["info"]["title"] == "Overridden API"
        assert parsed["info"]["version"] == "9.9.9"
        assert "/api/ping" in parsed["paths"]

        # File export via -o
        out_file = tmp_path / "specs" / "openapi.json"
        buf.truncate(0)
        buf.seek(0)
        code_file = await runner.arun(["openapi:export", "-o", str(out_file)], enter_app=False)
        assert code_file == 0
        assert out_file.is_file()
        file_spec = json.loads(out_file.read_text(encoding="utf-8"))
        assert file_spec["info"]["title"] == "CLI App"
        assert file_spec["info"]["version"] == "1.2.3"
        assert "/api/ping" in file_spec["paths"]
    finally:
        await app.close()


async def test_multi_app_openapi_isolation() -> None:
    def _routes_a(router: Router) -> None:
        router.get("/alpha", _ok).openapi(summary="Alpha endpoint")

    def _routes_b(router: Router) -> None:
        router.get("/beta", _ok).openapi(summary="Beta endpoint")

    app_a = App(
        Options(
            routes=Routes(api=_routes_a),
            openapi=OpenAPIConfig(title="App Alpha", version="1.0.0"),
        )
    )
    app_b = App(
        Options(
            routes=Routes(api=_routes_b),
            openapi=OpenAPIConfig(title="App Beta", version="2.0.0"),
        )
    )
    try:
        spec_a = generate_openapi(app_a)
        spec_b = generate_openapi(app_b)

        assert spec_a["info"]["title"] == "App Alpha"
        assert spec_b["info"]["title"] == "App Beta"
        assert "/api/alpha" in spec_a["paths"]
        assert "/api/beta" not in spec_a["paths"]
        assert "/api/beta" in spec_b["paths"]
        assert "/api/alpha" not in spec_b["paths"]
    finally:
        await app_a.close()
        await app_b.close()


async def test_vendor_asset_route_excluded_from_openapi(tmp_path: Any) -> None:
    from karu import Registrar

    assets_dir = tmp_path / "vendor_demo"
    assets_dir.mkdir()
    (assets_dir / "widget.js").write_text("console.log('hi');\n", encoding="utf-8")

    class _DemoAssetsPackage:
        def register(self, r: Registrar) -> None:
            r.vendor_assets("demo", assets_dir)

    def _api(router: Router) -> None:
        router.get("/ping", _ok).openapi(summary="Ping")

    app = App(
        Options(
            packages=(_DemoAssetsPackage(),),
            routes=Routes(api=_api),
            openapi=OpenAPIConfig(title="Demo App", version="1.0.0"),
        )
    )
    async with TestClient(app) as client:
        spec_resp = await client.get("/openapi.json")
        assert spec_resp.status_code == 200
        paths = spec_resp.json()["paths"]
        assert "/api/ping" in paths
        assert not any(p.startswith("/vendor/") for p in paths)

        asset_resp = await client.get("/vendor/demo/widget.js")
        assert asset_resp.status_code == 200
        assert "console.log('hi');" in asset_resp.text


async def test_openapi_servers_defaults_to_app_url() -> None:
    from karu.config import read_testing_env

    def _api(router: Router) -> None:
        router.get("/ping", _ok).name("api.ping")

    env = read_testing_env({"APP_URL": "https://api.example.com/"})
    app = App(
        Options(
            env=env,
            routes=Routes(api=_api),
            openapi=OpenAPIConfig(title="Demo API", version="1.0.0"),
        )
    )
    async with TestClient(app) as client:
        spec = (await client.get("/openapi.json")).assert_ok().json()
        assert spec["servers"] == [{"url": "https://api.example.com"}]

    from dataclasses import replace

    def _clear_url(cfg: Any, _env: Any) -> Any:
        return replace(cfg, app=replace(cfg.app, url=" / "))

    empty_app = App(
        Options(
            env=read_testing_env(),
            configure=_clear_url,
            routes=Routes(api=_api),
            openapi=OpenAPIConfig(title="Demo API", version="1.0.0"),
        )
    )
    async with TestClient(empty_app) as client:
        spec = (await client.get("/openapi.json")).assert_ok().json()
        assert "servers" not in spec
