"""``ai.chat()``: streaming, ownership, saving on disconnect and safe errors."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel

from karu import App, Options, Routes, ai, web
from karu.auth import set_current_user
from karu.config.env import read_testing_env
from karu.testing import TestClient

agent = Agent(name="support", capabilities=[ai.Karu()], instructions="Be kind.")


class _User:
    def __init__(self, user_id: str) -> None:
        self.id = user_id


async def _chat(r: web.Request) -> web.Response:
    if user_id := r.headers.get("x-user"):
        set_current_user(_User(user_id))
    return await ai.chat(r, agent)


async def _history(r: web.Request) -> web.Response:
    set_current_user(_User(r.headers["x-user"]))
    return web.json(await ai.messages(r.path_value("id")))


def _app(tmp_path: Path, env: dict[str, str] | None = None, *, routing: Any = _chat) -> App:
    def routes(router: Any) -> None:
        router.post("/chat", routing)
        router.get("/chat/{id}", _history)

    db = {"DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'chat.db'}", "AI_CONVERSATIONS": "database"}
    return App(
        Options(
            env=read_testing_env({**db, **(env or {})}),
            migrations=(ai.conversations_migration(),),
            routes=Routes(bare=routes),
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


async def test_chat_streams_and_remembers(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with TestClient(app) as client:
        async with client.scope():
            await app.migrator().run()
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


async def test_chat_rejects_what_it_should(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with TestClient(app) as client:
        async with client.scope():
            await app.migrator().run()
        with client.fake_ai() as fake:
            await client.post("/chat", json=_body("hi"), headers=ADA)
            other = await client.post("/chat", json=_body("steal"), headers={"x-user": "bob"})
            assert other.status_code == 404
            guest = await client.post("/chat", json=_body("hi"))
            assert guest.status_code == 401
            for bad in ({"nope": 1}, _body("x", chat=""), _body("x", chat="a" * 192)):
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


async def test_leaving_saves_the_partial_answer(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with TestClient(app) as client:
        async with client.scope():
            await app.migrator().run()
        with client.fake_ai(FunctionModel(stream_function=_slow)):
            await _leave_mid_answer(client, _body("long"))
        [question, answer] = _texts((await client.get("/chat/c1", headers=ADA)).json())
        assert question == ("user", "long")
        assert answer[1].startswith("t0 t1 t2 t3")
        assert "t400" not in answer[1]
        with client.fake_ai("Sure."):
            more = await client.post("/chat", json=_body("go on"), headers=ADA)
            assert "Sure." in "".join(e.get("delta", "") for e in _events(more.text))
        assert len((await client.get("/chat/c1", headers=ADA)).json()) == 4


async def test_leaving_an_edited_message_replaces_its_turn(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with TestClient(app) as client:
        async with client.scope():
            await app.migrator().run()
        with client.fake_ai(["one", "two"]):
            await client.post("/chat", json=_body("first", message="a"), headers=ADA)
            await client.post("/chat", json=_body("second", message="b"), headers=ADA)
        with client.fake_ai(FunctionModel(stream_function=_slow)):
            await _leave_mid_answer(client, _body("second, edited", message="b"))
        saved = _texts((await client.get("/chat/c1", headers=ADA)).json())
        assert [text for _, text in saved[:3]] == ["first", "one", "second, edited"]
        assert saved[3][1].startswith("t0 ")
        assert len(saved) == 4
        async with client.scope():
            record = await app.ai.conversations.read_record("c1")
            assert record is not None
            assert len(record.branches) == 1


@pytest.mark.parametrize("debug", [False, True])
async def test_failure_is_reported_and_hidden_outside_debug(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, debug: bool
) -> None:
    async def broken(messages: list[ModelMessage], info: Any) -> AsyncIterator[str]:
        yield "wait"
        raise RuntimeError("key sk-123 refused")

    app = _app(tmp_path, {"APP_DEBUG": str(debug).lower()})
    reported: list[BaseException] = []

    async def report(exc: BaseException, **context: Any) -> None:
        reported.append(exc)

    monkeypatch.setattr(app, "error_reporter", SimpleNamespace(report=report))
    async with TestClient(app) as client:
        async with client.scope():
            await app.migrator().run()
        with client.fake_ai(FunctionModel(stream_function=broken)):
            failed = await client.post("/chat", json=_body("hi"), headers=ADA)
        [error] = [e for e in _events(failed.text) if e["type"] == "error"]
        assert ("sk-123" in failed.text) is debug
        assert error["errorText"]
        assert [str(exc) for exc in reported] == ["key sk-123 refused"]
        assert (await client.get("/chat/c1", headers=ADA)).json() == []


async def test_two_tabs_at_once_keep_one_answer(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with TestClient(app) as client:
        async with client.scope():
            await app.migrator().run()
        gate = asyncio.Event()

        async def waits(messages: list[ModelMessage], info: Any) -> AsyncIterator[str]:
            yield "slow"
            await gate.wait()

        with client.fake_ai("first"):
            await client.post("/chat", json=_body("start"), headers=ADA)
        with client.fake_ai(FunctionModel(stream_function=waits)):
            slow = asyncio.create_task(client.post("/chat", json=_body("tab 1"), headers=ADA))
            await asyncio.sleep(0.2)
        with client.fake_ai("quick"):
            await client.post("/chat", json=_body("tab 2"), headers=ADA)
        gate.set()
        [error] = [e for e in _events((await slow).text) if e["type"] == "error"]
        assert "changed in the meantime" in error["errorText"]
        saved = _texts((await client.get("/chat/c1", headers=ADA)).json())
        assert [text for _, text in saved] == ["start", "first", "tab 2", "quick"]


async def test_request_limit_counts_one_message_not_the_conversation(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with TestClient(app) as client:
        async with client.scope():
            await app.migrator().run()
        with client.fake_ai("ok") as fake:
            for i in range(52):
                await client.post("/chat", json=_body(f"q{i}"), headers=ADA)
            fake.assert_prompted(times=52)
        assert len((await client.get("/chat/c1", headers=ADA)).json()) == 104


async def test_leaving_keeps_answers_that_follow_an_interrupted_tool_call(tmp_path: Path) -> None:
    tool_agent = Agent(name="support", capabilities=[ai.Karu()])
    started = asyncio.Event()

    @tool_agent.tool_plain
    async def look_up() -> str:
        started.set()
        await asyncio.sleep(30)
        return "never"

    async def handler(r: web.Request) -> web.Response:
        return await ai.chat(r, tool_agent, scope="ada")

    app = _app(tmp_path, routing=handler)
    async with TestClient(app) as client:
        async with client.scope():
            await app.migrator().run()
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
            record = await app.ai.conversations.read_record("c1")
        assert saved[:4] == ["q1", "q2", "full answer", "q3"]
        assert saved[4].startswith("t0 ")
        assert record is not None
        assert not record.branches


async def test_failing_to_save_an_interrupted_edit_keeps_the_old_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path)
    async with TestClient(app) as client:
        async with client.scope():
            await app.migrator().run()
        with client.fake_ai("one"):
            await client.post("/chat", json=_body("first", message="a"), headers=ADA)

        async def refuse(*args: Any, **kwargs: Any) -> None:
            raise OSError("disk full")

        with monkeypatch.context() as patch:
            patch.setattr(app.ai.conversations, "save", refuse)
            with client.fake_ai(FunctionModel(stream_function=_slow)):
                await _leave_mid_answer(client, _body("edited", message="a"))
        saved = _texts((await client.get("/chat/c1", headers=ADA)).json())
        assert [text for _, text in saved] == ["first", "one"]


async def test_messages_leave_out_the_system_prompt(tmp_path: Path) -> None:
    prompted = Agent(system_prompt="SECRET", capabilities=[ai.Karu()])

    async def handler(r: web.Request) -> web.Response:
        return await ai.chat(r, prompted, scope="ada")

    app = _app(tmp_path, routing=handler)
    async with TestClient(app) as client:
        async with client.scope():
            await app.migrator().run()
        with client.fake_ai("hello"):
            await client.post("/chat", json=_body("hi"))
        async with client.scope():
            saved = await ai.messages("c1", scope="ada")
        assert _texts(saved) == [("user", "hi"), ("assistant", "hello")]


async def test_outdated_requests_ask_for_a_reload_and_are_not_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path)
    reported: list[BaseException] = []

    async def report(exc: BaseException, **context: Any) -> None:
        reported.append(exc)

    monkeypatch.setattr(app, "error_reporter", SimpleNamespace(report=report))
    async with TestClient(app) as client:
        async with client.scope():
            await app.migrator().run()
        with client.fake_ai("one"):
            await client.post("/chat", json=_body("first"), headers=ADA)
            regenerate = {**_body("unsaved"), "trigger": "regenerate-message"}
            refused = await client.post("/chat", json=regenerate, headers=ADA)
        [error] = [e for e in _events(refused.text) if e["type"] == "error"]
        assert "Reload it" in error["errorText"]
        assert reported == []
