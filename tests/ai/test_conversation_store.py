"""The database conversation store: contract, cleanup, races and pruning."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import DeferredToolRequests
from pydantic_ai.conversation import Conversation
from pydantic_ai.conversation_store import ConversationConflict, InMemoryConversationStore
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from karu import App, Options, ai
from karu.config.env import read_testing_env
from karu.db.errors import DBError
from karu.testing import TestClient
from karu.testing.contracts import contract_conversation_store


@pytest.fixture(params=["sqlite", "postgres"])
def db_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "postgres":
        return request.getfixturevalue("pg_schema_url")
    return f"sqlite+aiosqlite:///{tmp_path / 'ai.db'}"


@pytest.fixture
async def app(db_url: str) -> AsyncGenerator[App]:
    app = App(
        Options(
            env=read_testing_env({"DB_URL": db_url, "AI_CONVERSATION_STORE": "database"}),
            migrations=(ai.conversations_migration(),),
        )
    )
    async with app.scope():
        await app.migrator().run()
    yield app
    await app.close()


def _turn(text: str) -> list[Any]:
    return [
        ModelRequest(parts=[UserPromptPart(text)]),
        ModelResponse(parts=[TextPart(f"re: {text}")]),
    ]


async def test_database_store_meets_the_contract(app: App) -> None:
    async with app.scope():
        assert isinstance(app.ai.conversations, ai.DatabaseConversationStore)
        await contract_conversation_store(app.ai.conversations)
        assert await app.db.table("ai_messages").count() == 0


async def test_database_store_meets_the_contract_inside_a_transaction(app: App) -> None:
    async with app.scope(), app.db.transaction():
        await contract_conversation_store(app.ai.conversations)


async def test_memory_store_meets_the_contract() -> None:
    await contract_conversation_store(InMemoryConversationStore())


async def test_the_contract_allows_a_store_without_details() -> None:
    class Store(InMemoryConversationStore):
        async def write_details(self, *args: Any, **kwargs: Any) -> Any:
            raise NotImplementedError

    await contract_conversation_store(Store(), details=False)


async def test_only_one_of_two_concurrent_saves_wins(app: App) -> None:
    async with app.scope():
        store = app.ai.conversations
        await store.save(Conversation(messages=_turn("one"), conversation_id="c"))
        copies = [await store.load("c") for _ in range(4)]

        async def save(copy: Any, text: str) -> bool:
            copy.messages.extend(_turn(text))
            try:
                await store.save(copy)
            except ConversationConflict:
                return False
            return True

        won = await asyncio.gather(*(save(c, f"n{i}") for i, c in enumerate(copies)))
        assert won.count(True) == 1
        assert await app.db.table("ai_messages").count() == 4


async def test_fork_racing_a_delete_never_leaves_a_broken_conversation(app: App) -> None:
    async with app.scope():
        store = app.ai.conversations
        for attempt in range(8):
            source, fork = f"s{attempt}", f"f{attempt}"
            await store.save(Conversation(messages=_turn("one"), conversation_id=source))
            record = await store.read_record(source)
            assert record is not None
            results = await asyncio.gather(
                store.fork(source, new_conversation_id=fork),
                store.delete_record(source, expected_revision=record.revision),
                return_exceptions=True,
            )
            assert results[1] is None
            forked = await store.load(fork)
            if isinstance(results[0], BaseException):
                assert forked is None
            else:
                assert forked is not None
                assert len(forked.messages) == 2


async def test_prune_deletes_only_old_conversations(app: App) -> None:
    async with TestClient(app) as client, client.scope():
        store = app.ai.conversations
        await store.save(Conversation(messages=_turn("old"), conversation_id="old"))
        client.travel(timedelta(days=40))
        await store.save(Conversation(messages=_turn("new"), conversation_id="new"))

        missing = await client.command().run("ai:prune")
        assert missing.exit_code == 2
        for days in ("-1", "x", "1000000"):
            invalid = await client.command().run("ai:prune", f"--days={days}")
            assert invalid.exit_code == 2
            assert "is not a valid number of days" in invalid.output
        result = await client.command().run("ai:prune", "--days=30")
        assert result.exit_code == 0
        assert "Deleted 1 conversation(s)." in result.output
        assert await store.read_record("old") is None
        assert await store.read_record("new") is not None


async def test_missing_tables_name_the_migration(tmp_path: Path) -> None:
    app = App(Options(env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'e.db'}"})))
    try:
        async with app.scope():
            with pytest.raises(DBError, match="conversations_migration"):
                await ai.DatabaseConversationStore(app).load("c")
    finally:
        await app.close()


async def test_bytes_in_messages_and_records_are_saved(app: App) -> None:
    raw = b"\x89PNG\xff"
    messages = [
        ModelRequest(parts=[UserPromptPart("x")], metadata={"raw": raw}),
        ModelResponse(
            parts=[ToolCallPart("draw", {"raw": raw}, tool_call_id="1")],
            provider_details={"raw": raw},
        ),
        ModelRequest(parts=[ToolReturnPart("draw", raw, tool_call_id="1", metadata={"raw": raw})]),
    ]
    waiting = DeferredToolRequests(metadata={"1": {"raw": raw}})
    async with app.scope():
        store = app.ai.conversations
        chat = Conversation(messages=messages, conversation_id="c", deferred_tool_requests=waiting)
        await store.save(chat)
        loaded = await store.load("c")
        assert loaded is not None
        assert len(loaded.messages) == 3
        assert loaded.deferred_tool_requests is not None


async def test_metadata_can_hold_a_date(app: App) -> None:
    async with app.scope():
        store = app.ai.conversations
        await store.save(Conversation(messages=_turn("hi"), conversation_id="c"))
        await store.update("c", metadata={"due": datetime(2026, 1, 2, tzinfo=UTC)})
        record = await store.read_record("c")
        assert record is not None
        assert record.metadata is not None
        assert record.metadata["due"].startswith("2026-01-02T00:00:00")


async def test_prune_asks_the_store_which_conversations_are_old() -> None:
    class Store(InMemoryConversationStore):
        async def revisions_before(self, before: datetime) -> list[tuple[str, str]]:
            record = await self.read_record("c")
            assert record is not None
            return [("c", record.revision)]

    store = Store()
    await store.save(Conversation(messages=_turn("hi"), conversation_id="c"))
    app = App(Options(env=read_testing_env(), ai_conversation_store=store))
    async with app.scope():
        assert await app.ai.prune(older_than=timedelta(days=1)) == 1
    await app.close()
