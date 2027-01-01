"""Per-App AI state: the default model, the conversation store and tracing settings."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from karu._internal.callables import resolve_option_or_factory
from karu.ai._support import AIError, require_ai_extra

if TYPE_CHECKING:
    from pydantic_ai import RunContext
    from pydantic_ai.conversation_store import ConversationStore
    from pydantic_ai.embeddings import EmbeddingModel, EmbedInputType
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models import Model
    from pydantic_ai.models.instrumented import InstrumentationSettings

__all__ = ["AIManager"]

_logger = logging.getLogger("karu.ai")


class AIManager:
    """What agents carrying the ``ai.Karu()`` capability take from the running App (``app.ai``)."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._default: Model | str | None = None
        self._models: dict[str, Model] = {}
        self._default_embedding: EmbeddingModel | str | None = None
        self._embedding_models: dict[str, EmbeddingModel] = {}
        self._conversations: ConversationStore | None = None
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    def intercept(self, ctx: RunContext[Any], messages: Sequence[ModelMessage]) -> Model | None:
        """Called before each model request; the test fake records it and returns its model."""
        del ctx, messages
        return None

    def intercept_embedding(
        self,
        model: EmbeddingModel,
        inputs: Sequence[str],
        input_type: EmbedInputType,
        *,
        model_name: str | None = None,
    ) -> EmbeddingModel | None:
        """Called before each embedding request; the test fake records it and returns its model."""
        del model, inputs, input_type, model_name
        return None

    def _default_model(self) -> Model | str:
        """``Options.ai_model`` or runtime setting ``ai.model``; empty when neither names one."""
        option = self._app.options.ai_model
        if option is not None:
            if self._default is None:
                self._default = resolve_option_or_factory(option, self._app)
            return self._default or ""
        return str(self._app.settings.cached("ai.model")).strip()

    def _default_embedding_model(self) -> EmbeddingModel | str:
        """``Options.ai_embedding_model`` or runtime setting ``ai.embedding_model``."""
        option = self._app.options.ai_embedding_model
        if option is not None:
            if self._default_embedding is None:
                self._default_embedding = resolve_option_or_factory(option, self._app)
            return self._default_embedding or ""
        return str(self._app.settings.cached("ai.embedding_model")).strip()

    @property
    def configured(self) -> bool:
        """Whether the app has a default model, so a page can say so before anyone asks."""
        return bool(self._default_model())

    @property
    def embedding_configured(self) -> bool:
        """Whether the app has a default embedding model configured."""
        return bool(self._default_embedding_model())

    @property
    def model(self) -> Model:
        """The app's default model, from ``Options.ai_model`` or ``ai.model`` setting."""
        default = self._default_model()
        if not default:
            raise AIError(
                "No AI model is configured. Set the `ai.model` runtime setting (for example "
                "`anthropic:claude-sonnet-5-6`) or Options.ai_model; in tests use "
                "`client.fake_ai()`."
            )
        return self.resolve_model(default)

    @property
    def embedding_model(self) -> EmbeddingModel:
        """The app's default embedding model, from ``Options.ai_embedding_model`` or setting."""
        default = self._default_embedding_model()
        if not default:
            raise AIError(
                "No AI embedding model is configured. Set the `ai.embedding_model` runtime "
                "setting (for example `openai:text-embedding-3-small`) or "
                "Options.ai_embedding_model; in tests use `client.fake_ai()`."
            )
        return self.resolve_embedding_model(default)

    def select_model(self, own: Model | None) -> Model:
        """The model for an agent: the one it names itself, or else the app's default."""
        return self.model if own is None else own

    def resolve_model(self, model: Model | str) -> Model:
        """Return ``model``, building and caching it when it is a ``provider:model`` name."""
        if not isinstance(model, str):
            return model
        if model not in self._models:
            from karu.ai.providers import build_model

            self._models[model] = build_model(model, self._app.env)
        return self._models[model]

    def resolve_embedding_model(self, model: EmbeddingModel | str) -> EmbeddingModel:
        """Return ``model``, building and caching it when it is a ``provider:model`` name."""
        if not isinstance(model, str):
            return model
        if model not in self._embedding_models:
            from karu.ai.providers import build_embedding_model

            self._embedding_models[model] = build_embedding_model(model, self._app.env)
        return self._embedding_models[model]

    @property
    def conversations(self) -> ConversationStore:
        """The store holding saved conversations (``Options.ai_conversation_store``)."""
        if self._conversations is None:
            self._conversations = self._build_conversations()
        return self._conversations

    def _build_conversations(self) -> ConversationStore:
        require_ai_extra()
        option = self._app.options.ai_conversation_store
        if option is not None:
            return resolve_option_or_factory(option, self._app)
        if self._app.config.ai.conversation_store == "memory":
            from pydantic_ai.conversation_store import InMemoryConversationStore

            return InMemoryConversationStore()
        from karu.ai.store import DatabaseConversationStore

        return DatabaseConversationStore(self._app)

    def conversation_lock(self, conversation_id: str) -> asyncio.Lock:
        """The lock that lets one answer at a time be written to a conversation."""
        return self._locks.setdefault(conversation_id, asyncio.Lock())

    def instrumentation_for(self, include_content: bool) -> InstrumentationSettings | None:
        """Build Pydantic AI tracing settings for ``include_content`` when OTel is enabled."""
        tracer = self._app.tracer
        scrubbed_fn = getattr(tracer, "scrubbed_provider", None)
        provider = scrubbed_fn() if callable(scrubbed_fn) else getattr(tracer, "provider", None)
        if provider is None:
            return None
        from pydantic_ai.models.instrumented import InstrumentationSettings

        return InstrumentationSettings(
            tracer_provider=provider,
            include_content=include_content,
            include_binary_content=False,
        )

    @property
    def instrumentation(self) -> InstrumentationSettings | None:
        """Pydantic AI's tracing settings bound to this App's tracer, when that is OpenTelemetry."""
        return self.instrumentation_for(bool(self._app.settings.cached("ai.trace_content")))

    async def prune(self, *, older_than: timedelta) -> int:
        """Delete conversations not saved for longer than ``older_than`` and return how many."""
        if older_than < timedelta(0):
            raise ValueError("older_than must not be negative.")
        store = self.conversations
        from pydantic_ai.conversation_store import ConversationConflict

        before: datetime = self._app.clock.now() - older_than
        deleted = 0
        for conversation_id, revision in await _revisions_before(store, before):
            try:
                await store.delete_record(conversation_id, expected_revision=revision)
            except ConversationConflict:
                continue  # saved again in the meantime, so it is no longer old
            deleted += 1
        return deleted

    async def close(self) -> None:
        """Close the HTTP clients of the models this manager built."""
        models, self._models, self._default = self._models, {}, None
        for model in models.values():
            # Entering counts as a use; leaving the last use closes the provider's client.
            try:
                async with model:
                    pass
            except Exception:
                _logger.exception("Error closing the AI model %s.", model.model_name)

        emb_models, self._embedding_models, self._default_embedding = (
            self._embedding_models,
            {},
            None,
        )
        for emb_model in emb_models.values():
            await _close_embedding_model(emb_model)


async def _close_embedding_model(model: EmbeddingModel) -> None:
    """Close any async client owned by an embedding model built by this manager."""
    from contextlib import AbstractAsyncContextManager

    try:
        if isinstance(model, AbstractAsyncContextManager):
            async with model:
                return
        provider = getattr(model, "_provider", None)
        if isinstance(provider, AbstractAsyncContextManager):
            async with provider:
                return
        client = getattr(provider, "client", None) if provider is not None else None
        aclose = getattr(client, "aclose", None)
        if callable(aclose):
            await aclose()
    except Exception:
        _logger.exception("Error closing the AI embedding model %s.", model.model_name)


async def _revisions_before(store: ConversationStore, before: datetime) -> list[tuple[str, str]]:
    # Karu's own store looks them up in the database; any other store may offer the same method.
    look_up = getattr(store, "revisions_before", None)
    if look_up is not None:
        return await look_up(before)
    records = await store.read_records()
    return [(r.conversation_id, r.revision) for r in records if r.updated_at < before]
