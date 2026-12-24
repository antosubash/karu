"""The ``ai.Karu()`` capability, model configuration, tracing and the test fake."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Any, ClassVar

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel

import karu
from karu import App, Options, StartupError, ai
from karu.ai.providers import _build_provider
from karu.config.env import read_testing_env
from karu.testing import RecordingTracer, TestClient, fake_ai
from karu.tracing.otel import OTelTracer

support = Agent(name="support", capabilities=[ai.Karu()], instructions="Be kind.")


@support.tool_plain
async def app_name() -> str:
    """The name of the running app."""
    return karu.require_app().config.app.name


def _app(env: dict[str, str] | None = None, **options: Any) -> App:
    return App(Options(env=read_testing_env(env or {}), **options))


async def test_two_apps_share_an_agent_but_not_a_model() -> None:
    async with (
        TestClient(_app({"APP_NAME": "A"}, ai_model=TestModel())) as a,
        TestClient(_app({"APP_NAME": "B"}, ai_model=lambda app: TestModel())) as b,
    ):

        async def ask(client: TestClient) -> str:
            async with client.scope():
                return (await support.run("Which app?")).output

        assert await asyncio.gather(ask(a), ask(b)) == ['{"app_name":"A"}', '{"app_name":"B"}']


async def test_model_factory_runs_once() -> None:
    built: list[App] = []

    def factory(app: App) -> TestModel:
        built.append(app)
        return TestModel(custom_output_text="hi")

    app = _app(ai_model=factory)
    async with app.scope():
        await support.run("a")
        await support.run("b")
    await app.close()
    assert built == [app]


async def test_missing_model_says_what_to_set() -> None:
    app = _app()
    async with app.scope():
        with pytest.raises(ai.AIError, match="AI_MODEL"):
            await support.run("hi")
    await app.close()


async def test_unknown_model_name_is_a_clear_error() -> None:
    app = _app({"AI_MODEL": "nobody:gpt"})
    async with app.scope():
        with pytest.raises(ai.AIError, match="nobody:gpt"):
            await support.run("hi")
    await app.close()


def test_boot_validates_ai_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(StartupError, match="AI_CONVERSATIONS"):
        _app({"AI_CONVERSATIONS": "bogus"})
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    with pytest.raises(StartupError, match=r"karu\[ai\]"):
        _app({"AI_MODEL": "anthropic:claude-sonnet-5-6"})


async def test_agent_keeps_the_model_it_names() -> None:
    own = Agent(TestModel(custom_output_text="mine"), capabilities=[ai.Karu()])
    app = _app(ai_model=TestModel(custom_output_text="default"))
    async with app.scope():
        assert (await own.run("hi")).output == "mine"
    await app.close()


async def test_provider_key_comes_from_the_apps_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic_ai import providers

    class Provider:
        credential_env_vars = ("ACME_API_KEY",)
        seen: ClassVar[dict[str, str | None]] = {}

        def __init__(self, *, api_key: str | None = None, base_url: str | None = None) -> None:
            self.seen.update(api_key=api_key, base_url=base_url)
            raise RuntimeError("constructed")

    monkeypatch.setattr(providers, "infer_provider_class", lambda name: Provider)
    env = {"AI_MODEL": "acme:one", "ACME_API_KEY": "k-1", "ACME_BASE_URL": "http://localhost:1"}
    app = _app(env)
    with pytest.raises(RuntimeError, match="constructed"):
        _ = app.ai.model
    assert Provider.seen == {"api_key": "k-1", "base_url": "http://localhost:1"}
    await app.close()


async def test_tools_in_an_open_transaction_take_turns(tmp_path: Path) -> None:
    def four_calls(messages: list[ModelMessage], info: Any) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("count", {}) for _ in range(4)])
        return ModelResponse(parts=[TextPart("done")])

    agent = Agent(capabilities=[ai.Karu()])

    @agent.tool_plain
    async def count() -> int:
        row = await karu.require_app().db.select_one("SELECT 1 AS n")
        return int(row["n"])

    app = _app(
        {"DB_URL": f"sqlite+aiosqlite:///{tmp_path / 't.db'}"}, ai_model=FunctionModel(four_calls)
    )
    async with app.scope(), app.db.transaction():
        assert (await agent.run("go")).output == "done"
    await app.close()


async def test_run_is_traced_by_the_apps_tracer() -> None:
    tracer = RecordingTracer()
    app = _app(ai_model=TestModel(call_tools=[]), tracer=tracer)
    async with app.scope():
        await support.run("hi")
    await app.close()
    [span] = [s for s in tracer.spans if s.name == "ai.run"]
    assert span.attributes["karu.ai.agent"] == "support"
    assert span.attributes["karu.ai.output_tokens"] > 0


@pytest.mark.parametrize("trace_content", [False, True])
async def test_opentelemetry_spans_hold_text_only_when_asked(trace_content: bool) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    app = _app(
        {"AI_TRACE_CONTENT": str(trace_content).lower()},
        ai_model=TestModel(),
        tracer=OTelTracer(provider=provider),
    )
    async with app.scope():
        await support.run("my secret question")
    await app.close()
    spans = exporter.get_finished_spans()
    assert any(s.name.startswith("invoke_agent") for s in spans)
    assert any("app_name" in s.name for s in spans)
    text = " ".join(s.to_json() for s in spans)
    assert ("my secret question" in text) is trace_content


async def test_fake_answers_and_records() -> None:
    app = _app()
    async with TestClient(app) as client, client.scope():
        with client.fake_ai("Shipped.") as fake:
            fake.assert_nothing_prompted()
            assert (await support.run("Where is order 7?")).output == "Shipped."
            fake.assert_prompted("support", "order 7", times=1)
            fake.assert_prompted("support", lambda p: len(p.messages) == 1)
            fake.assert_not_prompted("sales")
            with pytest.raises(AssertionError, match="order 7"):
                fake.assert_prompted("support", "order 8")
            with pytest.raises(AssertionError):
                fake.assert_nothing_prompted()
        with pytest.raises(ai.AIError):
            await support.run("after the fake")


async def test_fake_with_a_list_answers_in_order_then_fails() -> None:
    app = _app()
    async with app.scope(), fake_ai(app, ["one", "two"]):
        assert (await support.run("a")).output == "one"
        assert (await support.run("b")).output == "two"
        with pytest.raises(AssertionError, match="no answer left"):
            await support.run("c")
    await app.close()


async def test_fake_covers_agents_that_name_a_model_and_counts_runs_once() -> None:
    def never(messages: list[ModelMessage], info: Any) -> ModelResponse:
        raise RuntimeError("the real model was called")

    app = _app()
    named = Agent("openai:gpt-5", name="named", capabilities=[ai.Karu()], defer_model_check=True)
    own = Agent(FunctionModel(never), name="own", capabilities=[ai.Karu()])
    async with app.scope():
        with fake_ai(app, TestModel()) as fake:
            await named.run("a")
            await own.run("b")
            await own.run("b", model=FunctionModel(never))
            await support.run("c")  # calls a tool, so it makes two model requests
        fake.assert_prompted("named", times=1)
        fake.assert_prompted("own", times=2)
        fake.assert_prompted("support", times=1)
    await app.close()


def test_missing_extra_says_what_to_install() -> None:
    code = """
import sys
sys.modules["pydantic_ai"] = None
from karu import App, Options, ai
from karu.config.env import read_testing_env
App(Options(env=read_testing_env()))
for use in (lambda: ai.Karu, lambda: ai.chat):
    try:
        use()
    except ImportError as exc:
        assert "karu[ai]" in str(exc), exc
    else:
        raise SystemExit("expected ImportError")
"""
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


def test_gateway_key_comes_from_the_apps_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic_ai.providers import gateway

    built: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        gateway, "gateway_provider", lambda name, /, **options: built.append((name, options))
    )
    env = read_testing_env(
        {"PYDANTIC_AI_GATEWAY_API_KEY": "k-1", "PAIG_BASE_URL": "http://localhost:1"}
    )
    _build_provider("gateway/openai", env)
    assert built == [("openai", {"api_key": "k-1", "base_url": "http://localhost:1"})]


def test_google_cloud_chooses_its_own_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic_ai import providers

    class Provider:
        credential_env_vars = ()

        def __init__(self, *, api_key: str | None = None) -> None:
            self.api_key = api_key

    monkeypatch.setattr(providers, "infer_provider_class", lambda name: Provider)
    provider = _build_provider("google-cloud", read_testing_env({"GOOGLE_API_KEY": "gemini"}))
    assert provider.api_key is None
