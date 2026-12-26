"""Direct unit tests for ConflictTrie, MatchTrie, and CompiledRouter trie parity."""

from __future__ import annotations

import pytest

from karu.routing import Router, compile_router, validate_routes
from karu.routing._trie import ConflictTrie, MatchTrie
from karu.web import Request, Response


async def _handler(request: Request) -> Response:
    del request
    return Response(body=b"ok")


def test_conflict_trie_and_validate_routes_preserve_error_order() -> None:
    router = Router()
    router.get("/items/{a}", _handler).name("first")
    router.get("/items/{b}", _handler).name("second")
    router.get("/files/{p:path}", _handler).name("wild1")
    router.get("/files/{q:path}", _handler).name("wild2")
    router.get("/opt/{x?}", _handler).name("opt1")
    router.get("/opt/{y}", _handler).name("opt2")
    # Distinct domains must not conflict
    router.domain("a.example.test").get("/shared/{id}", _handler).name("dom_a")
    router.domain("b.example.test").get("/shared/{id}", _handler).name("dom_b")
    # Non-overlapping regex constraints must not conflict
    router.get("/typed/{val}", _handler).where("val", r"\d+").name("typed_int")
    router.get("/typed/special", _handler).name("typed_static")

    _, errors = validate_routes(router.routes, health_path=None)
    messages = [str(err) for err in errors]
    assert len(messages) == 3
    assert "'/items/{a}'" in messages[0] and "'/items/{b}'" in messages[0]
    assert "'/files/{p:path}'" in messages[1] and "'/files/{q:path}'" in messages[1]
    assert "'/opt/{x?}'" in messages[2] and "'/opt/{y}'" in messages[2]


def test_conflict_trie_ignores_mismatched_length_and_wildcard_vs_non_wildcard() -> None:
    router = Router()
    router.get("/a/{id}", _handler)
    router.get("/a/{id}/details", _handler)
    router.get("/a/{rest:path}", _handler)
    compiled, errors = validate_routes(router.routes, health_path=None)
    assert errors == []

    trie = ConflictTrie()
    for idx, route in enumerate(compiled):
        assert trie.candidates(route.domain, route.variants) == set()
        trie.insert(route.domain, route.variants, idx)


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE", "OPTIONS", "WEBSOCKET"])
def test_match_trie_handles_root_optional_wildcard_domain_and_methods(method: str) -> None:
    router = Router()
    router.get("/", _handler).name("root")
    router.get("/users/me", _handler).name("users.me")
    router.get("/users/{id:int}", _handler).name("users.show")
    router.post("/users/{id:int}", _handler).name("users.update")
    router.get("/docs/{section?}/{page?}", _handler).name("docs")
    router.get("/files/{path:path}", _handler).name("files")
    router.websocket("/ws/{room}", _handler).name("ws.room")
    router.domain("api.example.test").get("/users/{id}", _handler).name("api.user")
    router.domain("*.example.test").get("/users/{id}", _handler).name("tenant.user")

    compiled = compile_router(router.routes, health_path=None)
    # Force trie path even for static routes
    compiled._static = {}

    cases = [
        ("/", ""),
        ("/users/me", ""),
        ("/users/42", ""),
        ("/users/abc", ""),
        ("/docs", ""),
        ("/docs/guide", ""),
        ("/docs/guide/intro", ""),
        ("/files", ""),
        ("/files/a/b/c.txt", ""),
        ("/ws/lobby", ""),
        ("/users/42", "api.example.test"),
        ("/users/42", "acme.example.test"),
        ("/missing/path", ""),
    ]

    for path, host in cases:
        result = compiled.match(method, path, host=host)
        if path == "/" and method == "GET":
            assert result.kind == "match" and result.route is not None
            assert result.route.name == "root"
        elif path == "/users/42" and host == "api.example.test" and method == "GET":
            assert result.kind == "match" and result.route is not None
            assert result.route.name == "api.user"
        elif path == "/users/42" and host == "acme.example.test" and method == "GET":
            assert result.kind == "match" and result.route is not None
            assert result.route.name == "tenant.user"
        elif path == "/users/me" and method == "GET":
            assert result.kind == "match" and result.route is not None
            assert result.route.name == "users.me"
        elif path == "/users/42" and host == "" and method == "GET":
            assert result.kind == "match" and result.route is not None
            assert result.route.name == "users.show" and result.params == {"id": "42"}
        elif path == "/users/42" and host == "" and method == "POST":
            assert result.kind == "match" and result.route is not None
            assert result.route.name == "users.update" and result.params == {"id": "42"}
        elif path == "/users/abc":
            assert result.kind == "not_found"
        elif path == "/docs" and method == "GET":
            assert result.kind == "match" and result.route is not None
            assert result.route.name == "docs" and result.params == {}
        elif path == "/docs/guide" and method == "GET":
            assert result.kind == "match" and result.route is not None
            assert result.route.name == "docs" and result.params == {"section": "guide"}
        elif path == "/docs/guide/intro" and method == "GET":
            assert result.kind == "match" and result.route is not None
            assert result.route.name == "docs"
            assert result.params == {"section": "guide", "page": "intro"}
        elif path == "/users/42" and method == "DELETE":
            assert result.kind == "method_not_allowed"
            assert set(result.allow) >= {"GET", "HEAD", "POST"}
        elif path == "/users/42" and method == "OPTIONS":
            assert result.kind == "options"
            assert "OPTIONS" in result.allow and "POST" in result.allow
        elif path == "/files" and method == "GET":
            assert result.kind == "match" and result.route is not None
            assert result.route.name == "files"
            assert result.params == {"path": ""}
        elif path == "/files/a/b/c.txt" and method == "GET":
            assert result.kind == "match" and result.route is not None
            assert result.params == {"path": "a/b/c.txt"}
        elif path == "/ws/lobby" and method == "WEBSOCKET":
            assert result.kind == "match" and result.route is not None
            assert result.route.name == "ws.room"
            assert result.params == {"room": "lobby"}
        elif path == "/missing/path":
            assert result.kind == "not_found"


def test_match_trie_empty_returns_no_candidates() -> None:
    trie = MatchTrie([])
    assert trie.candidates(()) == []
    assert trie.candidates(("a", "b")) == []
