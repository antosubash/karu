"""Chat page handlers: one saved conversation at a time for each browser session."""

from __future__ import annotations

import uuid

from app.agents.assistant import assistant
from karu import ai, inertia
from karu.web import Request, Response


def _conversation(request: Request) -> tuple[str, str]:
    """The session's conversation id and the scope that makes it readable to this visitor only."""
    owner = request.session.get("chat_owner")
    if owner is None:
        owner = uuid.uuid4().hex
        request.session.put("chat_owner", owner)
    chat_id = request.session.get("chat_id")
    if chat_id is None:
        chat_id = uuid.uuid4().hex
        request.session.put("chat_id", chat_id)
    return chat_id, f"guest:{owner}"


async def index(request: Request) -> Response:
    """Render the chat page with the conversation saved so far."""
    chat_id, scope = _conversation(request)
    return await inertia.render(
        "Chat",
        {
            "chat_id": chat_id,
            "messages": await ai.messages(chat_id, scope=scope),
            "configured": request.app.ai.configured,
            "csrf_token": request.session.token(),
        },
        request=request,
    )


async def store(request: Request) -> Response:
    """Stream the assistant's answer; the conversation is saved when it ends or is stopped."""
    _, scope = _conversation(request)
    return await ai.chat(request, assistant, scope=scope)
