"""``ai.chat()``: a tool that needs approval runs once for each approval."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent, DeferredToolRequests
from pydantic_ai.conversation_store import InMemoryConversationStore
from pydantic_ai.messages import ModelMessage, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from karu import App, Options, Routes, ai, web
from karu.config.env import read_testing_env
from karu.testing import TestClient

OUTDATED = "This conversation is out of date"


class Shop:
    """A chat whose agent asks before it pays, served by as many apps as a test starts."""

    def __init__(self) -> None:
        self.paid = 0
        self.paying = asyncio.Event()
        self.finish = asyncio.Event()
        self.finish.set()
        self.model_fails = False
        self.seen: list[ModelMessage] = []
        self.agent = Agent(capabilities=[ai.Karu()], output_type=[str, DeferredToolRequests])
        self.agent.tool_plain(requires_approval=True)(self.pay)
        self.model = FunctionModel(stream_function=self.answer)

    async def pay(self) -> str:
        self.paid += 1
        self.paying.set()
        await self.finish.wait()
        return "paid"

    async def answer(self, messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        self.seen = messages
        [*_, last] = [
            p for p in messages[-1].parts if isinstance(p, UserPromptPart | ToolReturnPart)
        ]
        if self.model_fails:
            raise RuntimeError("the provider is down")
        if last.content in ("pay", "pay twice"):
            for index in range(1 if last.content == "pay" else 2):
                call = f"call-{len(messages)}-{index}"
                yield {index: DeltaToolCall("pay", "{}", tool_call_id=call)}
        else:
            yield f"re: {last.content}"

    async def chat(self, request: web.Request) -> web.Response:
        return await ai.chat(request, self.agent, scope="ada")


type StartApp = Callable[[], Awaitable[TestClient]]


@pytest.fixture
def shop() -> Shop:
    return Shop()


@pytest.fixture(params=["sqlite", "postgres", "memory"])
def saved_in(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[str, Any]:
    """The database of the apps, and the store they share instead of it, if any."""
    if request.param == "postgres":
        return request.getfixturevalue("pg_schema_url"), None
    memory = InMemoryConversationStore() if request.param == "memory" else None
    return f"sqlite+aiosqlite:///{tmp_path / 'ai.db'}", memory


@pytest.fixture
async def start(saved_in: tuple[str, Any], shop: Shop) -> AsyncGenerator[StartApp]:
    """Start one more app, as another server process would, on the same saved conversations."""
    url, store = saved_in
    async with AsyncExitStack() as stack:

        async def factory() -> TestClient:
            app = App(
                Options(
                    env=read_testing_env({"DB_URL": url, "AI_CONVERSATION_STORE": "database"}),
                    migrations=(ai.conversations_migration(),),
                    routes=Routes(bare=lambda router: router.post("/chat", shop.chat)),
                    ai_conversation_store=store,
                )
            )
            client = await stack.enter_async_context(TestClient(app))
            stack.enter_context(client.fake_ai(shop.model))
            async with client.scope():
                await app.migrator().run()
            return client

        yield factory


async def _say(client: TestClient, text: str) -> str:
    part = {"type": "text", "text": text}
    return await _send(client, {"id": f"m-{text}", "role": "user", "parts": [part]})


async def _send(client: TestClient, message: dict[str, Any]) -> str:
    body = {"id": "c1", "trigger": "submit-message", "messages": [message]}
    response = await client.post("/chat", json=body)
    assert response.status_code == 200, response.text
    return response.text


async def _shown(client: TestClient) -> list[dict[str, Any]]:
    async with client.scope():
        return await ai.messages("c1", scope="ada")


async def _tool_part(client: TestClient) -> dict[str, Any]:
    parts = [part for message in await _shown(client) for part in message["parts"]]
    return [part for part in parts if part["type"] == "tool-pay"][-1]


async def _ask_to_pay(client: TestClient) -> dict[str, Any]:
    """Ask for a payment, and return the message that approves it."""
    await _say(client, "pay")
    return await _approval(client)


async def _approval(client: TestClient, *, approved: bool = True) -> dict[str, Any]:
    part = await _tool_part(client)
    assert part["state"] == "approval-requested"
    answer = {"id": part["toolCallId"], "approved": approved}
    part = {**part, "state": "approval-responded", "approval": answer}
    return {"id": "a1", "role": "assistant", "parts": [part]}


async def test_an_approval_sent_to_two_processes_runs_the_tool_once(
    start: StartApp, shop: Shop
) -> None:
    clients = [await start(), await start()]
    approval = await _ask_to_pay(clients[0])
    answers = await asyncio.gather(*(_send(client, approval) for client in clients))
    assert shop.paid == 1
    assert sorted(OUTDATED in answer for answer in answers) == [False, True]
    assert (await _tool_part(clients[1]))["output"] == "paid"
    assert "re: thanks" in await _say(clients[0], "thanks")


async def test_an_approval_that_arrives_while_the_tool_runs_is_refused(
    start: StartApp, shop: Shop
) -> None:
    first, second = await start(), await start()
    approval = await _ask_to_pay(first)
    shop.finish.clear()
    running = asyncio.create_task(_send(first, approval))
    await asyncio.wait_for(shop.paying.wait(), 5)
    assert (await _tool_part(second))["state"] != "approval-requested"
    assert OUTDATED in await _send(second, approval)
    shop.finish.set()
    assert OUTDATED not in await running
    assert shop.paid == 1
    assert (await _tool_part(second))["output"] == "paid"


async def test_an_approved_run_that_never_finished_needs_a_new_approval(
    start: StartApp, shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = await start(), await start()
    approval = await _ask_to_pay(first)
    shop.model_fails = True  # after the tool ran, so the run is lost as when the process ends
    failed = await _send(first, approval)
    assert "Reload to see what was done" in failed
    assert "try again" not in failed
    assert shop.paid == 1
    shop.model_fails = False
    for client in (first, second):  # a retry of the request, and one after a restart
        assert OUTDATED in await _send(client, approval)
    assert shop.paid == 1
    assert "interrupted" in (await _tool_part(second))["output"]

    # The conversation goes on, and the model knows that it has no result.
    assert "re: status?" in await _say(second, "status?")
    results = [p for m in shop.seen for p in m.parts if isinstance(p, ToolReturnPart)]
    assert [result.outcome for result in results] == ["interrupted"]
    assert (await _tool_part(second))["state"] != "approval-requested"
    assert '"error"' not in await _send(second, {**await _ask_to_pay(second), "id": "a2"})
    assert shop.paid == 2


async def test_leaving_while_an_approved_tool_runs_uses_the_approval_up(
    start: StartApp, shop: Shop
) -> None:
    client = await start()
    approval = await _ask_to_pay(client)
    shop.finish.clear()
    body = {"id": "c1", "trigger": "submit-message", "messages": [approval]}
    async with client.stream("POST", "/chat", json=body) as response:
        async for _ in response.aiter_bytes():
            if shop.paying.is_set():
                break
    shop.finish.set()
    assert OUTDATED in await _send(client, approval)
    assert shop.paid == 1
    assert "re: hello" in await _say(client, "hello")


async def test_a_denial_that_failed_can_be_sent_again(start: StartApp, shop: Shop) -> None:
    client = await start()
    await _say(client, "pay")
    denial = await _approval(client, approved=False)
    shop.model_fails = True
    assert '"error"' in await _send(client, denial)
    shop.model_fails = False
    assert '"error"' not in await _send(client, denial)
    assert shop.paid == 0


async def test_approving_only_some_of_the_calls_uses_no_approval_up(
    start: StartApp, shop: Shop
) -> None:
    client = await start()
    await _say(client, "pay twice")
    parts = [part for message in await _shown(client) for part in message["parts"]]
    waiting = [part for part in parts if part["type"] == "tool-pay"]
    approved = [
        {
            **part,
            "state": "approval-responded",
            "approval": {"id": part["toolCallId"], "approved": True},
        }
        for part in waiting
    ]
    some = {"id": "a1", "role": "assistant", "parts": [approved[0], waiting[1]]}
    assert '"error"' in await _send(client, some)
    assert shop.paid == 0
    assert '"error"' not in await _send(client, {**some, "parts": approved})
    assert shop.paid == 2
