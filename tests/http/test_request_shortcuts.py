"""What the kernel and the router prepare once must give the same answers as doing it anew."""

from __future__ import annotations

from typing import Any

import pytest

from karu._internal.hostpattern import is_valid_host
from karu.middleware import MiddlewareStacks, middleware_func
from karu.routing import Router
from karu.routing.matcher import compile_router
from karu.web import Request, Response, text
from karu.web.kernel import Kernel


async def _handler(request: Request) -> Response:
    return text("handler")


def _tag(name: str) -> Any:
    async def _mw(request: Request, next: Any) -> Response:
        resp = await next(request)
        return resp.with_header("X-Tag", f"{name},{resp.headers.get('x-tag', '')}")

    return middleware_func(_mw)


@pytest.mark.parametrize("method", ["GET", "HEAD", "POST", "PUT", "OPTIONS", "DELETE", "WEBSOCKET"])
def test_a_path_without_parameters_finds_the_same_route_as_a_search(method: str) -> None:
    router = Router()
    router.get("/", _handler)
    router.get("/posts/{page?}", _handler).name("posts")
    router.post("/posts", _handler).name("posts.store")
    router.get("/posts/new", _handler).where("page", r"\d+")
    router.get("/{section}/{item}", _handler)
    router.put("/posts/new", _handler)
    router.get("/files/{path:path}", _handler)
    router.websocket("/posts/new", _handler)
    router.delete("/files", _handler)
    compiled = compile_router(router.routes)
    paths = ("/", "/posts", "/posts/", "/posts/new", "/posts/2", "/files", "/files/a/b", "/no")
    found = {path: compiled.match(method, path) for path in paths}

    assert compiled._static
    compiled._static = {}
    assert found == {path: compiled.match(method, path) for path in paths}


def test_a_domain_route_wins_over_one_for_every_host() -> None:
    router = Router()
    router.get("/home", _handler).name("any")
    router.get("/home", _handler).name("admin").domain("admin.app.test")
    compiled = compile_router(router.routes)

    admin, other = (compiled.match("GET", "/home", h).route for h in ("admin.app.test", "app.test"))
    assert admin is not None and admin.name == "admin"
    assert other is not None and other.name == "any"


async def test_a_change_to_a_stack_reaches_routes_that_were_already_used() -> None:
    router = Router(stack="api")
    router.get("/x", _handler)
    stacks = MiddlewareStacks()
    stacks.api.append(_tag("first"))
    kernel = Kernel(None, compile_router(router.routes), stacks)
    scope = {"type": "http", "method": "GET", "path": "/x", "headers": [(b"host", b"app.test")]}

    async def tags() -> bytes:
        sent: list[dict[str, Any]] = []

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        await kernel(dict(scope), receive, send)
        return dict(sent[0]["headers"])[b"x-tag"]

    assert await tags() == await tags() == b"first,"
    stacks.api.append(_tag("second"))
    assert await tags() == b"first,second,"


@pytest.mark.parametrize(
    ("host", "valid"),
    [
        ("app.test", True),
        ("my_app-1.test:8000", True),
        ("[::1]:80", True),
        ("app.test\n", False),
        ("äpp.test", False),
        ("a b", False),
        ("user@app.test", False),
        ("app.test:x", False),
        (":80", False),
    ],
)
def test_valid_hosts(host: str, valid: bool) -> None:
    assert is_valid_host(host) is valid


@pytest.mark.parametrize("method", ["WEBSOCKET", "websocket", "WEBSOCKET "])
async def test_an_http_request_cannot_reach_a_websocket_handler(method: str) -> None:
    ran: list[object] = []

    async def chat(socket: Any) -> None:
        ran.append(socket)

    router = Router()
    router.websocket("/chat", chat)
    router.websocket("/rooms/{room}", chat)
    kernel = Kernel(None, compile_router(router.routes), MiddlewareStacks())
    for path in ("/chat", "/rooms/1"):
        sent: list[dict[str, Any]] = []

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, Any], sent: list[dict[str, Any]] = sent) -> None:
            sent.append(message)

        await kernel({"type": "http", "method": method, "path": path, "headers": []}, receive, send)
        assert sent[0]["status"] == 404
    assert ran == []
