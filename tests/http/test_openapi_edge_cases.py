"""Edge-case and regression tests for OpenAPI 3.1 schema hoisting, routing, and CLI export."""

from __future__ import annotations

import io
import json
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

import pytest
from pydantic import BaseModel, Field
from rich.console import Console as RichConsole

from karu import App, OpenAPIConfig, Options, Routes, SecretStr
from karu._internal.routepattern import parse_pattern
from karu.console import Console
from karu.openapi import generate_openapi
from karu.openapi.schema import SchemaRegistry
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, Response, text


async def _ok(_r: Request) -> Response:
    return text("ok")


class RecursiveNode(BaseModel):
    label: str
    next: RecursiveNode | None = None


async def test_hoist_defs_nested_collision_does_not_mutate_prior_schemas() -> None:
    def _make_group_a() -> type[BaseModel]:
        class Item(BaseModel):
            a: str

        class Container(BaseModel):
            item: Item

        class BoxA(BaseModel):
            container: Container

        return BoxA

    def _make_group_b() -> type[BaseModel]:
        class Item(BaseModel):
            b: int

        class Container(BaseModel):
            item: Item

        class BoxB(BaseModel):
            container: Container

        return BoxB

    box_a_cls = _make_group_a()
    box_b_cls = _make_group_b()

    def _api(router: Router) -> None:
        router.get("/box-a", _ok).openapi(response=box_a_cls)
        router.get("/box-b", _ok).openapi(response=box_b_cls)

    app = App(Options(routes=Routes(api=_api), openapi=OpenAPIConfig()))
    try:
        spec = generate_openapi(app)
        schemas = spec["components"]["schemas"]

        box_a_container_ref = schemas["BoxA"]["properties"]["container"]["$ref"]
        box_b_container_ref = schemas["BoxB"]["properties"]["container"]["$ref"]
        assert box_a_container_ref != box_b_container_ref

        container_a_name = box_a_container_ref.removeprefix("#/components/schemas/")
        container_b_name = box_b_container_ref.removeprefix("#/components/schemas/")

        item_a_ref = schemas[container_a_name]["properties"]["item"]["$ref"]
        item_b_ref = schemas[container_b_name]["properties"]["item"]["$ref"]
        assert item_a_ref != item_b_ref

        item_a_name = item_a_ref.removeprefix("#/components/schemas/")
        item_b_name = item_b_ref.removeprefix("#/components/schemas/")
        assert "a" in schemas[item_a_name]["properties"]
        assert "b" not in schemas[item_a_name]["properties"]
        assert "b" in schemas[item_b_name]["properties"]
        assert "a" not in schemas[item_b_name]["properties"]
    finally:
        await app.close()


async def test_recursive_model_does_not_create_alias_wrapper() -> None:
    def _api(router: Router) -> None:
        router.get("/node", _ok).openapi(response=RecursiveNode)

    app = App(Options(routes=Routes(api=_api), openapi=OpenAPIConfig()))
    try:
        spec = generate_openapi(app)
        schemas = spec["components"]["schemas"]
        assert "RecursiveNode" in schemas
        assert "RecursiveNode_2" not in schemas
        op_schema = spec["paths"]["/api/node"]["get"]["responses"]["200"]["content"][
            "application/json"
        ]["schema"]
        assert op_schema == {"$ref": "#/components/schemas/RecursiveNode"}
    finally:
        await app.close()


async def test_response_status_without_body_and_raw_response_and_multi_method() -> None:
    def _api(router: Router) -> None:
        router.delete("/items/{id:int}", _ok).openapi(response_status=204)
        router.get("/raw", _ok).openapi(
            responses={
                200: {
                    "content": {
                        "text/plain": {"schema": {"type": "string"}},
                    }
                }
            }
        )
        router.match(["PUT", "PATCH"], "/items/{id:int}", _ok).openapi(response_status=202)
        router.get("/files/{path:path}", _ok).openapi(summary="Download file")

    app = App(Options(routes=Routes(api=_api), openapi=OpenAPIConfig()))
    try:
        spec = generate_openapi(app)

        delete_responses = spec["paths"]["/api/items/{id}"]["delete"]["responses"]
        assert list(delete_responses) == ["204", "404"]  # the path has a parameter
        assert delete_responses["204"]["description"] == "No Content"

        raw_200 = spec["paths"]["/api/raw"]["get"]["responses"]["200"]
        assert raw_200["description"] == "OK"
        assert "text/plain" in raw_200["content"]

        put_op = spec["paths"]["/api/items/{id}"]["put"]
        patch_op = spec["paths"]["/api/items/{id}"]["patch"]
        assert put_op["operationId"] != patch_op["operationId"]
        assert list(put_op["responses"]) == ["202", "404"]
        assert put_op["responses"] is not patch_op["responses"]

        assert "/api/files/{path}" in spec["paths"]
        assert spec["paths"]["/api/files/{path}"]["get"]["parameters"][0]["name"] == "path"
    finally:
        await app.close()


async def test_annotated_field_constraints_preserved_in_query_and_payloads() -> None:
    limit_type = Annotated[int, Field(ge=1, le=100, description="Max items")]
    code_type = Annotated[str, Field(min_length=3)]

    def _api(router: Router) -> None:
        router.post("/search", _ok).openapi(
            query={"limit": limit_type, "code": code_type},
            request_body=code_type,
            response=limit_type,
        )

    app = App(Options(routes=Routes(api=_api), openapi=OpenAPIConfig()))
    try:
        spec = generate_openapi(app)
        op = spec["paths"]["/api/search"]["post"]
        params = {p["name"]: p["schema"] for p in op["parameters"]}
        assert params["limit"]["minimum"] == 1
        assert params["limit"]["maximum"] == 100
        assert params["limit"]["description"] == "Max items"
        assert params["code"]["minLength"] == 3

        req_schema = op["requestBody"]["content"]["application/json"]["schema"]
        assert req_schema["minLength"] == 3

        res_schema = op["responses"]["200"]["content"]["application/json"]["schema"]
        assert res_schema["minimum"] == 1
        assert res_schema["maximum"] == 100
    finally:
        await app.close()


async def test_optional_segments_and_param_type_precedence_and_custom_config() -> None:
    def _api(router: Router) -> None:
        router.get("/posts/{page:int?}", _ok).name("posts.index")
        router.get("/override/{id:str}", _ok).where_number("id")
        router.get("/custom-user-route", _ok)

    app = App(Options(routes=Routes(api=_api), openapi=OpenAPIConfig()))
    try:
        spec = generate_openapi(app)
        assert "/api/posts" in spec["paths"]
        assert "/api/posts/{page}" in spec["paths"]

        no_param_op = spec["paths"]["/api/posts"]["get"]
        with_param_op = spec["paths"]["/api/posts/{page}"]["get"]
        assert no_param_op["operationId"] != with_param_op["operationId"]
        assert "parameters" not in no_param_op
        assert with_param_op["parameters"][0]["schema"] == {"type": "integer"}

        override_param = spec["paths"]["/api/override/{id}"]["get"]["parameters"][0]
        assert override_param["schema"] == {"type": "integer"}

        # Passing a custom config with spec_path matching a user route must not hide it
        custom_spec = generate_openapi(
            app,
            config=OpenAPIConfig(spec_path="/api/custom-user-route"),
        )
        assert "/api/custom-user-route" in custom_spec["paths"]
    finally:
        await app.close()


def test_openapi_config_rejects_empty_spec_path_when_enabled() -> None:
    with pytest.raises(ValueError, match="spec_path"):
        OpenAPIConfig(spec_path="")
    with pytest.raises(ValueError, match="spec_path"):
        OpenAPIConfig(spec_path="   ")
    # Allowed when disabled
    cfg = OpenAPIConfig(enabled=False, spec_path="")
    assert cfg.enabled is False


async def test_typed_path_param_constraints_and_validation() -> None:
    with pytest.raises(ValueError, match="Invalid parameter"):
        parse_pattern("/bad/{id:unknown}")
    with pytest.raises(ValueError, match="Invalid parameter"):
        parse_pattern("/bad/{id:}")
    with pytest.raises(ValueError, match="Invalid optional parameter"):
        parse_pattern("/bad/{id:unknown?}")

    def _api(router: Router) -> None:
        router.get("/price/{amount:float}", _ok)
        router.get("/flag/{active:bool}", _ok)
        router.get("/slug/{slug:slug}", _ok)
        router.get("/text/{val:str}", _ok)
        router.get("/entity/{entity_id}", _ok).where_uuid("entity_id")

    async with TestClient(Options(routes=Routes(api=_api))) as client:
        assert (await client.get("/api/price/12.50")).status_code == 200
        assert (await client.get("/api/price/nope")).status_code == 404

        assert (await client.get("/api/flag/true")).status_code == 200
        assert (await client.get("/api/flag/maybe")).status_code == 404

        assert (await client.get("/api/slug/my-post_1")).status_code == 200
        assert (await client.get("/api/slug/bad!slug")).status_code == 404

        assert (await client.get("/api/text/anything-123")).status_code == 200

        valid_uuid = str(UUID(int=42))
        assert (await client.get(f"/api/entity/{valid_uuid}")).status_code == 200
        assert (await client.get("/api/entity/not-a-uuid")).status_code == 404


async def test_openapi_export_uses_karu_json_encoder() -> None:
    def _api(router: Router) -> None:
        router.get("/ping", _ok)

    # Decimal / UUID in servers/tags metadata serialize via Karu's encoder
    app = App(
        Options(
            routes=Routes(api=_api),
            openapi=OpenAPIConfig(
                title="Encoder Test",
                tags=[{"name": "billing", "x-rate": Decimal("1.50"), "x-id": UUID(int=1)}],
            ),
        )
    )
    try:
        buf = io.StringIO()
        con = RichConsole(file=buf, force_terminal=False, no_color=True, width=120)
        runner = Console(app=app, console=con)
        code = await runner.arun(["openapi:export"], enter_app=False)
        assert code == 0
        parsed = json.loads(buf.getvalue())
        assert parsed["tags"][0]["x-rate"] == "1.50"
        assert parsed["tags"][0]["x-id"] == str(UUID(int=1))
    finally:
        await app.close()

    # SecretStr in metadata fails closed instead of leaking
    secret_app = App(
        Options(
            routes=Routes(api=_api),
            openapi=OpenAPIConfig(
                title="Secret Test",
                tags=[{"name": "secret", "x-token": SecretStr("top-secret")}],
            ),
        )
    )
    try:
        buf = io.StringIO()
        con = RichConsole(file=buf, force_terminal=False, no_color=True, width=120)
        runner = Console(app=secret_app, console=con)
        with pytest.raises(TypeError, match="Refusing to serialize secret"):
            await runner.arun(["openapi:export"], enter_app=False)
    finally:
        await secret_app.close()


async def test_response_status_with_error_responses_and_basemodel_query_constraints() -> None:
    class SearchQuery(BaseModel):
        limit: int = Field(default=20, ge=1, le=100, description="Page size")
        code: Annotated[str, Field(min_length=3)]

    def _api(router: Router) -> None:
        router.delete("/records/{id:int}", _ok).openapi(
            response_status=204,
            responses={404: {"description": "Record not found"}},
        )
        router.get("/records", _ok).openapi(query=SearchQuery)
        router.get("/posts/{page?}", _ok).openapi(operation_id="list_posts")

    app = App(Options(routes=Routes(api=_api), openapi=OpenAPIConfig()))
    try:
        spec = generate_openapi(app)

        del_res = spec["paths"]["/api/records/{id}"]["delete"]["responses"]
        assert "204" in del_res
        assert del_res["204"]["description"] == "No Content"
        assert del_res["404"]["description"] == "Record not found"

        q_params = {
            p["name"]: p["schema"] for p in spec["paths"]["/api/records"]["get"]["parameters"]
        }
        assert q_params["limit"]["minimum"] == 1
        assert q_params["limit"]["maximum"] == 100
        assert q_params["code"]["minLength"] == 3

        assert spec["paths"]["/api/posts"]["get"]["operationId"] == "list_posts"
        assert spec["paths"]["/api/posts/{page}"]["get"]["operationId"] == "list_posts_2"
    finally:
        await app.close()


async def test_whitespace_ui_paths_are_not_mounted_at_root() -> None:
    def _web(router: Router) -> None:
        router.get("/", _ok)

    async with TestClient(
        Options(
            routes=Routes(web=_web),
            openapi=OpenAPIConfig(swagger_path="   ", scalar_path="  \t "),
        )
    ) as client:
        res = await client.get("/")
        assert res.status_code == 200
        assert res.text == "ok"


async def test_colliding_recursive_models_do_not_duplicate_on_reuse() -> None:
    def _make_node_a() -> type[BaseModel]:
        class Node(BaseModel):
            a: str
            child: Node | None = None

        Node.model_rebuild(_types_namespace={"Node": Node})
        return Node

    def _make_node_b() -> type[BaseModel]:
        class Node(BaseModel):
            b: int
            child: Node | None = None

        Node.model_rebuild(_types_namespace={"Node": Node})
        return Node

    node_a: Any = _make_node_a()
    node_b: Any = _make_node_b()

    def _api(router: Router) -> None:
        router.get("/a", _ok).openapi(response=node_a)
        router.get("/b1", _ok).openapi(response=node_b)
        list_b = list[node_b]
        router.get("/b2", _ok).openapi(response=Annotated[list_b, Field(min_length=1)])

    app = App(Options(routes=Routes(api=_api), openapi=OpenAPIConfig()))
    try:
        spec = generate_openapi(app)
        schemas = spec["components"]["schemas"]
        # One component each, named after the module path because the class names collide.
        assert len(schemas) == 2
        assert all(name.endswith("___locals___Node") for name in schemas)
        assert {frozenset(s["properties"]) for s in schemas.values()} == {
            frozenset({"a", "child"}),
            frozenset({"b", "child"}),
        }
        for path, own in (("/api/a", "a"), ("/api/b1", "b")):
            content = spec["paths"][path]["get"]["responses"]["200"]["content"]
            ref = content["application/json"]["schema"]["$ref"].rpartition("/")[2]
            assert own in schemas[ref]["properties"]
    finally:
        await app.close()


async def test_optional_path_param_nullable_annotation_and_mutually_recursive_reuse() -> None:
    async def show_posts(request: Request, page: int | None = None) -> Response:
        del request, page
        return text("ok")

    def _make_pair_a() -> type[BaseModel]:
        class Node(BaseModel):
            a: str
            edge: Edge | None = None

        class Edge(BaseModel):
            weight: int
            target: Node | None = None

        ns = {"Node": Node, "Edge": Edge}
        Node.model_rebuild(_types_namespace=ns)
        Edge.model_rebuild(_types_namespace=ns)
        return Node

    def _make_pair_b() -> type[BaseModel]:
        class Node(BaseModel):
            b: float
            edge: Edge | None = None

        class Edge(BaseModel):
            label: str
            target: Node | None = None

        ns = {"Node": Node, "Edge": Edge}
        Node.model_rebuild(_types_namespace=ns)
        Edge.model_rebuild(_types_namespace=ns)
        return Node

    node_a: Any = _make_pair_a()
    node_b: Any = _make_pair_b()

    def _api(router: Router) -> None:
        router.get("/posts/{page?}", show_posts)
        router.get("/pair-a", _ok).openapi(response=node_a)
        router.get("/pair-b1", _ok).openapi(response=node_b)
        list_b = list[node_b]
        router.get("/pair-b2", _ok).openapi(response=Annotated[list_b, Field(min_length=1)])

    app = App(Options(routes=Routes(api=_api), openapi=OpenAPIConfig()))
    try:
        spec = generate_openapi(app)
        page_param = spec["paths"]["/api/posts/{page}"]["get"]["parameters"][0]
        assert page_param["schema"] == {"type": "integer"}

        schemas = spec["components"]["schemas"]
        names = (name.rpartition("___")[2] for name in schemas if name != "ErrorResponse")
        assert sorted(names) == [
            "Edge",
            "Edge",
            "Node",
            "Node",
        ]
    finally:
        await app.close()


async def test_a_type_pydantic_cannot_describe_leaves_the_rest_of_the_document() -> None:
    class Good(BaseModel):
        name: str

    class Broken(BaseModel):
        name: str

        @classmethod
        def __get_pydantic_json_schema__(cls, _schema: Any, _handler: Any) -> Any:
            raise ValueError("no schema")

    class Unresolved(BaseModel):
        other: "Missing"  # noqa: F821, UP037  # ty: ignore[unresolved-reference]

    registry = SchemaRegistry()
    broken, unresolved, good = (registry.schema_for(t) for t in (Broken, Unresolved, Good))
    components = registry.resolve()
    assert broken == {"title": "Broken", "type": "object"}
    assert unresolved == {"title": "Unresolved", "type": "object"}
    assert good == {"$ref": "#/components/schemas/Good"}
    assert list(components) == ["Good"]
