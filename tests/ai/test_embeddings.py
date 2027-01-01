"""Scope-backed embeddings (``karu.ai``), boot validation, tracing, and ``AIFake``."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai.embeddings import (
    EmbeddingModel,
    EmbeddingResult,
    EmbeddingSettings,
    EmbedInputType,
    TestEmbeddingModel,
)
from pydantic_ai.usage import RequestUsage

from karu import App, Options, StartupError, ai, settings
from karu.ai.providers import check_embedding_model_name
from karu.config.env import read_testing_env
from karu.testing import RecordingTracer, TestClient, fake_ai
from karu.tracing.otel import OTelTracer


def _app(env: dict[str, str] | None = None, **options: Any) -> App:
    return App(Options(env=read_testing_env(env or {}), **options))


class _SlowEmbeddingModel(EmbeddingModel):
    @property
    def model_name(self) -> str:
        return "slow-embed"

    @property
    def system(self) -> str:
        return "test"

    async def embed(
        self,
        inputs: str | Sequence[str],
        *,
        input_type: EmbedInputType,
        settings: EmbeddingSettings | None = None,
    ) -> EmbeddingResult:
        del inputs, input_type, settings
        await asyncio.sleep(5.0)
        raise AssertionError("unreachable")


class _ClosableEmbeddingModel(EmbeddingModel):
    def __init__(self, provider: Any = None) -> None:
        self.closed = False
        self._provider: Any = self if provider is None else provider

    @property
    def client(self) -> _ClosableEmbeddingModel:
        return self

    async def aclose(self) -> None:
        self.closed = True

    @property
    def model_name(self) -> str:
        return "closable-embed"

    @property
    def system(self) -> str:
        return "test"

    async def embed(
        self,
        inputs: str | Sequence[str],
        *,
        input_type: EmbedInputType,
        settings: EmbeddingSettings | None = None,
    ) -> EmbeddingResult:
        prepared, _ = self.prepare_embed(inputs, settings)
        return EmbeddingResult(
            embeddings=[[0.5, 0.5] for _ in prepared],
            inputs=prepared,
            input_type=input_type,
            model_name=self.model_name,
            provider_name=self.system,
            usage=RequestUsage(input_tokens=len(prepared)),
        )


async def test_embed_documents_and_query_with_configured_model() -> None:
    app = _app(ai_embedding_model=TestEmbeddingModel(dimensions=4))
    async with TestClient(app) as client:
        assert app.ai.embedding_configured is True
        async with client.scope():
            doc_res = await ai.embed_documents(["hello", "world"])
            q_res = await ai.embed_query("hello")
        assert len(doc_res.embeddings) == 2
        assert doc_res.input_type == "document"
        assert len(doc_res.embeddings[0]) == 4
        assert q_res.input_type == "query"
        assert len(q_res.embeddings) == 1
        assert len(q_res.embeddings[0]) == 4


async def test_embed_uses_runtime_setting() -> None:
    app = _app()
    async with TestClient(app) as client:
        assert app.ai.embedding_configured is False
        async with client.scope():
            with pytest.raises(ai.AIError, match="No AI embedding model is configured"):
                await ai.embed_query("hello")
            await settings.set("ai.embedding_model", "test")
            res = await ai.embed_query("hello")
        assert app.ai.embedding_configured is True
        assert len(res.embeddings) == 1
        assert len(res.embeddings[0]) == 8


async def test_two_apps_have_isolated_embedding_models() -> None:
    async with (
        TestClient(_app(ai_embedding_model=TestEmbeddingModel(dimensions=3))) as a,
        TestClient(_app(ai_embedding_model=lambda _: TestEmbeddingModel(dimensions=5))) as b,
    ):

        async def dims(client: TestClient) -> int:
            async with client.scope():
                res = await ai.embed_query("ping")
                return len(res.embeddings[0])

        assert await asyncio.gather(dims(a), dims(b)) == [3, 5]


async def test_embedder_callback_returns_single_vector() -> None:
    app = _app(ai_embedding_model=TestEmbeddingModel(dimensions=6))
    async with TestClient(app) as client:
        embed_q = ai.embedder()
        embed_d = ai.embedder(input_type="document")
        async with client.scope():
            v_q = await embed_q("search query")
            v_d = await embed_d("document text")
        assert len(v_q) == 6
        assert len(v_d) == 6


def test_boot_validation_rejects_bad_embedding_model_name() -> None:
    with pytest.raises(StartupError, match=r"Options\.ai_embedding_model"):
        _app(ai_embedding_model="missing-provider-prefix")
    with pytest.raises(StartupError, match="unknown provider"):
        _app(ai_embedding_model="not-a-real-provider:embed-v1")


def test_check_embedding_model_name_rejects_unsupported_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pydantic_ai.providers as pai_providers

    monkeypatch.setattr(pai_providers, "infer_provider_class", lambda name: object)
    problem = check_embedding_model_name("anthropic:claude-sonnet-5-6")
    assert problem is not None
    assert "does not support embeddings" in problem
    assert check_embedding_model_name("openai:text-embedding-3-small") is None
    assert check_embedding_model_name("sentence-transformers:all-MiniLM-L6-v2") is None


async def test_fake_ai_provides_deterministic_fail_closed_embeddings() -> None:
    app = _app()
    async with TestClient(app) as client:
        with client.fake_ai(embedding_dimensions=16) as fake:
            assert fake.embeddings == []
            fake.assert_nothing_embedded()
            async with client.scope():
                r1 = await ai.embed_documents(["alpha", "beta"])
                r2 = await ai.embed_query("alpha", model="openai:text-embedding-3-small")
            assert len(r1.embeddings) == 2
            assert len(r1.embeddings[0]) == 16
            # Deterministic: identical text produces identical unit-length vector
            assert r1.embeddings[0] == r2.embeddings[0]
            assert r1.embeddings[0] != r1.embeddings[1]
            norm = math.sqrt(sum(v * v for v in r1.embeddings[0]))
            assert math.isclose(norm, 1.0, rel_tol=1e-6)

            fake.assert_embedded("alpha", input_type="document", times=1)
            fake.assert_embedded("alpha", input_type="query", times=1)
            fake.assert_embedded("alpha", times=2)
            fake.assert_not_embedded("gamma")
            assert fake.embeddings[1].model == "openai:text-embedding-3-small"


async def test_fake_ai_scripted_and_callable_embeddings() -> None:
    app = _app()
    async with TestClient(app) as client:
        with client.fake_ai(embeddings=[[1.0, 0.0], [0.0, 1.0]]) as fake:
            async with client.scope():
                res = await ai.embed_documents(["first", "second"])
                assert res.embeddings == [[1.0, 0.0], [0.0, 1.0]]
                with pytest.raises(AssertionError, match="no embedding left"):
                    await ai.embed_query("third")
            fake.assert_embedded(times=2)

        def _custom_embed(inputs: Sequence[str], kind: str) -> list[list[float]]:
            return [[float(len(t)), 1.0 if kind == "query" else 0.0] for t in inputs]

        with fake_ai(client, embeddings=_custom_embed) as fake:
            async with client.scope():
                res = await ai.embed_query("abcd")
            assert res.embeddings == [[4.0, 1.0]]
            fake.assert_embedded(lambda rec: rec.inputs == ("abcd",) and rec.input_type == "query")

        with client.fake_ai(embeddings=TestEmbeddingModel(dimensions=4)) as fake:
            async with client.scope():
                res = await ai.embed_query("hello")
            assert res.embeddings == [[1.0, 1.0, 1.0, 1.0]]
            fake.assert_embedded("hello", times=1)


async def test_fake_ai_respects_embedding_settings_dimensions_and_clock() -> None:
    app = _app()
    async with TestClient(app) as client:
        client.travel(datetime(2026, 5, 1, 12, 0, tzinfo=UTC))
        with client.fake_ai(embedding_dimensions=8):
            async with client.scope():
                res = await ai.embed_query("hello", settings={"dimensions": 12})
                with pytest.raises(ValueError, match="positive"):
                    await ai.embed_query("hello", settings={"dimensions": 0})
        assert len(res.embeddings[0]) == 12
        assert res.timestamp.year == 2026
        assert res.timestamp.month == 5


async def test_embed_respects_ai_timeout() -> None:
    app = _app(
        ai_embedding_model=_SlowEmbeddingModel(),
        configure=lambda cfg, _: replace(cfg, ai=replace(cfg.ai, timeout=0.05)),
    )
    async with TestClient(app) as client, client.scope():
        with pytest.raises(TimeoutError):
            await ai.embed_query("slow")


async def test_embed_emits_tracing_spans() -> None:
    tracer = RecordingTracer()
    app = _app(ai_embedding_model=TestEmbeddingModel(dimensions=4), tracer=tracer)
    async with TestClient(app) as client, client.scope():
        await ai.embed_documents(["one", "two"])
    spans = [span for span in tracer.spans if span.name == "ai.embed"]
    assert len(spans) == 1
    assert spans[0].attributes["karu.ai.input_type"] == "document"
    assert spans[0].attributes["karu.ai.model"] == "test"
    assert spans[0].attributes["karu.ai.input_tokens"] >= 1


async def test_embed_instruments_with_otel_tracer() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    app = _app(
        ai_embedding_model=TestEmbeddingModel(dimensions=4),
        tracer=OTelTracer(provider),
    )
    try:
        async with TestClient(app) as client, client.scope():
            await ai.embed_query("otel test")
        assert len(exporter.get_finished_spans()) >= 1
    finally:
        provider.shutdown()


class _AsyncContextProvider:
    def __init__(self) -> None:
        self.exited = False
        self.client = object()  # No aclose(), matching AsyncOpenAI / genai.Client

    async def __aenter__(self) -> _AsyncContextProvider:
        return self

    async def __aexit__(self, *args: object) -> None:
        self.exited = True


async def test_ai_manager_closes_cached_embedding_models() -> None:
    closable = _ClosableEmbeddingModel()
    ctx_provider = _AsyncContextProvider()
    ctx_model = _ClosableEmbeddingModel(provider=ctx_provider)
    app = _app()
    app.ai._embedding_models["custom:embed"] = closable
    app.ai._embedding_models["provider:embed"] = ctx_model
    await app.ai.close()
    assert closable.closed is True
    assert ctx_provider.exited is True
    assert app.ai._embedding_models == {}
