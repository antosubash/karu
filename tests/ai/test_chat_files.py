"""``ai.chat()``: which files a visitor's message may hold."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic_ai import Agent, DeferredToolRequests, ExternalToolset
from pydantic_ai.messages import BinaryContent, FileUrl, ModelMessage, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.tools import ToolDefinition

from karu import App, Options, Routes, ai, web
from karu.ai import streaming
from karu.config.env import read_testing_env
from karu.testing import TestClient

agent = Agent(
    capabilities=[ai.Karu()],
    toolsets=[ExternalToolset([ToolDefinition(name="pick")])],
    output_type=[str, DeferredToolRequests],
)
LINK = "https://files.example.com/a"
INLINE = "data:text/plain;base64,aGk="


def _client(**options: Any) -> TestClient:
    async def chat(request: web.Request) -> web.Response:
        return await ai.chat(request, agent, scope="ada", **options)

    def routes(router: Any) -> None:
        router.post("/chat", chat)

    return TestClient(App(Options(env=read_testing_env(), routes=Routes(bare=routes))))


def _user(*parts: dict[str, Any], message: str = "m1") -> dict[str, Any]:
    return {"id": message, "role": "user", "parts": [{"type": "text", "text": "hi"}, *parts]}


def _file(media_type: str, url: str = LINK, **extra: Any) -> dict[str, Any]:
    return {"type": "file", "mediaType": media_type, "url": url, **extra}


def _body(*messages: dict[str, Any]) -> dict[str, Any]:
    return {"id": "c1", "trigger": "submit-message", "messages": list(messages)}


def _picked(output: Any) -> dict[str, Any]:
    part = {"type": "tool-pick", "toolCallId": "p", "state": "output-available", "input": {}}
    return {"id": "a1", "role": "assistant", "parts": [{**part, "output": output}]}


def _files(messages: tuple[ModelMessage, ...]) -> list[Any]:
    return [
        item
        for message in messages
        for part in message.parts
        if isinstance(part, UserPromptPart) and not isinstance(part.content, str)
        for item in part.content
        if isinstance(item, FileUrl | BinaryContent)
    ]


async def _asks_the_browser(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
    if len(messages) == 1:
        yield {0: DeltaToolCall("pick", "{}", tool_call_id="p")}
    else:
        yield "done"


_QUEUED = {"type": "data-enqueued-messages", "data": {"messages": [_user(_file("image/png"))]}}


@pytest.mark.parametrize(
    "messages",
    [
        pytest.param([_user(_file("image/png"))], id="image"),
        pytest.param([_user(_file("video/mp4"))], id="video"),
        pytest.param([_user(_file("audio/mpeg"))], id="audio"),
        pytest.param([_user(_file("application/pdf"))], id="document"),
        pytest.param([_user(_file("text/plain"))], id="text"),
        pytest.param([_user(_file("text/plain", LINK.upper()))], id="capitals"),
        pytest.param([_user(_file("text/plain", "//files.example.com/a"))], id="no-scheme"),
        pytest.param([_user(_file("text/plain", "s3://bucket/a"))], id="other-scheme"),
        pytest.param([_user(_file("text/plain", "http://[a"))], id="malformed"),
        pytest.param(
            [_user(_file("", providerMetadata={"pydantic_ai": {"kind": "image-url"}}))],
            id="kind-in-metadata",
        ),
        pytest.param([_user(_file("image/png")), _user(message="m2")], id="earlier-message"),
        pytest.param([{**_user(_QUEUED), "role": "assistant"}], id="queued-message"),
        pytest.param(
            [_user(), {"id": "a", "role": "assistant", "parts": [_file("image/png")]}],
            id="file-in-an-answer",
        ),
    ],
)
@pytest.mark.parametrize("length", [None, 100])
async def test_a_file_given_by_its_address_is_refused(
    messages: list[dict[str, Any]], length: int | None
) -> None:
    async with _client(max_message_length=length) as client:
        with client.fake_ai() as fake:
            await client.post("/chat", json=_body(_user(message="m0")))
            refused = await client.post("/chat", json=_body(*messages))
            assert refused.status_code == 422, refused.text
            assert refused.json()["errors"]["messages"]
            fake.assert_prompted(times=1)
        async with client.scope():
            assert len(await ai.messages("c1", scope="ada")) == 2


@pytest.mark.parametrize(
    "output",
    [
        {"kind": "image-url", "url": LINK, "media_type": "image/png"},
        {"photos": [{"kind": "document-url", "url": LINK, "media_type": "text/plain"}]},
    ],
)
async def test_a_tool_result_with_the_address_of_a_file_is_refused(output: Any) -> None:
    async with _client() as client:
        with client.fake_ai(FunctionModel(stream_function=_asks_the_browser)):
            await client.post("/chat", json=_body(_user()))
            refused = await client.post("/chat", json=_body(_picked(output)))
            assert refused.status_code == 422, refused.text
            answered = await client.post("/chat", json=_body(_picked({"color": "red"})))
            assert "done" in answered.text


async def test_a_file_that_gets_past_the_check_never_reaches_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(streaming, "_has_remote_file", lambda content: False)
    async with _client() as client:
        with client.fake_ai() as fake, pytest.warns(UserWarning, match="allowed_file_url_schemes"):
            await client.post("/chat", json=_body(_user(_file("image/png"))))
        assert _files(fake.prompts[0].messages) == []


async def test_inline_files_and_addresses_in_text_are_accepted() -> None:
    async with _client() as client:
        with client.fake_ai() as fake:
            link = {"type": "text", "text": f"See {LINK}"}
            sent = await client.post("/chat", json=_body(_user(_file("text/plain", INLINE), link)))
            assert sent.status_code == 200, sent.text
        [file] = _files(fake.prompts[0].messages)
        assert file.data == b"hi"


async def test_an_app_can_accept_files_by_their_address() -> None:
    async with _client(allow_remote_files=True) as client:
        with client.fake_ai() as fake:
            sent = await client.post("/chat", json=_body(_user(_file("image/png"))))
            assert sent.status_code == 200, sent.text
        [file] = _files(fake.prompts[0].messages)
        assert file.url == LINK


async def test_a_file_in_history_the_client_repeats_is_no_reason_to_refuse() -> None:
    async with _client() as client:
        with client.fake_ai("ok") as fake:
            answer = {"id": "a", "role": "assistant", "parts": [{"type": "text", "text": "ok"}]}
            body = _body(_user(_file("image/png")), answer, _user(message="m2"))
            sent = await client.post("/chat", json=body)
            assert sent.status_code == 200, sent.text
        assert _files(fake.prompts[0].messages) == []
