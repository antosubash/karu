"""Reusable backend-agnostic contract suite for saved AI conversation stores."""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_conversation_store"]


async def _conflicts(awaitable: Any) -> bool:
    from pydantic_ai.conversation_store import ConversationConflict

    try:
        await awaitable
    except ConversationConflict:
        return True
    return False


async def contract_conversation_store(
    store: Any, *, details: bool = True, deletes_messages: bool = True
) -> None:
    """Exercise a ``ConversationStore``: saves, owners, conflicts, branches, forks and deletes.

    Pydantic AI leaves two things to each store: pass ``details=False`` when yours has no
    ``write_details``, and ``deletes_messages=False`` when it keeps messages nobody reaches.
    """
    from pydantic_ai import DeferredToolRequests
    from pydantic_ai.conversation import Conversation
    from pydantic_ai.messages import (
        ModelRequest,
        ModelResponse,
        TextPart,
        ToolCallPart,
        UserPromptPart,
    )

    owner = f"user:{uuid.uuid4().hex}"
    first_id, fork_id = uuid.uuid4().hex, uuid.uuid4().hex

    def turn(question: str, answer: str) -> list[Any]:
        return [
            ModelRequest(parts=[UserPromptPart(question)]),
            ModelResponse(parts=[TextPart(answer)]),
        ]

    check(await store.load(first_id) is None, "an unknown conversation must load as None")

    # A saved conversation comes back the same, for its owner only.
    chat = Conversation(messages=turn("hi 🌱", "hello"), conversation_id=first_id)
    check(len(await store.save(chat, scope=owner)) == 2, "the first save must store 2 messages")
    loaded = await store.load(first_id, scope=owner)
    check(loaded is not None and loaded.messages == chat.messages, "messages must round-trip")
    check(await store.load(first_id, scope="user:other") is None, "another owner must see nothing")

    # A second save stores only what is new, and a stale copy can't overwrite it.
    stale = await store.load(first_id, scope=owner)
    loaded.messages.extend(turn("more", "sure"))
    check(len(await store.save(loaded, scope=owner)) == 2, "a save must store only new messages")
    stale.messages.extend(turn("late", "no"))
    check(await _conflicts(store.save(stale, scope=owner)), "a stale save must conflict")
    duplicate = Conversation(messages=turn("dup", "no"), conversation_id=first_id)
    check(await _conflicts(store.save(duplicate, scope=owner)), "a duplicate id must conflict")
    entries = await store.load_entries(first_id, scope=owner)
    check(len(entries) == 4, "a refused save must leave nothing behind")
    window = await store.load(first_id, limit=2, scope=owner)
    check(window.messages == loaded.messages[2:], "limit must load the newest messages")

    # Title and metadata survive the next save.
    if details:
        await store.update(first_id, title="Plants", metadata={"pinned": True}, scope=owner)
    loaded = await store.load(first_id, scope=owner)
    loaded.messages.extend(turn("third", "ok"))
    await store.save(loaded, scope=owner)
    record = await store.read_record(first_id)
    if details:
        check(record.title == "Plants", "a save must keep the title")
        check(record.metadata == {"pinned": True}, "a save must keep the metadata")
    check(
        [r.conversation_id for r in await store.read_records(scope=owner)] == [first_id],
        "read_records(scope=) must list only the owner's conversations",
    )

    # ``ai.chat()`` replaces a record on its own before it runs approved tools: once per revision.
    waiting = await store.load(first_id, scope=owner)
    waiting.deferred_tool_requests = DeferredToolRequests(approvals=[ToolCallPart("pay", {}, "p")])
    await store.save(waiting, scope=owner)
    record = await store.read_record(first_id)
    check(record.deferred_tool_requests is not None, "a save must keep what a run waits for")
    won, lost = (
        replace(record, deferred_tool_requests=None, revision=uuid.uuid4().hex) for _ in range(2)
    )
    await store.write_record(won, expected_revision=record.revision)
    late = store.write_record(lost, expected_revision=record.revision)
    check(await _conflicts(late), "a second write for the same revision must conflict")
    claimed = await store.load(first_id, scope=owner)
    check(claimed.revision == won.revision, "a refused write must change nothing")
    check(claimed.deferred_tool_requests is None, "a write must replace what a run waits for")
    check(claimed.messages == loaded.messages, "a write without new entries must keep the history")
    record = await store.read_record(first_id)

    # Branching keeps the turn it leaves; a fork shares messages with its source.
    left = record.head_id
    branched = await store.branch(first_id, at=4, expected_revision=record.revision, scope=owner)
    branched.messages.extend(turn("third again", "better"))
    await store.save(branched, scope=owner)
    record = await store.read_record(first_id)
    check(list(record.branches) == [left], "a branch must remember the turn it left")
    fork = await store.fork(first_id, at=2, new_conversation_id=fork_id, scope=owner)
    fork.messages.extend(turn("elsewhere", "yes"))
    await store.save(fork, scope=owner)

    # Deleting one side leaves the other whole, and needs the current revision.
    check(await _conflicts(store.delete_record(first_id, expected_revision="old")), "stale delete")
    await store.delete_record(first_id, expected_revision=record.revision)
    check(await store.load(first_id) is None, "a deleted conversation must be gone")
    kept = await store.load(fork_id, scope=owner)
    check(kept is not None and kept.messages == fork.messages, "a fork must outlive its source")
    record = await store.read_record(fork_id)
    head = record.head_id
    await store.delete_record(fork_id, expected_revision=record.revision)
    if not deletes_messages:
        return
    try:
        await store.read_entry(head)
    except LookupError:
        pass
    else:
        check(False, "messages nobody reaches must be deleted with the last conversation")
