"""``ai.chat()``: streaming, ownership, saving on disconnect and safe errors."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic_ai import Agent, DeferredToolRequests, ModelRetry, UsageLimits
from pydantic_ai.conversation_store import ConversationConflict
from pydantic_ai.exceptions import ContentFilterError, ModelHTTPError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.test import TestModel

from karu import App, Options, Routes, ai, web
from karu.ai import streaming
from karu.auth import set_current_user
from karu.config.env import read_testing_env
from karu.i18n import set_locale
from karu.testing import TestClient

agent = Agent(name="support", capabilities=[ai.Karu()], instructions="Be kind.")


class _User:
    def __init__(self, user_id: str) -> None:
        self.id = user_id


async def _chat(request: web.Request) -> web.Response:
    if user_id := request.headers.get("x-user"):
        set_current_user(_User(user_id))
    return await ai.chat(request, agent)


async def _history(request: web.Request) -> web.Response:
    set_current_user(_User(request.headers["x-user"]))
    return web.json_response(await ai.messages(request.path_value("id")))


def _app(
    path: Path, env: dict[str, str] | None = None, *, handler: Any = _chat, **options: Any
) -> App:
    def routes(router: Any) -> None:
        router.post("/chat", handler)
        router.get("/chat/{id}", _history)

    db = {"DB_URL": f"sqlite+aiosqlite:///{path}", "AI_CONVERSATION_STORE": "database"}
    return App(
        Options(
            env=read_testing_env({**db, **(env or {})}),
            migrations=(ai.conversations_migration(),),
            routes=Routes(bare=routes),
            **options,
        )
    )


def _body(text: str, chat: str = "c1", message: str | None = None) -> dict[str, Any]:
    part = {"type": "text", "text": text}
    return {
        "id": chat,
        "trigger": "submit-message",
        "messages": [{"id": message or f"m-{text}", "role": "user", "parts": [part]}],
    }


def _events(text: str) -> list[dict[str, Any]]:
    lines = [line[6:] for line in text.splitlines() if line.startswith("data: ")]
    return [json.loads(line) for line in lines if line != "[DONE]"]


def _texts(messages: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [
        (m["role"], "".join(p.get("text", "") for p in m["parts"] if p["type"] == "text"))
        for m in messages
    ]


ADA = {"x-user": "ada"}


type ClientFactory = Callable[..., Awaitable[TestClient]]


@pytest.fixture
async def start(tmp_path: Path) -> AsyncGenerator[ClientFactory]:
    """Start a chat app with migrated tables: ``await start(env, handler=...)``."""
    async with AsyncExitStack() as stack:

        async def factory(env: dict[str, str] | None = None, **options: Any) -> TestClient:
            app = _app(tmp_path / "chat.db", env, **options)
            client = await stack.enter_async_context(TestClient(app))
            async with client.scope():
                await app.migrator().run()
            return client

        yield factory


@pytest.fixture
async def client(start: ClientFactory) -> TestClient:
    return await start()


def _record_reports(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> list[BaseException]:
    """The exceptions the app reports from now on."""
    reported: list[BaseException] = []

    async def report(exc: BaseException, **context: Any) -> None:
        reported.append(exc)

    monkeypatch.setattr(client.app, "error_reporter", SimpleNamespace(report=report))
    return reported


async def _saved(client: TestClient) -> list[tuple[str, str]]:
    return _texts((await client.get("/chat/c1", headers=ADA)).json())


async def test_chat_streams_and_remembers(client: TestClient) -> None:
    with client.fake_ai(["Hello Ada", "As I said, hello"]) as fake:
        first = await client.post("/chat", json=_body("hi"), headers=ADA)
        assert first.status_code == 200
        assert first.headers["content-type"].startswith("text/event-stream")
        assert first.headers["x-accel-buffering"] == "no"
        deltas = [e["delta"] for e in _events(first.text) if e["type"] == "text-delta"]
        assert "".join(deltas) == "Hello Ada"
        await client.post("/chat", json=_body("again"), headers=ADA)
        assert len(fake.prompts[1].messages) == 3
    saved = await client.get("/chat/c1", headers=ADA)
    assert _texts(saved.json()) == [
        ("user", "hi"),
        ("assistant", "Hello Ada"),
        ("user", "again"),
        ("assistant", "As I said, hello"),
    ]
    missing = await client.get("/chat/c1", headers={"x-user": "bob"})
    assert missing.json() == []


async def test_chat_rejects_what_it_should(client: TestClient) -> None:
    with client.fake_ai() as fake:
        await client.post("/chat", json=_body("hi"), headers=ADA)
        other = await client.post("/chat", json=_body("steal"), headers={"x-user": "bob"})
        assert other.status_code == 404
        guest = await client.post("/chat", json=_body("hi"))
        assert guest.status_code == 401
        for bad in (
            {"nope": 1},
            _body("x", chat=""),
            _body("x", chat="a" * 192),
            _body("x", chat="a\x00b"),
            _body("x", chat="new"),
            {**_body("x", chat="empty"), "messages": []},
        ):
            refused = await client.post("/chat", json=bad, headers=ADA)
            assert refused.status_code == 422
        form = await client.post(
            "/chat",
            content=json.dumps(_body("x")),
            headers={**ADA, "content-type": "text/plain"},
        )
        assert form.status_code == 415
        fake.assert_prompted(times=1)


async def _slow(messages: list[ModelMessage], info: Any) -> AsyncIterator[str]:
    for i in range(500):
        yield f"t{i} "
        await asyncio.sleep(0.01)


async def _leave_mid_answer(client: TestClient, body: dict[str, Any]) -> None:
    async with client.stream("POST", "/chat", json=body, headers=ADA) as response:
        seen = b""
        async for chunk in response.aiter_bytes():
            seen += chunk
            if b"t3 " in seen:
                break


async def test_leaving_saves_the_partial_answer(client: TestClient) -> None:
    with client.fake_ai(FunctionModel(stream_function=_slow)):
        await _leave_mid_answer(client, _body("long"))
    [question, answer] = await _saved(client)
    assert question == ("user", "long")
    assert answer[1].startswith("t0 t1 t2 t3")
    assert "t400" not in answer[1]
    with client.fake_ai("Sure."):
        more = await client.post("/chat", json=_body("go on"), headers=ADA)
        assert "Sure." in "".join(e.get("delta", "") for e in _events(more.text))
    assert len((await client.get("/chat/c1", headers=ADA)).json()) == 4


async def test_leaving_an_edited_message_replaces_its_turn(client: TestClient) -> None:
    with client.fake_ai(["one", "two"]):
        await client.post("/chat", json=_body("first", message="a"), headers=ADA)
        await client.post("/chat", json=_body("second", message="b"), headers=ADA)
    with client.fake_ai(FunctionModel(stream_function=_slow)):
        await _leave_mid_answer(client, _body("second, edited", message="b"))
    saved = await _saved(client)
    assert [text for _, text in saved[:3]] == ["first", "one", "second, edited"]
    assert saved[3][1].startswith("t0 ")
    assert len(saved) == 4
    async with client.scope():
        record = await client.app.ai.conversations.read_record("c1")
        assert record is not None
        assert len(record.branches) == 1


async def test_a_long_message_is_refused_and_not_saved(client: TestClient) -> None:
    with client.fake_ai() as fake:
        refused = await client.post("/chat", json=_body("x" * 32_001), headers=ADA)
        assert refused.status_code == 422
        assert "32000" in refused.json()["errors"]["messages"][0]
        fake.assert_nothing_prompted()
        accepted = await client.post("/chat", json=_body("x" * 32_000), headers=ADA)
        assert accepted.status_code == 200
    assert len(await _saved(client)) == 2


def _user(message: str, *texts: str) -> dict[str, Any]:
    return {"id": message, "role": "user", "parts": [{"type": "text", "text": t} for t in texts]}


def _text_file(media_type: str) -> list[dict[str, Any]]:
    url = f"data:{media_type};base64," + base64.b64encode(b"x" * 11).decode()
    part = {"type": "file", "mediaType": media_type, "url": url}
    return [{"id": "a", "role": "user", "parts": [part]}]


@pytest.mark.parametrize(
    "messages",
    [
        pytest.param([_user("a", "x" * 6, "x" * 5)], id="several-parts"),
        pytest.param([_user("a", "x" * 6), _user("b", "x" * 5)], id="several-messages"),
        pytest.param(
            [_user("a", "x" * 11), {"id": "b", "role": "assistant", "parts": []}],
            id="empty-answer-after",
        ),
        pytest.param(_text_file("text/plain"), id="text-file"),
        pytest.param(_text_file("Text/Plain"), id="text-file-in-capitals"),
        pytest.param(_text_file("application/json;charset=utf-8"), id="json-file-with-charset"),
        pytest.param(_text_file("application/yaml"), id="yaml-file"),
        pytest.param(_text_file("application/x+yaml"), id="yaml-suffix-file"),
        pytest.param(_text_file("application/toml"), id="toml-file"),
        pytest.param([{**_user("a", "x" * 11), "role": "system"}], id="system-role"),
    ],
)
async def test_the_limit_counts_everything_the_request_adds(
    start: ClientFactory, messages: list[dict[str, Any]]
) -> None:
    async def short(request: web.Request) -> web.Response:
        set_current_user(_User("ada"))
        return await ai.chat(request, agent, max_message_length=10)

    client = await start(handler=short)
    body = {"id": "c1", "trigger": "submit-message", "messages": messages}
    if messages[0]["role"] == "system":
        body["messages"] = [*messages, _user("z", "")]
    with client.fake_ai() as fake:
        refused = await client.post("/chat", json=body)
        assert refused.status_code == 422, refused.text
        fake.assert_nothing_prompted()


async def test_the_limit_counts_retry_feedback_a_client_made_up(start: ClientFactory) -> None:
    async def short(request: web.Request) -> web.Response:
        set_current_user(_User("ada"))
        return await ai.chat(request, agent, max_message_length=10)

    client = await start(handler=short)
    feedback = {
        "type": "text",
        "text": "x" * 11,
        "providerMetadata": {"pydantic_ai": {"retry_feedback": {"cause": "no_output"}}},
    }
    message = {**_user("a", "hi"), "parts": [*_user("a", "hi")["parts"], feedback]}
    body = {"id": "c1", "trigger": "submit-message", "messages": [message]}
    with client.fake_ai() as fake:
        refused = await client.post("/chat", json=body)
        assert refused.status_code == 422, refused.text
        fake.assert_nothing_prompted()


async def test_a_tool_approval_is_limited_by_its_reason_not_by_old_results(
    start: ClientFactory,
) -> None:
    reads = Agent(capabilities=[ai.Karu()], output_type=[str, DeferredToolRequests])

    @reads.tool_plain
    async def read_report() -> str:
        return "r" * 500

    @reads.tool_plain(requires_approval=True)
    async def delete_thing() -> str:
        return "deleted"

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if any(isinstance(m, ModelResponse) for m in messages):
            return ModelResponse(parts=[TextPart("done")])
        calls = [ToolCallPart("read_report", {}, "read"), ToolCallPart("delete_thing", {}, "del")]
        return ModelResponse(parts=calls)

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        for index, part in enumerate(model(messages, info).parts):
            if isinstance(part, TextPart):
                yield part.content
            else:
                assert isinstance(part, ToolCallPart)
                yield {index: DeltaToolCall(part.tool_name, "{}", tool_call_id=part.tool_call_id)}

    async def short(request: web.Request) -> web.Response:
        set_current_user(_User("ada"))
        return await ai.chat(request, reads, max_message_length=50)

    client = await start(handler=short)

    def answer(reason: str) -> dict[str, Any]:
        [question, asked] = saved
        for part in asked["parts"]:
            if part.get("toolCallId") == "del":
                part["state"] = "approval-responded"
                part["approval"] = {"id": "del", "approved": False, "reason": reason}
        return {"id": "c1", "trigger": "submit-message", "messages": [question, asked]}

    with client.fake_ai(FunctionModel(model, stream_function=stream)):
        first = await client.post("/chat", json=_body("go"))
        assert first.status_code == 200
        saved = (await client.get("/chat/c1", headers=ADA)).json()
        assert saved, first.text
        refused = await client.post("/chat", json=answer("n" * 51))
        assert refused.status_code == 422, refused.text
        denied = await client.post("/chat", json=answer("no"))
        assert denied.status_code == 200, denied.text
        assert "done" in "".join(e.get("delta", "") for e in _events(denied.text))


@pytest.mark.parametrize("call", ["read", "never-stored"])
async def test_the_limit_leaves_out_results_nothing_waits_for(
    start: ClientFactory, call: str
) -> None:
    """The browser keeps the tool result of a run that failed, which the server did not save."""

    async def short(request: web.Request) -> web.Response:
        set_current_user(_User("ada"))
        return await ai.chat(request, agent, max_message_length=10)

    client = await start(handler=short)
    part = {"type": "tool-read", "toolCallId": call, "state": "output-available"}
    history = [
        _user("a", "go"),
        {"id": "b", "role": "assistant", "parts": [{**part, "input": {}, "output": "r" * 50}]},
        _user("c", "retry"),
    ]
    body = {"id": "c1", "trigger": "submit-message", "messages": history}
    with client.fake_ai("ok"):
        response = await client.post("/chat", json=body)
    assert response.status_code == 200, response.text


async def test_conflicting_approvals_are_an_error_in_the_stream(client: TestClient) -> None:
    def part(approved: bool) -> dict[str, Any]:
        return {
            "type": "tool-drop",
            "toolCallId": "d",
            "state": "approval-responded",
            "input": {},
            "approval": {"id": "d", "approved": approved},
        }

    with client.fake_ai("ok"):
        first = await client.post("/chat", json=_body("go"), headers=ADA)
        assert first.status_code == 200
        answer = {"id": "b", "role": "assistant", "parts": [part(True), part(False)]}
        body = {**_body("x"), "messages": [answer]}
        response = await client.post("/chat", json=body, headers=ADA)
    assert response.status_code == 200, response.text
    assert [e for e in _events(response.text) if e["type"] == "error"]


async def test_the_limit_leaves_out_history_the_client_repeats(start: ClientFactory) -> None:
    async def short(request: web.Request) -> web.Response:
        set_current_user(_User("ada"))
        return await ai.chat(request, agent, max_message_length=10)

    client = await start(handler=short)
    history = [
        _user("a", "x" * 11),
        {"id": "b", "role": "assistant", "parts": [{"type": "text", "text": "y" * 11}]},
        _user("c", "hi"),
    ]
    body = {"id": "c1", "trigger": "submit-message", "messages": history}
    with client.fake_ai("ok"):
        assert (await client.post("/chat", json=body)).status_code == 200


@pytest.mark.parametrize("debug", [False, True])
async def test_the_providers_response_never_reaches_the_browser(
    start: ClientFactory, monkeypatch: pytest.MonkeyPatch, debug: bool
) -> None:
    async def refused(messages: list[ModelMessage], info: Any) -> AsyncIterator[str]:
        raise ModelHTTPError(401, "m", {"error": "key sk-123 of org acme refused"})
        yield

    client = await start({"APP_DEBUG": str(debug).lower()})
    reported = _record_reports(client, monkeypatch)
    with client.fake_ai(FunctionModel(stream_function=refused)):
        failed = await client.post("/chat", json=_body("hi"), headers=ADA)
    [error] = [e for e in _events(failed.text) if e["type"] == "error"]
    assert "acme" not in failed.text
    assert ("401" in error["errorText"]) is debug
    assert "acme" in str(reported[0])


async def test_debug_mode_says_why_a_request_got_no_response(start: ClientFactory) -> None:
    client = await start(
        {"APP_DEBUG": "true"},
        configure=lambda cfg, _: replace(cfg, ai=replace(cfg.ai, timeout=0.05)),
    )
    with client.fake_ai(FunctionModel(stream_function=_slow)):
        failed = await client.post("/chat", json=_body("hi"), headers=ADA)
    [error] = [e for e in _events(failed.text) if e["type"] == "error"]
    assert "timed out" in error["errorText"]


@pytest.mark.parametrize("debug", [False, True])
async def test_failure_is_reported_and_hidden_outside_debug(
    start: ClientFactory, monkeypatch: pytest.MonkeyPatch, debug: bool
) -> None:
    async def broken(messages: list[ModelMessage], info: Any) -> AsyncIterator[str]:
        yield "wait"
        raise RuntimeError("key sk-123 refused")

    client = await start({"APP_DEBUG": str(debug).lower()})
    reported = _record_reports(client, monkeypatch)

    with client.fake_ai(FunctionModel(stream_function=broken)):
        failed = await client.post("/chat", json=_body("hi"), headers=ADA)
    [error] = [e for e in _events(failed.text) if e["type"] == "error"]
    assert ("sk-123" in failed.text) is debug
    assert error["errorText"]
    assert [str(exc) for exc in reported] == ["key sk-123 refused"]
    assert (await client.get("/chat/c1", headers=ADA)).json() == []


async def test_a_broken_error_reporter_does_not_hide_the_failure(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def report(exc: BaseException, **context: Any) -> None:
        raise OSError("the error service is down")

    monkeypatch.setattr(client.app, "error_reporter", SimpleNamespace(report=report))
    with client.fake_ai([]):
        failed = await client.post("/chat", json=_body("hi"), headers=ADA)
    events = [e["type"] for e in _events(failed.text)]
    assert "error" in events
    assert events[-1] == "finish"


async def test_a_store_failure_before_the_run_is_an_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = client.app.ai.conversations
    read, reads = store.read_record, 0

    async def fails_the_second_time(conversation_id: str) -> Any:
        nonlocal reads
        reads += 1
        if reads == 2:
            raise OSError("database gone")
        return await read(conversation_id)

    reported = _record_reports(client, monkeypatch)
    monkeypatch.setattr(store, "read_record", fails_the_second_time)
    with client.fake_ai() as fake:
        failed = await client.post("/chat", json=_body("hi"), headers=ADA)
    events = [e["type"] for e in _events(failed.text)]
    assert "error" in events
    assert events[-1] == "finish"
    assert [str(exc) for exc in reported] == ["database gone"]
    fake.assert_nothing_prompted()


async def test_a_refused_answer_is_an_error_but_not_reported(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(messages: list[ModelMessage], info: Any) -> AsyncIterator[str]:
        yield "par"
        raise ContentFilterError("blocked: sk-123")

    reported = _record_reports(client, monkeypatch)
    with client.fake_ai(FunctionModel(stream_function=refuse)):
        refused = await client.post("/chat", json=_body("hi"), headers=ADA)
    [error] = [e for e in _events(refused.text) if e["type"] == "error"]
    assert "declined" in error["errorText"]
    assert "sk-123" not in refused.text
    assert reported == []
    assert await _saved(client) == []


async def test_errors_use_the_language_of_the_request(start: ClientFactory) -> None:
    async def in_spanish(request: web.Request) -> web.Response:
        set_locale("es")
        return await _chat(request)

    locales = Path(__file__).parents[2] / "starter" / "locales"
    client = await start({"APP_DEBUG": "false"}, handler=in_spanish, locales_path=locales)
    invalid = await client.post("/chat", json=_body("hi", chat="new"), headers=ADA)
    assert invalid.json()["errors"] == {"id": ["El identificador de la conversación no es válido."]}
    with client.fake_ai([]):  # The stream is written after the handler has returned.
        failed = await client.post("/chat", json=_body("hi"), headers=ADA)
    [error] = [e for e in _events(failed.text) if e["type"] == "error"]
    assert error["errorText"] == "Algo ha ido mal al responder. Vuelve a intentarlo."


@pytest.mark.parametrize("conflict", [False, True])
async def test_a_timed_out_answer_that_is_not_saved_is_an_error(
    start: ClientFactory, monkeypatch: pytest.MonkeyPatch, conflict: bool
) -> None:
    async def handler(request: web.Request) -> web.Response:
        return await ai.chat(request, agent, scope="ada", timeout=0.1)

    async def refuse(*args: Any, **kwargs: Any) -> None:
        raise ConversationConflict("c1") if conflict else OSError("disk full")

    client = await start(handler=handler)
    reported = _record_reports(client, monkeypatch)
    monkeypatch.setattr(client.app.ai.conversations, "save", refuse)
    with client.fake_ai(FunctionModel(stream_function=_slow)):
        late = await client.post("/chat", json=_body("hi"))
    [error] = [e for e in _events(late.text) if e["type"] == "error"]
    assert ("out of date" in error["errorText"]) is conflict
    assert len(reported) == (0 if conflict else 1)


async def test_messages_leave_out_validation_feedback(start: ClientFactory) -> None:
    checked = Agent(capabilities=[ai.Karu()])

    @checked.output_validator
    def mentions_ticket(text: str) -> str:
        if "ticket" not in text:
            raise ModelRetry("INTERNAL: mention the ticket")
        return text

    async def handler(request: web.Request) -> web.Response:
        return await ai.chat(request, checked, scope="ada")

    client = await start(handler=handler)
    with client.fake_ai(["no", "ticket 7"]):
        await client.post("/chat", json=_body("hi"))
    async with client.scope():
        saved = _texts(await ai.messages("c1", scope="ada"))
    assert [text for role, text in saved if role == "user"] == ["hi"]
    assert "INTERNAL" not in str(saved)
    assert "ticket 7" in saved[-1][1]


async def test_a_message_waits_for_the_answer_before_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class QuickKeepalive(streaming._Adapter):
        def __init__(self, **options: Any) -> None:
            super().__init__(**options, keepalive_interval=0.01)

    monkeypatch.setattr(streaming, "_Adapter", QuickKeepalive)
    gate = asyncio.Event()

    async def answer(messages: list[ModelMessage], info: Any) -> AsyncIterator[str]:
        yield f"answer {len(messages)}"
        await gate.wait()

    with client.fake_ai(FunctionModel(stream_function=answer)) as fake:
        first = asyncio.create_task(client.post("/chat", json=_body("tab 1"), headers=ADA))
        async with asyncio.timeout(5):
            while not fake.prompts:
                await asyncio.sleep(0.01)
        second = asyncio.create_task(client.post("/chat", json=_body("tab 2"), headers=ADA))
        await asyncio.sleep(0.1)
        assert len(fake.prompts) == 1
        gate.set()
        await first
        waited, _, _ = (await second).text.partition("data: ")
    assert ": keepalive" in waited  # or a proxy would close the waiting response
    assert [text for _, text in await _saved(client)] == ["tab 1", "answer 1", "tab 2", "answer 3"]


async def test_a_message_right_after_a_stop_is_kept(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = client.app.ai.conversations
    save, saving = store.save, asyncio.Event()

    async def slow_save(*args: Any, **kwargs: Any) -> Any:
        saving.set()
        await asyncio.sleep(0.1)
        return await save(*args, **kwargs)

    monkeypatch.setattr(store, "save", slow_save)
    with client.fake_ai(FunctionModel(stream_function=_slow)):
        stopped = asyncio.create_task(_leave_mid_answer(client, _body("stopped")))
        await saving.wait()
    with client.fake_ai("kept"):
        await client.post("/chat", json=_body("next"), headers=ADA)
    await stopped
    saved = [text for _, text in await _saved(client)]
    assert [saved[0], *saved[2:]] == ["stopped", "next", "kept"]


async def test_a_change_from_another_process_wins(client: TestClient) -> None:
    store = client.app.ai.conversations

    async def interrupted(messages: list[ModelMessage], info: Any) -> AsyncIterator[str]:
        yield "slow"
        async with client.scope():
            other = await store.load("c1")
            assert other is not None
            other.messages.append(ModelRequest(parts=[UserPromptPart("elsewhere")]))
            await store.save(other, scope="user:ada")

    with client.fake_ai("first"):
        await client.post("/chat", json=_body("start"), headers=ADA)
    with client.fake_ai(FunctionModel(stream_function=interrupted)):
        late = await client.post("/chat", json=_body("late"), headers=ADA)
    [error] = [e for e in _events(late.text) if e["type"] == "error"]
    assert "out of date" in error["errorText"]
    assert [text for _, text in await _saved(client)] == ["start", "first", "elsewhere"]


async def test_request_limit_counts_one_message_not_the_conversation(client: TestClient) -> None:
    with client.fake_ai("ok") as fake:
        for i in range(52):
            await client.post("/chat", json=_body(f"q{i}"), headers=ADA)
        fake.assert_prompted(times=52)
    assert len((await client.get("/chat/c1", headers=ADA)).json()) == 104


async def test_usage_limits_apply_to_each_message(start: ClientFactory) -> None:
    async def handler(request: web.Request) -> web.Response:
        limits = UsageLimits(request_limit=1, output_tokens_limit=3)
        return await ai.chat(request, agent, scope="ada", usage_limits=limits)

    client = await start(handler=handler)
    with client.fake_ai("two words"):
        for i in range(4):
            answer = await client.post("/chat", json=_body(f"q{i}"))
            assert [e for e in _events(answer.text) if e["type"] == "error"] == []
    with client.fake_ai("far more words than the limit allows"):
        answer = await client.post("/chat", json=_body("long"))
        assert [e for e in _events(answer.text) if e["type"] == "error"]


async def test_leaving_keeps_answers_that_follow_an_interrupted_tool_call(
    start: ClientFactory,
) -> None:
    tool_agent = Agent(name="support", capabilities=[ai.Karu()])
    started = asyncio.Event()

    @tool_agent.tool_plain
    async def look_up() -> str:
        started.set()
        await asyncio.sleep(30)
        return "never"

    async def handler(request: web.Request) -> web.Response:
        return await ai.chat(request, tool_agent, scope="ada")

    client = await start(handler=handler)
    with client.fake_ai(TestModel()):
        async with client.stream("POST", "/chat", json=_body("q1")) as response:
            async for _ in response.aiter_bytes():
                if started.is_set():
                    break
    with client.fake_ai("full answer"):
        await client.post("/chat", json=_body("q2"))
    with client.fake_ai(FunctionModel(stream_function=_slow)):
        await _leave_mid_answer(client, _body("q3"))
    async with client.scope():
        saved = [text for _, text in _texts(await ai.messages("c1", scope="ada")) if text]
        record = await client.app.ai.conversations.read_record("c1")
    assert saved[:4] == ["q1", "q2", "full answer", "q3"]
    assert saved[4].startswith("t0 ")
    assert record is not None
    assert not record.branches


async def test_failing_to_save_an_interrupted_edit_keeps_the_old_turn(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with client.fake_ai("one"):
        await client.post("/chat", json=_body("first", message="a"), headers=ADA)

    async def refuse(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(client.app.ai.conversations, "save", refuse)
        with client.fake_ai(FunctionModel(stream_function=_slow)):
            await _leave_mid_answer(client, _body("edited", message="a"))
    saved = await _saved(client)
    assert [text for _, text in saved] == ["first", "one"]


async def test_messages_leave_out_the_system_prompt(start: ClientFactory) -> None:
    prompted = Agent(system_prompt="SECRET", capabilities=[ai.Karu()])

    async def handler(request: web.Request) -> web.Response:
        return await ai.chat(request, prompted, scope="ada")

    client = await start(handler=handler)
    with client.fake_ai("hello"):
        await client.post("/chat", json=_body("hi"))
    async with client.scope():
        saved = await ai.messages("c1", scope="ada")
    assert _texts(saved) == [("user", "hi"), ("assistant", "hello")]


async def test_outdated_requests_ask_for_a_reload_and_are_not_reported(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    reported = _record_reports(client, monkeypatch)

    with client.fake_ai("one"):
        await client.post("/chat", json=_body("first"), headers=ADA)
        regenerate = {**_body("unsaved"), "trigger": "regenerate-message"}
        refused = await client.post("/chat", json=regenerate, headers=ADA)
    [error] = [e for e in _events(refused.text) if e["type"] == "error"]
    assert "Reload it" in error["errorText"]
    assert reported == []


async def test_chat_text_joins_the_streamed_answer(client: TestClient) -> None:
    with client.fake_ai("The answer is 42.\nReally."):
        res = await client.post("/chat", json=_body("question"), headers=ADA)
    assert res.chat_text() == "The answer is 42.\nReally."
    with pytest.raises(AssertionError, match=r"ai\.chat"):
        (await client.get("/chat/c1", headers=ADA)).chat_text()


async def test_a_message_with_too_many_json_values_is_refused(tmp_path: Path) -> None:
    async with TestClient(_app(tmp_path / "chat.db")) as client:
        body = {**_body("hi"), "more": [0] * 200_000}
        (await client.post("/chat", json=body, headers={"x-user": "7"})).assert_status(413)


@pytest.mark.parametrize(
    ("body", "errors"),
    [
        ({"id": "c1"}, {"trigger": ["The trigger field is required."]}),
        (
            {"id": "c1", "trigger": "send"},
            {"trigger": ["The trigger field: Use one of submit-message, regenerate-message."]},
        ),
        (
            {"trigger": "submit-message", "id": "c1", "messages": [{"role": "user"}]},
            {
                "messages.0.id": ["The messages.0.id field is required."],
                "messages.0.parts": ["The messages.0.parts field is required."],
            },
        ),
        (
            {
                "trigger": "submit-message",
                "id": "c1",
                "messages": [{"id": "m1", "role": "user", "parts": [{"type": "text"}, "hi"]}],
            },
            {
                "messages.0.parts.0.text": ["The messages.0.parts.0.text field is required."],
                "messages.0.parts.1": [
                    "The messages.0.parts.1 field: Input should be a valid dictionary"
                ],
            },
        ),
    ],
)
async def test_a_wrong_body_names_the_fields_the_client_sent(
    client: TestClient, body: dict[str, Any], errors: dict[str, list[str]]
) -> None:
    refused = await client.post("/chat", json=body, headers=ADA)

    assert refused.status_code == 422
    assert refused.json()["errors"] == errors


async def test_an_answer_can_be_asked_for_again(client: TestClient) -> None:
    with client.fake_ai(["first", "second"]):
        await client.post("/chat", json=_body("hi"), headers=ADA)
        again = {**_body("hi"), "trigger": "regenerate-message"}
        response = await client.post("/chat", json=again, headers=ADA)

    assert "second" in response.chat_text()
    assert await _saved(client) == [("user", "hi"), ("assistant", "second")]


def _tool(**fields: Any) -> dict[str, Any]:
    return {"type": "tool-x", "toolCallId": "1", "input": {}, **fields}


@pytest.mark.parametrize(
    ("part", "errors"),
    [
        (_tool(state="output-error"), {"errorText": "field is required."}),
        (
            _tool(state="approval-responded", approval={"id": "a", "approved": "yes please"}),
            {"approval.approved": "field: Input should be a valid boolean"},
        ),
        (
            _tool(state="approval-responded", approval={"approved": True}),
            {"approval.id": "field is required."},
        ),
        (
            _tool(state="input-available", approval=5),
            {"approval": "field: Input should be a valid dictionary"},
        ),
        (_tool(state="bogus"), {"state": "field: This kind of part has no such state."}),
        ({"type": "tool-x"}, {"toolCallId": "field is required."}),
        (_tool(errorText=5), {"errorText": "field: Input should be a valid string"}),
        (
            {"type": "text", "text": "a", "state": "x"},
            {"state": "field: Input should be 'streaming' or 'done'"},
        ),
        (
            {
                "type": "dynamic-tool",
                "toolCallId": "1",
                "toolName": "n",
                "state": "input-available",
            },
            {"input": "field is required."},
        ),
    ],
)
async def test_a_wrong_tool_part_names_its_field(
    client: TestClient, part: dict[str, Any], errors: dict[str, str]
) -> None:
    message = {"id": "m1", "role": "assistant", "parts": [part]}
    body = {"id": "c1", "trigger": "submit-message", "messages": [message]}

    refused = await client.post("/chat", json=body, headers=ADA)

    assert refused.status_code == 422
    found = refused.json()["errors"]
    assert set(found) == {f"messages.0.parts.0.{field}" for field in errors}
    for field, reason in errors.items():
        name = f"messages.0.parts.0.{field}"
        assert found[name][0].startswith(f"The {name} {reason}")
