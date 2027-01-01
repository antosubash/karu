"""AI agents on Pydantic AI, connected to the running App (needs the ``karu[ai]`` extra).

Agents are plain ``pydantic_ai.Agent`` objects. ``ai.Karu()`` gives them the App's model, API keys,
tracer and test fake; ``ai.chat()`` streams an answer and saves the conversation.
"""

from __future__ import annotations

import importlib
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from karu.ai._support import AIError, require_ai_extra
from karu.ai.commands import AIPruneCommand
from karu.ai.manager import AIManager
from karu.ai.store_schema import conversations_migration, create_conversation_tables

if TYPE_CHECKING:
    from karu.ai.attachments import (
        DEFAULT_MAX_ATTACHMENT_BYTES,
        DEFAULT_MAX_TEXT_CHARS,
        storage_attachment,
    )
    from karu.ai.budget import AIUsageRecorded, TokenBudget, TokenBudgetExceededError
    from karu.ai.capability import Karu
    from karu.ai.embeddings import batch_embedder, embed_documents, embed_query, embedder
    from karu.ai.store import DatabaseConversationStore
    from karu.ai.streaming import chat, messages, user_scope
    from karu.ai.workflow import (
        WorkflowAgentResult,
        WorkflowApprovalRequest,
        approval_signal_name,
        approve_tool_payload,
        run_in_workflow,
    )
    from karu.orm._ai_models import AIConversation, AIMessage

__all__ = [
    "DEFAULT_MAX_ATTACHMENT_BYTES",
    "DEFAULT_MAX_TEXT_CHARS",
    "AIConversation",
    "AIError",
    "AIManager",
    "AIMessage",
    "AIPruneCommand",
    "AIUsageRecorded",
    "DatabaseConversationStore",
    "Karu",
    "TokenBudget",
    "TokenBudgetExceededError",
    "WorkflowAgentResult",
    "WorkflowApprovalRequest",
    "approval_signal_name",
    "approve_tool_payload",
    "batch_embedder",
    "chat",
    "conversations_migration",
    "create_conversation_tables",
    "embed_documents",
    "embed_query",
    "embedder",
    "messages",
    "run_in_workflow",
    "storage_attachment",
    "user_scope",
]

# These import Pydantic AI, which the base install does not have.
_LAZY_EXPORTS = MappingProxyType(
    {
        "AIUsageRecorded": "karu.ai.budget",
        "DEFAULT_MAX_ATTACHMENT_BYTES": "karu.ai.attachments",
        "DEFAULT_MAX_TEXT_CHARS": "karu.ai.attachments",
        "DatabaseConversationStore": "karu.ai.store",
        "Karu": "karu.ai.capability",
        "TokenBudget": "karu.ai.budget",
        "TokenBudgetExceededError": "karu.ai.budget",
        "WorkflowAgentResult": "karu.ai.workflow",
        "WorkflowApprovalRequest": "karu.ai.workflow",
        "approval_signal_name": "karu.ai.workflow",
        "approve_tool_payload": "karu.ai.workflow",
        "batch_embedder": "karu.ai.embeddings",
        "chat": "karu.ai.streaming",
        "embed_documents": "karu.ai.embeddings",
        "embed_query": "karu.ai.embeddings",
        "embedder": "karu.ai.embeddings",
        "messages": "karu.ai.streaming",
        "run_in_workflow": "karu.ai.workflow",
        "storage_attachment": "karu.ai.attachments",
        "user_scope": "karu.ai.streaming",
    }
)

# These only need SQLAlchemy (karu[db]), not pydantic-ai-slim.
_ORM_LAZY_EXPORTS = MappingProxyType(
    {
        "AIConversation": "karu.orm._ai_models",
        "AIMessage": "karu.orm._ai_models",
    }
)


# Hidden from type checkers, which would read any name as ``Any``.
if not TYPE_CHECKING:

    def __getattr__(name: str) -> Any:
        orm_module = _ORM_LAZY_EXPORTS.get(name)
        if orm_module is not None:
            return getattr(importlib.import_module(orm_module), name)
        module_name = _LAZY_EXPORTS.get(name)
        if module_name is None:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        require_ai_extra()
        return getattr(importlib.import_module(module_name), name)
