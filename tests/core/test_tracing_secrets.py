"""What Karu sends to an OpenTelemetry collector has no secrets, as a log line has none."""

from __future__ import annotations

import contextlib
from collections.abc import Generator
from typing import Any, NamedTuple

import pytest
from pydantic import BaseModel, SecretStr

import karu.tracing
from karu import App, Options, Routes
from karu.config import read_testing_env
from karu.routing import Router
from karu.testing import TestClient
from karu.tracing import OTelTracer
from karu.web import Request, Response

pytest.importorskip("opentelemetry.sdk.trace")

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF


@pytest.fixture
def exporter() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def tracer(exporter: InMemorySpanExporter) -> OTelTracer:
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return OTelTracer(provider=provider)


def _sent(exporter: InMemorySpanExporter) -> str:
    return " ".join(span.to_json() for span in exporter.get_finished_spans())


async def test_a_recorded_exception_is_sent_without_secrets(
    tracer: OTelTracer, exporter: InMemorySpanExporter
) -> None:
    with pytest.raises(RuntimeError):
        async with tracer.start_span("op"):
            try:
                raise ValueError("token=first-secret")
            except ValueError as cause:
                cause.add_note("api_key=noted-secret")
                raise RuntimeError("login failed, password=second-secret") from cause
    (span,) = exporter.get_finished_spans()
    (event,) = span.events
    attributes = dict(event.attributes or {})
    assert event.name == "exception"
    assert attributes["exception.type"] == "RuntimeError"
    assert "login failed" in str(attributes["exception.message"])
    assert "test_tracing_secrets.py" in str(attributes["exception.stacktrace"])
    assert "ValueError" in str(attributes["exception.stacktrace"])
    assert span.status.description is not None and "login failed" in span.status.description
    assert "-secret" not in _sent(exporter)


async def test_names_attributes_and_error_descriptions_are_sent_without_secrets(
    tracer: OTelTracer, exporter: InMemorySpanExporter
) -> None:
    attributes: dict[str, Any] = {
        "password": "a-secret",
        "note": "token=b-secret",
        "wrapped": SecretStr("c-secret"),
        "urls": ["https://ann:d-secret@example.com"],
        "raw": b"password=e-secret",
    }
    async with tracer.start_span("sync password=f-secret", attributes) as span:
        span.set_attribute("api_key", "g-secret")
        span.set_attribute("query", "password=h-secret")
        span.set_error("password=i-secret")  # ty: ignore[missing-attribute]
    assert "-secret" not in _sent(exporter)


async def test_attributes_without_secrets_are_sent_as_they_are(
    tracer: OTelTracer, exporter: InMemorySpanExporter
) -> None:
    attributes: dict[str, Any] = {
        "http.route": "/password/reset/{token}",
        "http.response.status_code": 200,
        "karu.ai.input_tokens": 12,
        "karu.job.name": "app.jobs.SendPasswordReset",
        "ratio": 0.5,
        "ok": True,
        "tags": ("a", "b"),
        "raw": b"\xffabc",
    }
    async with tracer.start_span("op", {**attributes, "missing": None}) as span:
        span.set_attribute("later", 1)
    (sent,) = exporter.get_finished_spans()
    assert dict(sent.attributes or {}) == {**attributes, "later": 1}


async def test_names_in_log_secret_keys_are_hidden_in_the_spans_of_the_app(
    tracer: OTelTracer, exporter: InMemorySpanExporter
) -> None:
    async def pay(_req: Request) -> Response:
        async with karu.tracing.start("charge", pin_code="a-secret"):
            raise RuntimeError("refused, pin_code=b-secret")

    def web(r: Router) -> None:
        r.get("/pay", pay)

    options = Options(
        env=read_testing_env(),
        routes=Routes(web=web),
        tracer=tracer,
        log_secret_keys=("pin_code",),
    )
    app = App(options)
    async with TestClient(app) as client:
        assert (await client.get("/pay")).status_code == 500
    sent = _sent(exporter)
    assert "refused" in sent
    assert "-secret" not in sent

    # The tracer that the app was given is not changed, because another app may use it too.
    exporter.clear()
    async with tracer.start_span("op", {"pin_code": "1"}):
        pass
    assert '"pin_code": "1"' in _sent(exporter)


async def test_an_exception_in_a_span_that_is_not_recorded_is_not_formatted() -> None:
    class UnprintableError(Exception):
        def __str__(self) -> str:
            raise AssertionError("formatted")

    tracer = OTelTracer(provider=TracerProvider(sampler=ALWAYS_OFF))
    with pytest.raises(UnprintableError):
        async with tracer.start_span("op"):
            raise UnprintableError


async def test_objects_in_attributes_are_written_as_in_a_log_line(
    tracer: OTelTracer, exporter: InMemorySpanExporter
) -> None:
    class Masked(BaseModel):
        ssn: str

        def __repr__(self) -> str:
            return "Masked(***)"

    class Card(NamedTuple):
        owner: str
        password: str

    class Unprintable:
        def __repr__(self) -> str:
            raise AssertionError("formatted")

    loop: list[Any] = [1]
    loop.append(loop)
    attributes: dict[str, Any] = {
        "masked": Masked(ssn="a-secret"),
        "card": Card("Ann", "b-secret"),
        "error": RuntimeError("password=c-secret"),
        "password": Unprintable(),
        "fields": ["password", "email"],
        "roles": {"admin"},
        "ids": range(10**9),
        "loop": loop,
    }
    async with tracer.start_span("op", attributes):
        pass
    (span,) = exporter.get_finished_spans()
    sent = dict(span.attributes or {})
    assert "-secret" not in repr(sent)
    assert sent["masked"] == "Masked(***)"
    assert sent["card"] == {"owner": "Ann", "password": "[REDACTED]"}
    assert sent["password"] == "[REDACTED]"
    assert sent["fields"] == ("password", "email")
    assert sent["roles"] == ("admin",)
    assert sent["ids"] == "range(0, 1000000000)"
    assert sent["loop"] == (1, "...")


async def test_a_tracer_that_records_exceptions_itself_does_not_see_them() -> None:
    seen: list[BaseException] = []

    class InnerTracer:
        @contextlib.contextmanager
        def start_as_current_span(
            self, _name: str, attributes: dict[str, Any]
        ) -> Generator[object]:
            try:
                yield object()
            except BaseException as exc:
                seen.append(exc)
                raise

    class Provider:
        def get_tracer(self, _name: str, _version: str | None = None) -> InnerTracer:
            return InnerTracer()

    failure = RuntimeError("password=a-secret")
    with pytest.raises(RuntimeError) as caught:
        async with OTelTracer(provider=Provider()).start_span("op"):
            raise failure
    assert caught.value is failure
    assert seen == []
