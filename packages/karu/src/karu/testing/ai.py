"""Instance-scoped AIFake: canned answers for agents, and assertions on what they were asked."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from karu.ai._support import require_ai_extra
from karu.ai.manager import AIManager
from karu.testing._fakes import Fake, track

if TYPE_CHECKING:
    from pydantic_ai import RunContext
    from pydantic_ai.conversation_store import ConversationStore
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models import Model

type AIResponses = str | Sequence[str] | Model

__all__ = ["AIFake", "AIResponses", "RecordedPrompt", "fake_ai"]


@dataclass(frozen=True, slots=True)
class RecordedPrompt:
    """One agent run seen by the fake: who was asked, what, and with which messages."""

    agent: str
    text: str
    messages: tuple[ModelMessage, ...]


def _latest_user_text(messages: Sequence[ModelMessage]) -> str:
    for message in reversed(messages):
        for part in reversed(message.parts):
            if part.part_kind == "user-prompt":
                content = part.content
                if isinstance(content, str):
                    return content
                return "\n".join(item for item in content if isinstance(item, str))
    return ""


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


class _FakeAIManager(AIManager):
    def __init__(self, app: Any, previous: AIManager, fake: AIFake, model: Model) -> None:
        super().__init__(app)
        self._previous = previous
        self._fake = fake
        self._model = model

    def _default_model(self) -> Model:
        return self._model

    def select_model(self, own: Model | None) -> Model:
        return self._model

    def resolve_model(self, model: Model | str) -> Model:
        return self._model

    @property
    def conversations(self) -> ConversationStore:
        return self._previous.conversations

    def conversation_lock(self, conversation_id: str) -> asyncio.Lock:
        return self._previous.conversation_lock(conversation_id)

    def intercept(self, ctx: RunContext[Any], messages: Sequence[ModelMessage]) -> Model:
        name = ctx.agent.name if ctx.agent is not None else None
        self._fake._record(ctx.run_id, name or "agent", messages)
        return self._model


class AIFake(Fake):
    """Answer an App's agents without a real model (sync or async context manager).

    Covers the agents that carry ``ai.Karu()``, including those that name a model of their own.
    ``responses`` is one text for every request, a list used in order, or any Pydantic AI model,
    such as ``TestModel()`` to call every tool.
    """

    reads = ("prompts",)

    def __init__(self, app_or_client: Any, responses: AIResponses = "Fake answer.") -> None:
        require_ai_extra()
        self._app = getattr(app_or_client, "app", app_or_client)
        self._responses = responses
        self._previous: AIManager | None = None
        self._runs: set[str] = set()
        self._prompts: list[RecordedPrompt] = []

    @property
    def prompts(self) -> list[RecordedPrompt]:
        """Every agent run the fake answered."""
        return self._prompts

    def _install(self) -> None:
        responses = self._responses
        model = _scripted_model(responses) if isinstance(responses, Sequence) else responses
        self._previous = self._app.ai
        self._app.swap_ai(_FakeAIManager(self._app, self._app.ai, self, model))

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


def fake_ai(app_or_client: Any, responses: AIResponses = "Fake answer.") -> AIFake:
    """Create an ``AIFake`` context manager bound to ``app_or_client``."""
    return track(app_or_client, AIFake(app_or_client, responses), "fake_ai")
