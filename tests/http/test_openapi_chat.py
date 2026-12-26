"""A route that answers with ``ai.chat()`` is documented without anything declared."""

from __future__ import annotations

from typing import Any, cast

import pytest

from karu import App, Options, Routes, ai
from karu.ai import chat
from karu.config import read_testing_env
from karu.openapi.generator import generate_openapi
from karu.web import Request, Response


class Lazy:
    def __getattr__(self, name: str) -> Any:
        raise RuntimeError("not ready")


llm = Lazy()


async def by_module(request: Request) -> Response:
    return await ai.chat(request, cast(Any, None))


async def by_name(request: Request) -> Response:
    return await chat(request, cast(Any, None))


async def another_chat(request: Request) -> Response:
    return await llm.chat("x")


@pytest.fixture(scope="module")
def document() -> dict[str, Any]:
    def routes(router: Any) -> None:
        router.post("/module", by_module)
        router.post("/name", by_name)
        router.post("/other", another_chat)

    app = App(Options(env=read_testing_env({}), routes=Routes(bare=routes)))
    return generate_openapi(app)


@pytest.mark.parametrize("path", ["/module", "/name"])
def test_a_chat_route_says_what_it_reads_and_answers(document: dict[str, Any], path: str) -> None:
    operation = document["paths"][path]["post"]

    body = operation["requestBody"]["content"]["application/json"]["schema"]
    assert body == {"$ref": "#/components/schemas/ChatRequest"}
    fields = document["components"]["schemas"]["ChatRequest"]["required"]
    assert set(fields) == {"trigger", "id", "messages"}
    assert "text/event-stream" in operation["responses"]["200"]["content"]
    assert {"401", "404", "415", "422"} <= set(operation["responses"])


def test_another_method_named_chat_is_left_alone(document: dict[str, Any]) -> None:
    assert "requestBody" not in document["paths"]["/other"]["post"]
