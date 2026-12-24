"""Per-App AI state: the default model, the conversation store and tracing settings."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from karu.ai._support import AIError, require_ai_extra

if TYPE_CHECKING:
    from pydantic_ai import RunContext
    from pydantic_ai.conversation_store import ConversationStore
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models import Model
    from pydantic_ai.models.instrumented import InstrumentationSettings

__all__ = ["AIManager"]


class AIManager:
    """What agents carrying the ``ai.Karu()`` capability take from the running App (``app.ai``)."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._default: Model | str | None = None
        self._models: dict[str, Model] = {}
        self._conversations: ConversationStore | None = None

    @property
    def override(self) -> Model | None:
        """The model that serves every agent instead of its own; only the test fake sets it."""
        return None

    def intercept(self, ctx: RunContext[Any], messages: Sequence[ModelMessage]) -> Model | None:
        """Called before each model request; the test fake records it and returns its model."""
        del ctx, messages
        return None

    @property
    def configured(self) -> bool:
        """Whether the app has a default model, so a page can say so before anyone asks."""
        if self.override is not None or self._app.options.ai_model is not None:
            return True
        return bool(self._app.config.ai.model.strip())

    @property
    def model(self) -> Model:
        """The app's default model, from ``Options.ai_model`` or ``AI_MODEL``."""
        from karu._boot_v020 import resolve_option_or_factory

        if self.override is not None:
            return self.override
        if self._default is None:
            option = self._app.options.ai_model
            configured = self._app.config.ai.model.strip()
            self._default = (
                configured if option is None else resolve_option_or_factory(option, self._app)
            )
        if not self._default:
            raise AIError(
                "No AI model is configured. Set AI_MODEL (for example "
                "`anthropic:claude-sonnet-5-6`) or Options.ai_model; in tests use "
                "`client.fake_ai()`."
            )
        return self.resolve_model(self._default)

    def resolve_model(self, model: Model | str) -> Model:
        """Return ``model``, building and caching it when it is a ``provider:model`` name."""
        if self.override is not None:
            return self.override
        if not isinstance(model, str):
            return model
        if model not in self._models:
            from karu.ai.providers import build_model

            self._models[model] = build_model(model, self._app.env)
        return self._models[model]

    @property
    def conversations(self) -> ConversationStore:
        """The store holding saved conversations (``Options.ai_conversations``)."""
        if self._conversations is None:
            self._conversations = self._build_conversations()
        return self._conversations

    def _build_conversations(self) -> ConversationStore:
        from karu._boot_v020 import resolve_option_or_factory

        require_ai_extra()
        option = self._app.options.ai_conversations
        if option is not None:
            return resolve_option_or_factory(option, self._app)
        if self._app.config.ai.conversations.strip().lower() == "memory":
            from pydantic_ai.conversation_store import InMemoryConversationStore

            return InMemoryConversationStore()
        from karu.ai.store import DatabaseConversationStore

        return DatabaseConversationStore(self._app)

    @property
    def instrumentation(self) -> InstrumentationSettings | None:
        """Pydantic AI's tracing settings bound to this App's tracer, when that is OpenTelemetry."""
        provider = getattr(self._app.tracer, "provider", None)
        if provider is None:
            return None
        from pydantic_ai.models.instrumented import InstrumentationSettings

        return InstrumentationSettings(
            tracer_provider=provider,
            include_content=self._app.config.ai.trace_content,
            include_binary_content=False,
        )

    async def prune(self, *, older_than: timedelta) -> int:
        """Delete conversations not saved for longer than ``older_than`` and return how many."""
        if older_than < timedelta(0):
            raise ValueError("older_than must not be negative.")
        from pydantic_ai.conversation_store import ConversationConflict

        store = self.conversations
        before: datetime = self._app.clock.now() - older_than
        deleted = 0
        for record in await _records_before(store, before):
            try:
                await store.delete_record(record[0], expected_revision=record[1])
            except ConversationConflict:
                continue  # saved again in the meantime, so it is no longer old
            deleted += 1
        return deleted

    async def close(self) -> None:
        """Close the HTTP clients of the models this manager built."""
        models, self._models, self._default = self._models, {}, None
        for model in models.values():
            # Entering counts as a use; leaving the last use closes the provider's client.
            async with model:
                pass


async def _records_before(store: ConversationStore, before: datetime) -> list[tuple[str, str]]:
    from karu.ai.store import DatabaseConversationStore

    if isinstance(store, DatabaseConversationStore):
        return await store.revisions_before(before)
    records = await store.read_records()
    return [(r.conversation_id, r.revision) for r in records if r.updated_at < before]
