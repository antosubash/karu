"""Scope-backed embeddings on Pydantic AI, connected to the running App."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from contextlib import nullcontext
from typing import TYPE_CHECKING

from pydantic_ai.embeddings import Embedder, instrument_embedding_model

from karu._internal.scope import require_app
from karu.tracing.context import active_tracer

if TYPE_CHECKING:
    from pydantic_ai.embeddings import (
        EmbeddingModel,
        EmbeddingResult,
        EmbeddingSettings,
        EmbedInputType,
    )

__all__ = ["batch_embedder", "embed_documents", "embed_query", "embedder"]


async def _embed(
    inputs: str | Sequence[str],
    *,
    input_type: EmbedInputType,
    caller: str,
    model: EmbeddingModel | str | None = None,
    settings: EmbeddingSettings | None = None,
) -> EmbeddingResult:
    app = require_app(caller)
    if model is None and app.options.ai_embedding_model is None:
        await app.settings.get("ai.embedding_model")
    resolved = app.ai.embedding_model if model is None else app.ai.resolve_embedding_model(model)
    input_tuple = (inputs,) if isinstance(inputs, str) else tuple(inputs)
    requested_name = model if isinstance(model, str) else resolved.model_name
    intercepted = app.ai.intercept_embedding(
        resolved, input_tuple, input_type, model_name=requested_name
    )
    if intercepted is not None:
        resolved = intercepted

    timeout = float(await app.settings.get("ai.timeout"))
    trace_content = bool(await app.settings.get("ai.trace_content"))
    instrumentation = app.ai.instrumentation_for(trace_content)

    async def _run(target: EmbeddingModel) -> EmbeddingResult:
        runner = Embedder(target, instrument=False)
        guard = asyncio.timeout(timeout) if timeout > 0 else nullcontext()
        async with guard:
            return await runner.embed(inputs, input_type=input_type, settings=settings)

    if instrumentation is not None:
        return await _run(instrument_embedding_model(resolved, instrumentation))

    attrs = {"karu.ai.model": resolved.model_name, "karu.ai.input_type": input_type}
    async with active_tracer().start_span("ai.embed", attrs) as span:
        result = await _run(resolved)
        span.set_attribute("karu.ai.input_tokens", result.usage.input_tokens)
        return result


async def embed_documents(
    documents: str | Sequence[str],
    *,
    model: EmbeddingModel | str | None = None,
    settings: EmbeddingSettings | None = None,
) -> EmbeddingResult:
    """Embed one or more documents using the App's embedding model (or ``model``)."""
    return await _embed(
        documents,
        input_type="document",
        caller="ai.embed_documents()",
        model=model,
        settings=settings,
    )


async def embed_query(
    query: str | Sequence[str],
    *,
    model: EmbeddingModel | str | None = None,
    settings: EmbeddingSettings | None = None,
) -> EmbeddingResult:
    """Embed one or more search queries using the App's embedding model (or ``model``)."""
    return await _embed(
        query,
        input_type="query",
        caller="ai.embed_query()",
        model=model,
        settings=settings,
    )


def embedder(
    *,
    model: EmbeddingModel | str | None = None,
    settings: EmbeddingSettings | None = None,
    input_type: EmbedInputType = "query",
) -> Callable[[str], Awaitable[Sequence[float]]]:
    """Return an async ``str -> Sequence[float]`` callback for ``PgVectorSearchEngine``."""

    async def _call(text: str) -> Sequence[float]:
        result = await _embed(
            text,
            input_type=input_type,
            caller="ai.embedder()",
            model=model,
            settings=settings,
        )
        return result.embeddings[0]

    return _call


def batch_embedder(
    *,
    model: EmbeddingModel | str | None = None,
    settings: EmbeddingSettings | None = None,
    input_type: EmbedInputType = "document",
) -> Callable[[Sequence[str]], Awaitable[Sequence[Sequence[float]]]]:
    """Return an async ``Sequence[str] -> Sequence[Sequence[float]]`` batch callback."""

    async def _call(texts: Sequence[str]) -> Sequence[Sequence[float]]:
        if not texts:
            return ()
        result = await _embed(
            texts,
            input_type=input_type,
            caller="ai.batch_embedder()",
            model=model,
            settings=settings,
        )
        return result.embeddings

    return _call
