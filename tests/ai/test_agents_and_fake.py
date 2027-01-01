"""The ``ai.Karu()`` capability, model configuration, tracing and the test fake."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncGenerator, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai import Agent, ModelRequestTimeout
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

import karu
from karu import App, Options, StartupError, ai
from karu.ai.providers import _build_provider
from karu.config.env import read_testing_env
from karu.testing import RecordingTracer, TestClient, fake_ai
from karu.tracing.otel import OTelTracer

type AppFactory = Callable[..., App]

support = Agent(name="support", capabilities=[ai.Karu()], instructions="Be kind.")


@support.tool_plain
async def app_name() -> str:
    """The name of the running app."""
    return karu.require_app().config.app.name


def _app(env: dict[str, str] | None = None, **options: Any) -> App:
    return App(Options(env=read_testing_env(env or {}), **options))


@pytest.fixture
async def make_app() -> AsyncGenerator[AppFactory]:
    """Build apps that are closed after the test, whatever its outcome."""
    apps: list[App] = []

    def factory(env: dict[str, str] | None = None, **options: Any) -> App:
        apps.append(_app(env, **options))
        return apps[-1]

    yield factory
    for app in apps:
        await app.close()


async def test_two_apps_share_an_agent_but_not_a_model() -> None:
    async with (
        TestClient(
            _app(
                configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, name="A")),
                ai_model=TestModel(),
            )
        ) as a,
        TestClient(
            _app(
                configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, name="B")),
                ai_model=lambda app: TestModel(),
            )
        ) as b,
    ):

        async def ask(client: TestClient) -> str:
            async with client.scope():
                return (await support.run("Which app?")).output

        assert await asyncio.gather(ask(a), ask(b)) == ['{"app_name":"A"}', '{"app_name":"B"}']


async def test_model_factory_runs_once(make_app: AppFactory) -> None:
    built: list[App] = []

    def factory(app: App) -> TestModel:
        built.append(app)
        return TestModel(custom_output_text="hi")

    app = make_app(ai_model=factory)
    async with app.scope():
        await support.run("a")
        await support.run("b")
    assert built == [app]


async def test_missing_model_says_what_to_set(make_app: AppFactory) -> None:
    app = make_app()
    async with app.scope():
        with pytest.raises(ai.AIError, match=r"ai\.model"):
            await support.run("hi")


async def test_unknown_model_name_is_a_clear_error(make_app: AppFactory) -> None:
    own = Agent("nobody:gpt", capabilities=[ai.Karu()], defer_model_check=True)
    app = make_app()
    async with app.scope():
        with pytest.raises(ai.AIError, match="nobody:gpt"):
            await own.run("hi")


@pytest.mark.parametrize("model", ["antropic:claude-sonnet-5-6", "anthropic:", ":gpt"])
def test_boot_refuses_a_model_it_could_not_build(model: str) -> None:
    with pytest.raises(StartupError, match="AI_MODEL"):
        _app(configure=lambda cfg, _: replace(cfg, ai=replace(cfg.ai, model=model)))
    with pytest.raises(StartupError, match=r"Options\.ai_model"):
        _app(ai_model=model)


def test_boot_refuses_a_provider_that_is_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic_ai import providers

    def missing(name: str) -> None:
        raise ImportError("Please install `anthropic`.")

    monkeypatch.setattr(providers, "infer_provider_class", missing)
    with pytest.raises(StartupError, match="Please install `anthropic`"):
        _app(ai_model="anthropic:claude-sonnet-5-6")


def test_boot_does_not_build_the_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Building it needs an API key, which a build step or a test run does not have."""
    from pydantic_ai import providers

    def build(**_: Any) -> None:
        raise AssertionError("built at boot")

    monkeypatch.setattr(providers, "infer_provider_class", lambda name: build)
    _app(ai_model="openai:gpt-6")


@pytest.mark.parametrize(
    ("timeout", "exc_type", "match"),
    [
        (-1.0, StartupError, "AI_TIMEOUT"),
        (float("nan"), ValueError, "finite"),
        (float("inf"), ValueError, "finite"),
    ],
)
def test_boot_validates_the_model_timeout(
    timeout: float, exc_type: type[Exception], match: str
) -> None:
    with pytest.raises(exc_type, match=match):
        _app(configure=lambda cfg, _: replace(cfg, ai=replace(cfg.ai, timeout=timeout)))


async def _hang(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    await asyncio.sleep(30)
    raise AssertionError("not cancelled")


async def test_a_hanging_model_times_out(make_app: AppFactory) -> None:
    app = make_app(
        configure=lambda cfg, _: replace(cfg, ai=replace(cfg.ai, timeout=0.05)),
        ai_model=FunctionModel(_hang),
    )
    async with app.scope():
        with pytest.raises(ModelRequestTimeout):
            await support.run("hi")


async def test_an_agents_own_timeout_wins(make_app: AppFactory) -> None:
    seen: list[float | None] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append((info.model_settings or {}).get("request_timeout"))
        return ModelResponse(parts=[TextPart("ok")])

    own = Agent(capabilities=[ai.Karu()], model_settings={"request_timeout": 7})
    app = make_app(ai_model=FunctionModel(answer))
    async with app.scope():
        await support.run("hi")
        await own.run("hi")
    assert seen == [100.0, 7]


def test_boot_validates_ai_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(StartupError, match="AI_CONVERSATION_STORE"):
        _app({"AI_CONVERSATION_STORE": "bogus"})
    with pytest.raises(StartupError, match="provider:model"):
        _app(ai_model="claude-sonnet-5-6")
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    with pytest.raises(StartupError, match=r"karu\[ai\]"):
        _app(ai_model="anthropic:claude-sonnet-5-6")


async def test_the_timeout_of_a_fallback_models_own_models_wins(make_app: AppFactory) -> None:
    async def slow(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        await asyncio.sleep(0.2)
        return ModelResponse(parts=[TextPart("ok")])

    own: Any = {"request_timeout": 5}
    both = FallbackModel(FunctionModel(slow, settings=own), FunctionModel(slow, settings=own))
    app = make_app(
        configure=lambda cfg, _: replace(cfg, ai=replace(cfg.ai, timeout=0.05)),
        ai_model=both,
    )
    async with app.scope():
        assert (await support.run("hi")).output == "ok"


async def test_a_fallback_model_with_a_timeout_on_only_some_models_is_refused(
    make_app: AppFactory,
) -> None:
    own: Any = {"request_timeout": 600}
    mixed = FallbackModel(FunctionModel(_hang, settings=own), FunctionModel(_hang))
    app = make_app(ai_model=mixed)
    async with app.scope():
        with pytest.raises(ai.AIError, match="every one or on none"):
            await support.run("hi")


async def test_agent_keeps_the_model_it_names(make_app: AppFactory) -> None:
    own = Agent(TestModel(custom_output_text="mine"), capabilities=[ai.Karu()])
    app = make_app(ai_model=TestModel(custom_output_text="default"))
    async with app.scope():
        assert (await own.run("hi")).output == "mine"


async def test_provider_key_comes_from_the_apps_environment(
    make_app: AppFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic_ai import providers

    class Provider:
        credential_env_vars = ("ACME_API_KEY",)
        seen: ClassVar[dict[str, str | None]] = {}

        def __init__(self, *, api_key: str | None = None, base_url: str | None = None) -> None:
            self.seen.update(api_key=api_key, base_url=base_url)
            raise RuntimeError("constructed")

    monkeypatch.setattr(providers, "infer_provider_class", lambda name: Provider)
    env = {"ACME_API_KEY": "k-1", "ACME_BASE_URL": "http://localhost:1"}
    app = make_app(env, ai_model="acme:one")
    with pytest.raises(RuntimeError, match="constructed"):
        _ = app.ai.model
    assert Provider.seen == {"api_key": "k-1", "base_url": "http://localhost:1"}


async def test_tools_in_an_open_transaction_take_turns(
    make_app: AppFactory, tmp_path: Path
) -> None:
    def four_calls(messages: list[ModelMessage], info: Any) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("count", {}) for _ in range(4)])
        return ModelResponse(parts=[TextPart("done")])

    agent = Agent(capabilities=[ai.Karu()])

    @agent.tool_plain
    async def count() -> int:
        row = await karu.require_app().db.select_one("SELECT 1 AS n")
        return int(row["n"])

    app = make_app(
        {"DB_URL": f"sqlite+aiosqlite:///{tmp_path / 't.db'}"}, ai_model=FunctionModel(four_calls)
    )
    async with app.scope(), app.db.transaction():
        assert (await agent.run("go")).output == "done"


async def test_run_is_traced_by_the_apps_tracer(make_app: AppFactory) -> None:
    tracer = RecordingTracer()
    app = make_app(ai_model=TestModel(call_tools=[]), tracer=tracer)
    async with app.scope():
        await support.run("hi")
    [span] = [s for s in tracer.spans if s.name == "ai.run"]
    assert span.attributes["karu.ai.agent"] == "support"
    assert span.attributes["karu.ai.output_tokens"] > 0


async def test_a_continued_conversation_traces_each_run_on_its_own(make_app: AppFactory) -> None:
    tracer = RecordingTracer()
    app = make_app(ai_model=TestModel(call_tools=[]), tracer=tracer)
    async with app.scope():
        first = await support.run("hi")
        second = await support.run("hi", conversation=first.conversation)
    one, two = (s.attributes["karu.ai.output_tokens"] for s in tracer.spans if s.name == "ai.run")
    assert one == first.usage.output_tokens
    assert one + two == second.usage.output_tokens


@pytest.mark.parametrize("trace_content", [False, True])
async def test_opentelemetry_spans_hold_text_only_when_asked(
    make_app: AppFactory, trace_content: bool
) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    app = make_app(
        configure=lambda cfg, _: replace(cfg, ai=replace(cfg.ai, trace_content=trace_content)),
        ai_model=TestModel(),
        tracer=OTelTracer(provider=provider),
    )
    async with app.scope():
        await support.run("my secret question")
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


async def test_fake_with_a_list_answers_in_order_then_fails(make_app: AppFactory) -> None:
    app = make_app()
    async with app.scope(), fake_ai(app, ["one", "two"]):
        assert (await support.run("a")).output == "one"
        assert (await support.run("b")).output == "two"
        with pytest.raises(AssertionError, match="no answer left"):
            await support.run("c")


async def test_fake_covers_agents_that_name_a_model_and_counts_runs_once(
    make_app: AppFactory,
) -> None:
    def never(messages: list[ModelMessage], info: Any) -> ModelResponse:
        raise RuntimeError("the real model was called")

    app = make_app()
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


def test_missing_extra_says_what_to_install() -> None:
    code = """
import sys
sys.modules["pydantic_ai"] = None
from karu import App, Options, ai
from karu.ai import AIUsageRecorded
from karu.config.env import read_testing_env
assert AIUsageRecorded.__name__ == "AIUsageRecorded"
app = App(Options(env=read_testing_env()))
app.events.listen(AIUsageRecorded, lambda _: None)
import asyncio, datetime
for use in (
    lambda: ai.Karu,
    lambda: ai.chat,
    lambda: asyncio.run(app.ai.prune(older_than=datetime.timedelta(1))),
):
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


@pytest.mark.parametrize(
    ("name", "key", "url"),
    [
        ("heroku", "HEROKU_INFERENCE_KEY", "HEROKU_INFERENCE_URL"),
        ("system-one", None, "SYSTEM_ONE_BASE_URL"),
        ("openai-responses", "OPENAI_API_KEY", "OPENAI_BASE_URL"),
        ("cohere", "CO_API_KEY", "CO_BASE_URL"),
    ],
)
def test_base_url_is_read_under_the_providers_own_name(
    monkeypatch: pytest.MonkeyPatch, name: str, key: str | None, url: str
) -> None:
    from pydantic_ai import providers

    class Provider:
        credential_env_vars = () if key is None else (key,)

        def __init__(self, *, api_key: str | None = None, base_url: str | None = None) -> None:
            self.base_url = base_url

    monkeypatch.setattr(providers, "infer_provider_class", lambda name: Provider)
    provider = _build_provider(name, read_testing_env({url: "http://localhost:1"}))
    assert provider.base_url == "http://localhost:1"


async def test_a_factory_without_a_model_leaves_the_app_unconfigured(make_app: AppFactory) -> None:
    app = make_app(ai_model=lambda app: "")
    assert app.ai.configured is False


async def test_closing_goes_on_after_a_model_fails_to_close(make_app: AppFactory) -> None:
    closed: list[str] = []

    class Model(TestModel):
        async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
            closed.append(self.model_name)
            if self.model_name == "bad":
                raise OSError("already gone")

    app = make_app()
    app.ai._models.update(bad=Model(model_name="bad"), good=Model(model_name="good"))
    await app.ai.close()
    assert closed == ["bad", "good"]


def test_the_pydantic_ai_banner_is_off_without_the_runner() -> None:
    code = "import os; from karu import ai; ai.Karu; assert os.environ['PYDANTIC_AI_NO_BANNER']"
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYDANTIC_AI")}
    subprocess.run([sys.executable, "-c", code], env=env, check=True)  # noqa: S603


def test_base_url_reaches_a_provider_that_calls_it_api_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic_ai import providers

    class Provider:
        credential_env_vars = ()

        def __init__(self, *, api_key: str | None = None, api_base: str | None = None) -> None:
            self.api_base = api_base

    monkeypatch.setattr(providers, "infer_provider_class", lambda name: Provider)
    env = read_testing_env({"LITELLM_BASE_URL": "http://localhost:4000"})
    assert _build_provider("litellm", env).api_base == "http://localhost:4000"
