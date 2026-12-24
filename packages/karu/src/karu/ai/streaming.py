"""Stream an agent's answer to the browser and save the conversation around it."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pydantic
from pydantic_ai import CancellationToken, RunCancelled, UsageLimits
from pydantic_ai.conversation_store import ConversationConflict
from pydantic_ai.exceptions import UserError
from pydantic_ai.ui.vercel_ai import VercelAIAdapter, VercelAIEventStream
from pydantic_ai.ui.vercel_ai.response_types import BaseChunk, ErrorChunk

from karu._internal.errors import HttpError, NotFoundError, UnauthorizedError, ValidationError
from karu._internal.scope import require_app
from karu.validation._format import extract_pydantic_errors
from karu.web.sse import stream as stream_response

if TYPE_CHECKING:
    from pydantic_ai import Agent

    from karu.web.request import Request
    from karu.web.response import Response

__all__ = ["chat", "messages", "user_scope"]

#: Requests to the model that one chat message may cause, tool calls included.
REQUESTS_PER_MESSAGE = 50
#: How long an interrupted run may take to stop and save after the client has gone.
SAVE_TIMEOUT = 10.0
MAX_ID_LENGTH = 191
_SDK_VERSION = 6
_FAILED = "Something went wrong while answering. Please try again."
_CHANGED = "This conversation changed in the meantime. Reload it and try again."


def user_scope() -> str:
    """The owner of the current user's conversations; ``UnauthorizedError`` for a guest."""
    from karu.auth.via import id as auth_id

    user_id = auth_id()
    if user_id is None:
        raise UnauthorizedError()
    return f"user:{user_id}"


def _is_outdated_request(error: Exception) -> bool:
    """Whether the client continued a conversation that is no longer the stored one."""
    if isinstance(error.__cause__, ConversationConflict):
        return True
    # Requests refused before the run have no error type of their own, but all of them tell the
    # client to reload "from the server".
    return isinstance(error, UserError) and "from the server" in str(error)


class _EventStream(VercelAIEventStream[Any, Any]):
    """Report failures to the app, and tell the client only what is safe to show."""

    async def on_error(self, error: Exception) -> AsyncIterator[BaseChunk]:
        app = require_app("karu.ai.chat()")
        changed = _is_outdated_request(error)
        if not changed:
            await app.error_reporter.report(error, phase="ai.chat")
        async for chunk in super().on_error(error):
            if isinstance(chunk, ErrorChunk) and (changed or not app.config.app.debug):
                chunk = ErrorChunk(error_text=_CHANGED if changed else _FAILED)
            yield chunk


class _Adapter(VercelAIAdapter[Any, Any]):
    def build_event_stream(self) -> _EventStream:
        return _EventStream(
            self.run_input,
            accept=self.accept,
            sdk_version=self.sdk_version,
            server_message_id=self.server_message_id,
            manage_system_prompt=self.manage_system_prompt,
        )


async def chat(
    r: Request,
    agent: Agent[Any, Any],
    *,
    scope: str | None = None,
    usage_limits: UsageLimits | None = None,
    **run_options: Any,
) -> Response:
    """Answer a chat message, streaming in the format of the Vercel AI SDK's ``useChat``.

    The conversation named by the request's ``id`` is loaded and saved on the server for its owner,
    ``scope`` (the signed-in user by default); history sent by the client is not trusted. When the
    client leaves, the run stops and what it produced so far is saved. A run that fails is not.

    ``usage_limits`` counts the whole conversation; by default each message may cause up to 50
    model requests. ``run_options`` (``deps``, ``model``, ``instructions``, ``timeout``, ...) go to
    the agent's run.
    """
    if r.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HttpError("Chat requests must be application/json.", status_code=415)
    try:
        run_input = _Adapter.build_run_input(await r.body())
    except pydantic.ValidationError as exc:
        errors, _ = extract_pydantic_errors(exc, object)
        raise ValidationError(errors) from exc
    conversation_id = run_input.id
    if not 0 < len(conversation_id) <= MAX_ID_LENGTH or conversation_id == "new":
        raise ValidationError({"id": ["The conversation id is invalid."]})

    owner = user_scope() if scope is None else scope
    store = r.app.ai.conversations
    record = await store.read_record(conversation_id)
    if record is not None and record.scope != owner:
        raise NotFoundError()
    if usage_limits is None:
        used = 0 if record is None else record.usage.requests
        usage_limits = UsageLimits(request_limit=used + REQUESTS_PER_MESSAGE)

    adapter = _Adapter(
        agent=agent,
        run_input=run_input,
        accept=r.headers.get("accept"),
        sdk_version=_SDK_VERSION,
        conversation_store=store,
        conversation_scope=owner,
    )
    token = CancellationToken()

    async def save_interrupted(cancelled: RunCancelled) -> None:
        try:
            await _save_interrupted(adapter, cancelled, owner)
        except ConversationConflict:
            pass  # someone else continued the conversation, and theirs is the newer turn
        except Exception as exc:
            await r.app.error_reporter.report(exc, phase="ai.chat")

    chunks = adapter.encode_stream(
        adapter.run_stream(
            cancellation_token=token,
            usage_limits=usage_limits,
            on_cancel=save_interrupted,
            **run_options,
        )
    )
    return stream_response(
        _until_client_leaves(chunks, token),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            **(adapter.build_event_stream().response_headers or {}),
        },
    )


async def _until_client_leaves(
    chunks: AsyncIterator[str], token: CancellationToken
) -> AsyncGenerator[str]:
    """Pass ``chunks`` on from a task of their own, which outlives the client long enough to save.

    Karu closes a response's generator when its client leaves. Closing the run the same way would
    only abort it, so the run gets a cancellation it can finish properly.
    """
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def pump() -> None:
        try:
            async for chunk in chunks:
                queue.put_nowait(chunk)
        finally:
            queue.put_nowait(None)

    run = asyncio.create_task(pump())
    try:
        while (chunk := await queue.get()) is not None:
            yield chunk
        await run
    finally:
        if not run.done():
            token.cancel()
            try:
                await asyncio.wait({run}, timeout=SAVE_TIMEOUT)
            finally:
                run.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await run


async def _save_interrupted(adapter: _Adapter, cancelled: RunCancelled, scope: str) -> None:
    conversation, store = cancelled.conversation, adapter.conversation_store
    if conversation is None or store is None:
        return
    # Pydantic AI saves a resubmitted message this way when its run completes, but not when it is
    # cancelled, and it has no public way to ask whether the message was a resubmitted one.
    turn = adapter._resubmitted_turn
    if turn is not None:
        start = conversation.new_message_index
        added = (
            conversation.messages[start:]
            if start is not None
            else [*turn.new_turn, *cancelled.new_messages()]
        )
        conversation = replace(
            conversation, messages=[*turn.history, *added], new_message_index=None
        )
    await store.save(conversation, scope=scope)


async def messages(conversation_id: str, *, scope: str | None = None) -> list[dict[str, Any]]:
    """A saved conversation as ``UIMessage`` objects for the page, or ``[]`` when there is none.

    System prompts are left out, because they are not meant for the user.
    """
    owner = user_scope() if scope is None else scope
    store = require_app("karu.ai.messages()").ai.conversations
    conversation = await store.load(conversation_id, scope=owner)
    if conversation is None:
        return []
    return [
        message.model_dump(mode="json", by_alias=True, exclude_none=True)
        for message in VercelAIAdapter.dump_messages(
            conversation.messages, sdk_version=_SDK_VERSION
        )
        if message.role != "system"
    ]
