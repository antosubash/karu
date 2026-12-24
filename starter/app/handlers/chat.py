"""Chat page handlers: one saved conversation at a time for each browser session."""

from __future__ import annotations

import uuid

from app.agents.assistant import assistant
from karu import ai, inertia
from karu.web import Request, Response, redirect


def _conversation(r: Request) -> tuple[str, str]:
    """The session's conversation id and the scope that makes it readable to this visitor only."""
    owner = r.session.get("chat_owner")
    if owner is None:
        owner = uuid.uuid4().hex
        r.session.put("chat_owner", owner)
    chat_id = r.session.get("chat_id")
    if chat_id is None:
        chat_id = uuid.uuid4().hex
        r.session.put("chat_id", chat_id)
    return chat_id, f"guest:{owner}"


async def index(r: Request) -> Response:
    """Render the chat page with the conversation saved so far."""
    chat_id, scope = _conversation(r)
    return await inertia.render(
        "Chat",
        {
            "chat_id": chat_id,
            "messages": await ai.messages(chat_id, scope=scope),
            "configured": r.app.ai.configured,
            "csrf_token": r.session.token(),
        },
        r=r,
    )


async def store(r: Request) -> Response:
    """Stream the assistant's answer; the conversation is saved when it ends or is stopped."""
    _, scope = _conversation(r)
    return await ai.chat(r, assistant, scope=scope)


async def reset(r: Request) -> Response:
    """Start a new conversation and keep the old one in the database until it is pruned."""
    r.session.put("chat_id", uuid.uuid4().hex)
    return redirect("/chat", status=303)
