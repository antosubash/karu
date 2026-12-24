"""Tables and migration for ``DatabaseConversationStore``."""

from __future__ import annotations

from typing import Any

__all__ = ["conversations_migration", "create_conversation_tables"]


async def create_conversation_tables(
    schema: Any,
    *,
    conversations_table: str = "ai_conversations",
    messages_table: str = "ai_messages",
) -> None:
    """Create the ``ai_conversations`` and ``ai_messages`` tables."""
    from karu.db.dialect import validate_identifier

    conversations = validate_identifier(conversations_table)
    messages = validate_identifier(messages_table)

    if not await schema.has_table(conversations):

        def _conversations_bp(bp: Any) -> None:
            bp.string("id", 191).primary()
            bp.string("scope", 191).nullable()
            bp.string("family", 64)
            bp.string("revision", 64)
            bp.text("title").nullable()
            bp.text("metadata_json").nullable()
            bp.text("record_json")
            bp.timestamp_tz("updated_at")
            bp.index(("scope", "updated_at"), name=f"{conversations}_scope_idx")
            bp.index(("updated_at",), name=f"{conversations}_updated_idx")
            bp.index(("family",), name=f"{conversations}_family_idx")

        await schema.create(conversations, _conversations_bp)

    if not await schema.has_table(messages):

        def _messages_bp(bp: Any) -> None:
            bp.string("id", 64).primary()
            bp.string("parent_id", 64).nullable()
            bp.string("family", 64)
            bp.text("message_json")
            bp.index(("family",), name=f"{messages}_family_idx")

        await schema.create(messages, _messages_bp)


def conversations_migration(
    *,
    name: str = "0000_create_ai_conversation_tables",
    conversations_table: str = "ai_conversations",
    messages_table: str = "ai_messages",
) -> Any:
    """Return a forward-only ``Migration`` creating the saved conversation tables."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    conversations = validate_identifier(conversations_table)
    messages = validate_identifier(messages_table)

    async def _up(schema: Any) -> None:
        await create_conversation_tables(
            schema, conversations_table=conversations, messages_table=messages
        )

    return Migration(name=name, up=_up)
