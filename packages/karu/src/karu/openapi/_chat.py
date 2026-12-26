"""What ``karu.ai.chat()`` reads, for the document. It doesn't import Pydantic AI."""

from __future__ import annotations

import ast
import sys
from collections.abc import Callable
from typing import Any, Literal, NotRequired, TypedDict

__all__ = ["ChatRequest", "is_chat"]


class ChatPart(TypedDict):
    """One part of a message, such as ``{"type": "text", "text": "Hello"}``."""

    type: str
    text: NotRequired[str]


class ChatMessage(TypedDict):
    id: str
    role: Literal["system", "user", "assistant"]
    parts: list[ChatPart]


class ChatRequest(TypedDict):
    """A request of the Vercel AI SDK's ``useChat``."""

    trigger: Literal["submit-message", "regenerate-message"]
    id: str
    messages: list[ChatMessage]
    messageId: NotRequired[str | None]


def is_chat(func: ast.expr, resolve: Callable[[ast.AST], Any]) -> bool:
    """Return True for a call of ``karu.ai.chat()``.

    Objects are compared by identity, because reading an attribute of an object of the app can
    run its code.
    """
    target = resolve(func)
    if target is not None:
        streaming = sys.modules.get("karu.ai.streaming")
        return streaming is not None and target is streaming.chat
    # ``ai.chat`` is only imported when it is read, which reading the source doesn't do.
    if not (isinstance(func, ast.Attribute) and func.attr == "chat"):
        return False
    ai = sys.modules.get("karu.ai")
    return ai is not None and resolve(func.value) is ai
