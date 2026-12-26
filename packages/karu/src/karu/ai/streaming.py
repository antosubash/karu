"""Stream an agent's answer to the browser and save the conversation around it."""

from __future__ import annotations

import asyncio
import contextlib
import re
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from dataclasses import replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import pydantic
from pydantic_ai import (
    CancellationToken,
    DeferredToolResults,
    RunCancelled,
    ToolDenied,
    UsageLimits,
)
from pydantic_ai.conversation import Conversation
from pydantic_ai.conversation_store import ConversationConflict, ConversationStore
from pydantic_ai.exceptions import (
    ContentFilterError,
    ModelAPIError,
    ModelHTTPError,
    ModelRequestTimeout,
    UnexpectedModelBehavior,
    UserError,
)
from pydantic_ai.messages import (
    BinaryContent,
    FileUrl,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryFeedbackPart,
    TextContent,
    ToolCallPart,
    ToolReturnPart,
    repair_messages,
)
from pydantic_ai.ui.vercel_ai import VercelAIAdapter, VercelAIEventStream
from pydantic_ai.ui.vercel_ai.response_types import BaseChunk, ErrorChunk

from karu import dates as karu_dates
from karu._internal.errors import HttpError, NotFoundError, UnauthorizedError, ValidationError
from karu._internal.json import encode_json_str
from karu._internal.scope import require_app
from karu.i18n._translate import tr
from karu.validation._format import extract_pydantic_errors
from karu.web._json_size import check_json_values
from karu.web.form import report_request_error
from karu.web.sse import SSE_HEADERS
from karu.web.sse import stream as stream_response

if TYPE_CHECKING:
    from pydantic_ai import Agent

    from karu.web.request import Request
    from karu.web.response import Response

__all__ = ["chat", "messages", "user_scope"]

#: Requests to the model that one chat message may cause, tool calls included.
REQUESTS_PER_MESSAGE = 50
#: Characters of text that one chat message may hold, unless ``max_message_length`` says otherwise.
MAX_MESSAGE_LENGTH = 32_000
#: How long an interrupted run may take to stop and save after the client has gone.
SAVE_TIMEOUT = 10.0
_CONVERSATION_ID = re.compile(r"[A-Za-z0-9_.:-]{1,191}")
_SDK_VERSION = 6
_REMOTE_SCHEMES = frozenset({"http", "https"})
#: Every limit that adds up over a run, and the usage it is checked against.
_LIMITED_USAGE = MappingProxyType(
    {
        "request_limit": "requests",
        "tool_calls_limit": "tool_calls",
        "input_tokens_limit": "input_tokens",
        "output_tokens_limit": "output_tokens",
        "total_tokens_limit": "total_tokens",
        "cost_limit": "cost",
    }
)


def user_scope() -> str:
    """The owner of the current user's conversations; ``UnauthorizedError`` for a guest.

    It holds the user's id, not the class. An app with several user classes has to pass a ``scope=``
    of its own that has the class in it.
    """
    from karu.auth.via import id as auth_id

    user_id = auth_id()
    if user_id is None:
        raise UnauthorizedError()
    return f"user:{user_id}"


def _is_outdated_request(error: Exception) -> bool:
    """Whether the client continued a conversation that is no longer the stored one."""
    if isinstance(error, ConversationConflict) or isinstance(error.__cause__, ConversationConflict):
        return True
    # Requests refused before the run have no error type of their own, but all of them tell the
    # client to reload "from the server".
    return isinstance(error, UserError) and "from the server" in str(error)


async def _added_parts(
    adapter: _Adapter, store: ConversationStore, conversation_id: str, scope: str
) -> list[Any]:
    """The parts of messages the request adds to the stored conversation.

    Pydantic AI takes from the client everything after the last answer it repeats, however many
    messages that is split into.
    """
    history = adapter.messages
    last_answer = max(
        (i for i, message in enumerate(history) if isinstance(message, ModelResponse)), default=-1
    )
    parts = [part for message in history[last_answer + 1 :] for part in message.parts]
    # A client that repeats its history also repeats tool results. They are dropped unless the
    # stored conversation still waits for that very call.
    waiting: set[str] = set()
    if any(isinstance(part, ToolReturnPart) for part in parts):
        stored = await store.load(conversation_id, scope=scope)
        if stored is not None:
            waiting = _unanswered_calls(stored.messages)
            # A call that waits for approval takes no result from the client.
            if (deferred_calls := stored.deferred_tool_requests) is not None:
                waiting &= {call.tool_call_id for call in deferred_calls.calls}
    return [
        part
        for part in parts
        if not isinstance(part, ToolReturnPart) or part.tool_call_id in waiting
    ]


def _has_remote_file(content: Any) -> bool:
    """Whether ``content``, of a message or a tool result, has a file given by its address."""
    if isinstance(content, FileUrl):
        # Pydantic AI drops what it can't read inline, so such a file is never fetched.
        return content.url[:5].lower() != "data:"
    if isinstance(content, dict):
        return any(map(_has_remote_file, content.values()))
    return isinstance(content, list | tuple) and any(map(_has_remote_file, content))


def _message_length(adapter: _Adapter, parts: Sequence[Any]) -> int:
    """Characters of text in ``parts`` and in the reasons the request gives for denying a tool.

    Images and other binary files don't count; the request body limit bounds them.
    """
    length = 0
    for part in parts:
        content = getattr(part, "content", None)
        items = content if isinstance(content, list | tuple) else [content]
        length += sum(map(_text_length, items))
    # Conflicting answers to one approval are reported by the run, inside the stream.
    with contextlib.suppress(UserError):
        deferred = adapter.deferred_tool_results
        for approval in deferred.approvals.values() if deferred is not None else ():
            if isinstance(approval, ToolDenied):
                length += len(approval.message)
    return length


def _unanswered_calls(history: Sequence[ModelMessage]) -> set[str]:
    """The ids of the last answer's tool calls that have no result yet."""
    calls: set[str] = set()
    for message in history:
        if isinstance(message, ModelResponse):
            calls = {part.tool_call_id for part in message.parts if isinstance(part, ToolCallPart)}
        else:
            calls -= {
                part.tool_call_id for part in message.parts if isinstance(part, ToolReturnPart)
            }
    return calls


def _text_length(item: Any) -> int:
    if isinstance(item, str):
        return len(item)
    if isinstance(item, TextContent):
        return len(item.content)
    if isinstance(item, BinaryContent):
        # Pydantic AI puts these types into the prompt as text.
        media = item.media_type.partition(";")[0].strip().lower()
        textual = media.startswith("text/") or media.endswith(("json", "xml", "yaml", "toml"))
        return len(item.data.decode(errors="replace")) if textual else 0
    # Tool results and retry feedback can be any JSON; an image's address costs next to nothing.
    return len(encode_json_str(item)) if isinstance(item, dict | list) else 0


def _debug_text(error: Exception) -> str | None:
    """What debug mode shows instead of ``error``, when that would quote the model provider."""
    if isinstance(error, ExceptionGroup):  # FallbackModel: every model failed
        return next(filter(None, map(_debug_text, error.exceptions)), None)
    # Only Karu's own timeout is sure to hold none of the provider's words: some providers put
    # them in the message of a connection error, or send no body with them.
    quotes = (isinstance(error, ModelAPIError) and not isinstance(error, ModelRequestTimeout)) or (
        isinstance(error, UnexpectedModelBehavior) and error.body is not None
    )
    if not quotes:
        return None
    status = f" (status {error.status_code})" if isinstance(error, ModelHTTPError) else ""
    return f"{type(error).__name__}{status} from the model provider. The log has the details."


class _EventStream(VercelAIEventStream[Any, Any]):
    """Report failures to the app, and tell the client only what is safe to show."""

    adapter: _Adapter | None = None

    async def on_error(self, error: Exception) -> AsyncIterator[BaseChunk]:
        app = require_app("karu.ai.chat()")
        refused = isinstance(error, ContentFilterError)
        if refused:
            # The library only ends the stream here, which looks like an answer that was saved.
            yield ErrorChunk(error_text=tr("The model declined to answer this message."))
        outdated = _is_outdated_request(error)
        if not refused and not outdated:
            await report_request_error(app, error, {"phase": "ai.chat"})
        async for chunk in super().on_error(error):
            if isinstance(chunk, ErrorChunk):
                if outdated:
                    text = tr("This conversation is out of date. Reload it and try again.")
                elif self.adapter is not None and self.adapter.approvals_used:
                    text = tr(
                        "Something went wrong after the approval. Reload to see what was done."
                    )
                elif not app.config.app.debug:
                    text = tr("Something went wrong while answering. Please try again.")
                else:
                    text = _debug_text(error) or chunk.error_text
                chunk = ErrorChunk(error_text=text)
            yield chunk


if not hasattr(VercelAIAdapter, "_load_conversation"):
    # Without the hook that _Adapter overrides, one approval could run a tool more than once.
    raise ImportError(
        "This version of pydantic-ai doesn't work with karu.ai yet. Use an older one."
    )


class _Adapter(VercelAIAdapter[Any, Any]):
    #: Whether this run used up an approval, so that sending the request again can't work.
    approvals_used = False

    def build_event_stream(self) -> _EventStream:
        stream = _EventStream(
            self.run_input,
            accept=self.accept,
            sdk_version=self.sdk_version,
            server_message_id=self.server_message_id,
            manage_system_prompt=self.manage_system_prompt,
        )
        stream.adapter = self
        return stream

    async def _load_conversation(
        self, conversation_id: str | None, deferred_tool_results: DeferredToolResults | None
    ) -> Conversation | None:
        # Pydantic AI has no public hook between checking the approvals and running the tools.
        conversation = await super()._load_conversation(conversation_id, deferred_tool_results)
        store, results = self.conversation_store, deferred_tool_results
        if conversation is None or store is None or results is None:
            return conversation
        if any(
            answer and not isinstance(answer, ToolDenied) for answer in results.approvals.values()
        ):
            # Pydantic AI refuses this too, but only after the approvals would be used up.
            if _unanswered_calls(conversation.messages) - {*results.approvals, *results.calls}:
                raise UserError("Every tool call that waits for an answer needs one.")
            conversation.revision = await _claim_approvals(store, conversation)
            self.approvals_used = True
        return conversation


async def _claim_approvals(store: ConversationStore, conversation: Conversation) -> str:
    """Store that ``conversation`` waits for no approval any more, and return its new revision.

    Of several processes that get the same approval, only one can do this, and the others raise
    ``ConversationConflict`` before their tools run. It is never undone: when the run doesn't
    finish, nobody knows what its tools did, so the approval doesn't count for another run.
    """
    conversation_id = conversation.conversation_id
    record = await store.read_record(conversation_id)
    if record is None or record.revision != conversation.revision:
        raise ConversationConflict(conversation_id)
    claimed = replace(
        record,
        deferred_tool_requests=None,
        revision=str(uuid.uuid4()),
        updated_at=karu_dates.now(),
    )
    await store.write_record(claimed, expected_revision=record.revision)
    return claimed.revision


async def chat(
    request: Request,
    agent: Agent[Any, Any],
    *,
    scope: str | None = None,
    usage_limits: UsageLimits | None = None,
    max_message_length: int | None = MAX_MESSAGE_LENGTH,
    allow_remote_files: bool = False,
    **run_options: Any,
) -> Response:
    """Answer a chat message, streaming in the format of the Vercel AI SDK's ``useChat``.

    The conversation named by the request's ``id`` is loaded and saved on the server for its owner,
    ``scope`` (the signed-in user by default); history sent by the client is not trusted. When the
    client leaves, the run stops and what it produced so far is saved. A run that fails is not.

    A message holding more than ``max_message_length`` characters of text is refused with a 422
    and neither sent to the model nor saved; ``None`` accepts any length. So is a message with a
    file given by its address instead of its content, unless ``allow_remote_files`` is true. The
    content of such a file doesn't count towards the length.

    ``usage_limits`` applies to each message on its own; the default is 50 model requests.
    ``run_options`` (``deps``, ``model``, ``instructions``, ``timeout``, ...) go to
    the agent's run.
    """
    if request.content_type != "application/json":
        raise HttpError("Chat requests must be application/json.", status_code=415)
    body = await request.body()
    check_json_values(body, request.limits.max_values)
    try:
        run_input = _Adapter.build_run_input(body)
    except pydantic.ValidationError as exc:
        errors, _ = extract_pydantic_errors(exc, object)
        raise ValidationError(errors) from exc
    conversation_id = run_input.id
    if not _CONVERSATION_ID.fullmatch(conversation_id) or conversation_id == "new":
        raise ValidationError({"id": [tr("The conversation id is invalid.")]})

    owner = user_scope() if scope is None else scope
    store = request.app.ai.conversations
    record = await store.read_record(conversation_id)
    if record is not None and record.scope != owner:
        raise NotFoundError()
    if record is None and not any(message.role == "user" for message in run_input.messages):
        raise ValidationError({"messages": [tr("A new conversation needs a message.")]})

    adapter = _Adapter(
        agent=agent,
        run_input=run_input,
        accept=request.headers.get("accept"),
        sdk_version=_SDK_VERSION,
        conversation_store=store,
        conversation_scope=owner,
        # Checked below too, for a clear answer. This also covers a tool result whose call only
        # starts to wait for it after that check.
        allowed_file_url_schemes=_REMOTE_SCHEMES if allow_remote_files else frozenset(),
    )
    if max_message_length is not None or not allow_remote_files:
        try:
            _ = adapter.messages  # parsed once, and kept for the run
        except ValueError as exc:  # such as a data URL that can't be read
            raise ValidationError({"messages": [tr("The message can't be read.")]}) from exc
        parts = await _added_parts(adapter, store, conversation_id, owner)
        if not allow_remote_files and any(
            _has_remote_file(getattr(part, "content", None)) for part in parts
        ):
            remote = tr("Attach the file itself. Links to files are not accepted.")
            raise ValidationError({"messages": [remote]})
        if max_message_length is not None and _message_length(adapter, parts) > max_message_length:
            too_long = tr("The message is longer than {max} characters.", max=max_message_length)
            raise ValidationError({"messages": [too_long]})
    token = CancellationToken()

    async def save_interrupted(cancelled: RunCancelled) -> None:
        try:
            await _save_interrupted(adapter, cancelled, owner)
        except Exception as exc:
            if not token.cancelled:
                raise  # the run timed out, so the client is still there to be told
            if not isinstance(exc, ConversationConflict):
                await request.report(exc, phase="ai.chat")

    async def run() -> AsyncIterator[BaseChunk]:
        limits = usage_limits or UsageLimits(request_limit=REQUESTS_PER_MESSAGE)
        try:
            limits = await _limit_message(store, conversation_id, limits)
        except Exception as exc:
            chunks = adapter.transform_stream(_failing(exc))
        else:
            chunks = adapter.run_stream(
                cancellation_token=token,
                usage_limits=limits,
                on_cancel=save_interrupted,
                **run_options,
            )
        async for chunk in chunks:
            yield chunk

    async def run_in_turn() -> AsyncIterator[BaseChunk]:
        # A message sent while another one is answered waits, so that both are kept. This matters
        # most right after a stop, while the partial answer is still being saved. The wait is
        # part of the encoded stream, whose keepalives stop a proxy from closing it.
        async with request.app.ai.conversation_lock(conversation_id):
            if not token.cancelled:  # else the client left before its turn came
                async for chunk in run():
                    yield chunk

    return stream_response(
        _until_client_leaves(adapter.encode_stream(run_in_turn()), token),
        media_type="text/event-stream",
        headers={**SSE_HEADERS, **(adapter.build_event_stream().response_headers or {})},
    )


async def _failing(error: Exception) -> AsyncIterator[Any]:
    """The events of a run that failed before it could start."""
    raise error
    yield


async def _limit_message(
    store: ConversationStore, conversation_id: str, limits: UsageLimits
) -> UsageLimits:
    """Count ``limits`` from what the conversation used before; Pydantic AI counts all of it."""
    record = await store.read_record(conversation_id)
    if record is None:
        return limits
    raised = {
        limit: value + (getattr(record.usage, used) or 0)
        for limit, used in _LIMITED_USAGE.items()
        if (value := getattr(limits, limit)) is not None
    }
    return replace(limits, **raised)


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
    turn = getattr(adapter, "_resubmitted_turn", None)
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

    System prompts and the feedback of output validators are left out: they are for the model only.
    A tool call that has no result and waits for none any more is shown as interrupted.
    """
    owner = user_scope() if scope is None else scope
    store = require_app("karu.ai.messages()").ai.conversations
    conversation = await store.load(conversation_id, scope=owner)
    if conversation is None:
        return []
    return [
        message.model_dump(mode="json", by_alias=True, exclude_none=True)
        for message in VercelAIAdapter.dump_messages(
            _without_feedback(_close_abandoned_calls(conversation)), sdk_version=_SDK_VERSION
        )
        if message.role != "system"
    ]


def _close_abandoned_calls(conversation: Conversation) -> list[ModelMessage]:
    """The messages, with a result for each call that would else seem to wait for approval."""
    requests = conversation.deferred_tool_requests
    settled = (
        {call.tool_call_id for call in (*requests.approvals, *requests.calls)}
        if requests
        else set()
    )
    for message in conversation.messages:
        if isinstance(message, ModelRequest):
            settled |= {getattr(part, "tool_call_id", None) for part in message.parts}
    closed: list[ModelMessage] = []
    for message in conversation.messages:
        closed.append(message)
        if isinstance(message, ModelResponse):
            calls = [part for part in message.tool_calls if part.tool_call_id not in settled]
            if calls:
                closed.extend(repair_messages([replace(message, parts=calls)])[1:])
    return closed


def _without_feedback(history: Sequence[ModelMessage]) -> list[ModelMessage]:
    """``history`` without validation feedback, which would show up as something the user wrote."""
    shown: list[ModelMessage] = []
    for message in history:
        if isinstance(message, ModelRequest):
            parts = [part for part in message.parts if not isinstance(part, RetryFeedbackPart)]
            if message.parts and not parts:
                continue
            message = replace(message, parts=parts)
        shown.append(message)
    return shown
