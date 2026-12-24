"""Conversations of the chat page."""

from __future__ import annotations

import uuid

from karu.web import Request, Response, redirect


async def store(request: Request) -> Response:
    """Start a new conversation and keep the old one in the database until it is pruned."""
    request.session.put("chat_id", uuid.uuid4().hex)
    return redirect("/chat", status=303)
