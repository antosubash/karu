"""Instance-scoped AIFake: canned answers for agents, and assertions on what they were asked."""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import math
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from karu.ai._support import require_ai_extra
from karu.ai.manager import AIManager
from karu.testing._fakes import Fake, track

if TYPE_CHECKING:
    from pydantic_ai import RunContext
    from pydantic_ai.conversation_store import ConversationStore
    from pydantic_ai.embeddings import (
        EmbeddingModel,
        EmbeddingResult,
        EmbeddingSettings,
        EmbedInputType,
    )
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models import Model

type AIResponses = str | Sequence[str] | Model
type AIEmbeddings = (
    EmbeddingModel
    | Sequence[Sequence[float]]
    | Callable[[Sequence[str], str], Sequence[Sequence[float]]]
)

__all__ = [
    "AIEmbeddings",
    "AIFake",
    "AIResponses",
    "RecordedEmbedding",
    "RecordedPrompt",
    "fake_ai",
]


@dataclass(frozen=True, slots=True)
class RecordedPrompt:
    """One agent run seen by the fake: who was asked, what, and with which messages."""

    agent: str
    text: str
    messages: tuple[ModelMessage, ...]


@dataclass(frozen=True, slots=True)
class RecordedEmbedding:
    """One embedding call seen by the fake: the inputs, input type, and model name."""

    inputs: tuple[str, ...]
    input_type: str
    model: str


def _latest_user_text(messages: Sequence[ModelMessage]) -> str:
    for message in reversed(messages):
        for part in reversed(message.parts):
            if part.part_kind == "user-prompt":
                content = part.content
                if isinstance(content, str):
                    return content
                return "\n".join(item for item in content if isinstance(item, str))
    return ""


def _deterministic_vector(text: str, dimensions: int) -> list[float]:
    """Derive a reproducible unit-length vector of ``dimensions`` floats from ``text``."""
    if dimensions <= 0:
        raise ValueError(f"embedding_dimensions must be positive, got {dimensions}.")
    raw: list[float] = []
    block = 0
    encoded = text.encode("utf-8")
    while len(raw) < dimensions:
        digest = hashlib.sha256(encoded + b"\x00" + block.to_bytes(4, "big")).digest()
        for idx in range(0, len(digest), 2):
            if len(raw) == dimensions:
                break
            sample = int.from_bytes(digest[idx : idx + 2], "big")
            raw.append((sample / 32767.5) - 1.0)
        block += 1
    norm = math.sqrt(sum(val * val for val in raw))
    if norm == 0.0:
        return [1.0] + [0.0] * (dimensions - 1)
    return [val / norm for val in raw]


def _scripted_model(responses: str | Sequence[str]) -> Model:
    """A model that answers with one text for every request, or with a list in order."""
    from pydantic_ai.messages import ModelResponse, TextPart
    from pydantic_ai.models.function import FunctionModel

    single = isinstance(responses, str)
    script = itertools.repeat(responses) if single else iter(tuple(responses))

    def answer() -> str:
        text = next(script, None)
        if text is None:
            raise AssertionError(f"fake_ai() has no answer left; it was given {len(responses)}.")
        return text

    def respond(messages: list[ModelMessage], info: Any) -> ModelResponse:
        del messages, info
        return ModelResponse(parts=[TextPart(answer())])

    async def stream(messages: list[ModelMessage], info: Any) -> AsyncIterator[str]:
        del messages, info
        text = answer()
        middle = len(text) // 2
        for piece in (text[:middle], text[middle:]):
            if piece:
                yield piece

    return FunctionModel(respond, stream_function=stream, model_name="karu-fake")


def _build_fake_embedding_model(
    embeddings: AIEmbeddings | None,
    dimensions: int,
    clock: Any,
) -> EmbeddingModel:
    from pydantic_ai.embeddings import EmbeddingModel, EmbeddingResult
    from pydantic_ai.usage import RequestUsage

    if isinstance(embeddings, EmbeddingModel):
        return embeddings

    embeddings_fn: Callable[[Sequence[str], str], Sequence[Sequence[float]]] | None = None
    script_items: tuple[Sequence[float], ...] | None = None
    script_iter: Any = None
    if isinstance(embeddings, Sequence):
        script_items = tuple(embeddings)
        script_iter = iter(script_items)
    elif embeddings is not None:
        embeddings_fn = embeddings

    class _KaruFakeEmbeddingModel(EmbeddingModel):
        @property
        def model_name(self) -> str:
            return "karu-fake"

        @property
        def system(self) -> str:
            return "karu-fake"

        async def embed(
            self,
            inputs: str | Sequence[str],
            *,
            input_type: EmbedInputType,
            settings: EmbeddingSettings | None = None,
        ) -> EmbeddingResult:
            prepared, merged = self.prepare_embed(inputs, settings)
            raw_dims = merged.get("dimensions")
            dims = dimensions if raw_dims is None else int(raw_dims)
            if embeddings is None:
                vectors = [_deterministic_vector(text, dims) for text in prepared]
            elif embeddings_fn is not None:
                vectors = [list(vec) for vec in embeddings_fn(prepared, input_type)]
                if len(vectors) != len(prepared):
                    raise AssertionError(
                        f"fake_ai(embeddings=...) returned {len(vectors)} vector(s) "
                        f"for {len(prepared)} input(s)."
                    )
            else:
                vectors = []
                for _ in prepared:
                    vec = next(script_iter, None)
                    if vec is None:
                        count = 0 if script_items is None else len(script_items)
                        raise AssertionError(
                            f"fake_ai() has no embedding left; it was given {count}."
                        )
                    vectors.append(list(vec))
            tokens = sum(max(1, len(text) // 4) for text in prepared)
            return EmbeddingResult(
                embeddings=vectors,
                inputs=prepared,
                input_type=input_type,
                model_name=self.model_name,
                provider_name=self.system,
                timestamp=clock.now(),
                usage=RequestUsage(input_tokens=tokens),
            )

    return _KaruFakeEmbeddingModel()


class _FakeAIManager(AIManager):
    def __init__(
        self,
        app: Any,
        previous: AIManager,
        fake: AIFake,
        model: Model,
        embedding_model: EmbeddingModel,
    ) -> None:
        super().__init__(app)
        self._previous = previous
        self._fake = fake
        self._model = model
        self._embedding_model = embedding_model

    def _default_model(self) -> Model:
        return self._model

    def _default_embedding_model(self) -> EmbeddingModel:
        return self._embedding_model

    def select_model(self, own: Model | None) -> Model:
        return self._model

    def resolve_model(self, model: Model | str) -> Model:
        return self._model

    def resolve_embedding_model(self, model: EmbeddingModel | str) -> EmbeddingModel:
        return self._embedding_model

    @property
    def conversations(self) -> ConversationStore:
        return self._previous.conversations

    def conversation_lock(self, conversation_id: str) -> asyncio.Lock:
        return self._previous.conversation_lock(conversation_id)

    def intercept(self, ctx: RunContext[Any], messages: Sequence[ModelMessage]) -> Model:
        name = ctx.agent.name if ctx.agent is not None else None
        self._fake._record(ctx.run_id, name or "agent", messages)
        return self._model

    def intercept_embedding(
        self,
        model: EmbeddingModel,
        inputs: Sequence[str],
        input_type: EmbedInputType,
        *,
        model_name: str | None = None,
    ) -> EmbeddingModel:
        self._fake._record_embedding(inputs, input_type, model_name or model.model_name)
        return self._embedding_model


class AIFake(Fake):
    """Answer an App's agents and embeddings without a real model (sync or async context manager).

    Covers agents carrying ``ai.Karu()`` and calls to ``ai.embed_documents()`` /
    ``ai.embed_query()`` / ``ai.embedder()``, including those that name a model of their own.
    ``responses`` is one text for every request, a list used in order, or any Pydantic AI model,
    such as ``TestModel()`` to call every tool. ``embeddings`` defaults to deterministic unit
    vectors of length ``embedding_dimensions`` (or accepts a list of vectors, a callable, or any
    Pydantic AI ``EmbeddingModel``).
    """

    reads = ("prompts", "embeddings")

    def __init__(
        self,
        app_or_client: Any,
        responses: AIResponses = "Fake answer.",
        *,
        embeddings: AIEmbeddings | None = None,
        embedding_dimensions: int = 8,
    ) -> None:
        require_ai_extra()
        if embedding_dimensions <= 0:
            raise ValueError(f"embedding_dimensions must be positive, got {embedding_dimensions}.")
        self._app = getattr(app_or_client, "app", app_or_client)
        self._responses = responses
        self._embeddings_spec = embeddings
        self._embedding_dimensions = embedding_dimensions
        self._previous: AIManager | None = None
        self._runs: set[str] = set()
        self._prompts: list[RecordedPrompt] = []
        self._embeddings: list[RecordedEmbedding] = []

    @property
    def prompts(self) -> list[RecordedPrompt]:
        """Every agent run the fake answered."""
        return self._prompts

    @property
    def embeddings(self) -> list[RecordedEmbedding]:
        """Every embedding call the fake answered."""
        return self._embeddings

    def _install(self) -> None:
        responses = self._responses
        model = _scripted_model(responses) if isinstance(responses, Sequence) else responses
        emb_model = _build_fake_embedding_model(
            self._embeddings_spec, self._embedding_dimensions, self._app.clock
        )
        self._previous = self._app.ai
        self._app.swap_ai(_FakeAIManager(self._app, self._app.ai, self, model, emb_model))

    def _uninstall(self) -> None:
        if self._previous is not None:
            self._app.swap_ai(self._previous)
            self._previous = None

    def _record(self, run_id: str | None, agent: str, messages: Sequence[ModelMessage]) -> None:
        if run_id is not None:
            if run_id in self._runs:
                return  # a later request of the same run, after a tool call
            self._runs.add(run_id)
        self._prompts.append(RecordedPrompt(agent, _latest_user_text(messages), tuple(messages)))

    def _record_embedding(self, inputs: Sequence[str], input_type: str, model: str) -> None:
        self._embeddings.append(RecordedEmbedding(tuple(inputs), input_type, model))

    def _matching(
        self, agent: str | None, matches: str | Callable[[RecordedPrompt], bool] | None
    ) -> list[RecordedPrompt]:
        def matched(prompt: RecordedPrompt) -> bool:
            if agent is not None and prompt.agent != agent:
                return False
            if matches is None:
                return True
            return matches in prompt.text if isinstance(matches, str) else matches(prompt)

        return [prompt for prompt in self.prompts if matched(prompt)]

    def _matching_embeddings(
        self,
        matches: str | Callable[[RecordedEmbedding], bool] | None,
        input_type: str | None,
    ) -> list[RecordedEmbedding]:
        def matched(record: RecordedEmbedding) -> bool:
            if input_type is not None and record.input_type != input_type:
                return False
            if matches is None:
                return True
            if isinstance(matches, str):
                return any(matches in text for text in record.inputs)
            return matches(record)

        return [record for record in self.embeddings if matched(record)]

    def assert_prompted(
        self,
        agent: str | None = None,
        matches: str | Callable[[RecordedPrompt], bool] | None = None,
        *,
        times: int | None = None,
    ) -> None:
        """Assert an agent ran, optionally with a text in the prompt or a predicate that holds."""
        found = len(self._matching(agent, matches))
        if found == 0 if times is None else found != times:
            wanted = "at least once" if times is None else f"{times} time(s)"
            seen = [(prompt.agent, prompt.text) for prompt in self.prompts]
            raise AssertionError(
                f"Expected {agent or 'an agent'} to be prompted {wanted}, got {found}: {seen!r}."
            )

    def assert_not_prompted(
        self,
        agent: str | None = None,
        matches: str | Callable[[RecordedPrompt], bool] | None = None,
    ) -> None:
        """Assert no matching agent run happened (none at all without arguments)."""
        self.assert_prompted(agent, matches, times=0)

    def assert_nothing_prompted(self) -> None:
        """Assert that no agent ran."""
        self.assert_prompted(times=0)

    def assert_embedded(
        self,
        matches: str | Callable[[RecordedEmbedding], bool] | None = None,
        *,
        input_type: EmbedInputType | None = None,
        times: int | None = None,
    ) -> None:
        """Assert an embedding call ran, optionally matching text, input_type, or a predicate."""
        found = len(self._matching_embeddings(matches, input_type))
        if found == 0 if times is None else found != times:
            wanted = "at least once" if times is None else f"{times} time(s)"
            seen = [(rec.input_type, rec.inputs) for rec in self.embeddings]
            raise AssertionError(f"Expected an embedding call {wanted}, got {found}: {seen!r}.")

    def assert_not_embedded(
        self,
        matches: str | Callable[[RecordedEmbedding], bool] | None = None,
        *,
        input_type: EmbedInputType | None = None,
    ) -> None:
        """Assert no matching embedding call happened (none at all without arguments)."""
        self.assert_embedded(matches, input_type=input_type, times=0)

    def assert_nothing_embedded(self) -> None:
        """Assert that no embedding call ran."""
        self.assert_embedded(times=0)


def fake_ai(
    app_or_client: Any,
    responses: AIResponses = "Fake answer.",
    *,
    embeddings: AIEmbeddings | None = None,
    embedding_dimensions: int = 8,
) -> AIFake:
    """Create an ``AIFake`` context manager bound to ``app_or_client``."""
    return track(
        app_or_client,
        AIFake(
            app_or_client,
            responses,
            embeddings=embeddings,
            embedding_dimensions=embedding_dimensions,
        ),
        "fake_ai",
    )
