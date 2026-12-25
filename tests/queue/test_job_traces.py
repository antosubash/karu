"""A job belongs to the trace of the code that dispatched it."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

pytest.importorskip("opentelemetry.sdk.trace")

from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import karu.tracing
from karu import App, Options, Routes, require_app
from karu.config.env import read_testing_env
from karu.httpclient import Client
from karu.queue import JobEnvelope, Worker, job
from karu.routing import Router
from karu.testing import HttpFake, TestClient
from karu.tracing import OTelTracer
from karu.web import Request, Response, text

_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
_INCOMING = f"00-{_TRACE_ID}-00f067aa0ba902b7-01"


@job
class _SendWebhook:
    async def handle(self) -> None:
        await Client().post("https://merchant.example/hook")


@job(tries=2, backoff=0)
class _Breaks:
    async def handle(self) -> None:
        raise RuntimeError("boom")


async def _dispatch(request: Request) -> Response:
    queue = request.app.queue
    match request.path_value("how"):
        case "one":
            await queue.dispatch(_SendWebhook())
        case "bulk":
            await queue.bulk([_SendWebhook(), _SendWebhook()])
        case "chain":
            await queue.dispatch_chain([_SendWebhook(), _SendWebhook()])
        case "batch":
            await queue.batch([_SendWebhook(), _SendWebhook()]).dispatch()
        case "commit":
            async with request.app.db.transaction():
                await queue.dispatch(_SendWebhook())
        case "broken":
            await queue.dispatch(_Breaks())
    return text("ok")


def _routes(r: Router) -> None:
    r.get("/{how}", _dispatch)


def _app(tracer: Any = None, driver: str = "memory") -> App:
    return App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": driver}),
            jobs=(_SendWebhook, _Breaks),
            routes=Routes(web=_routes),
            tracer=tracer,
        )
    )


def _trace_ids(spans: Sequence[ReadableSpan], *names: str) -> set[str]:
    return {
        f"{span.context.trace_id:032x}"
        for span in spans
        if span.name in names and span.context is not None
    }


def _named(spans: Sequence[ReadableSpan], name: str) -> list[ReadableSpan]:
    return [span for span in spans if span.name == name]


@pytest.mark.parametrize(
    ("how", "driver", "runs"),
    [
        ("one", "memory", 1),
        ("one", "sync", 1),
        ("bulk", "memory", 2),
        ("chain", "memory", 2),
        ("batch", "memory", 2),
        ("commit", "memory", 1),
        ("broken", "memory", 2),
    ],
)
async def test_a_job_continues_the_trace_of_its_request(how: str, driver: str, runs: int) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    app = _app(OTelTracer(provider), driver)
    with HttpFake() as fake:
        async with TestClient(app) as client:
            await client.get(f"/{how}", headers={"traceparent": _INCOMING})
            await Worker(app.queue, stop_when_empty=True).run()
        spans = exporter.get_finished_spans()
        processed = _named(spans, "queue.process")
        assert len(processed) == runs
        ids = {span.context.span_id for span in spans if span.context is not None}
        for span in processed:
            assert span.context is not None
            assert f"{span.context.trace_id:032x}" == _TRACE_ID
            assert span.parent is not None
            assert span.parent.span_id in ids
        for sent, _ in fake.recorded():
            assert sent.headers["traceparent"].split("-")[1] == _TRACE_ID


async def test_a_worker_inside_another_span_keeps_the_traces_apart() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    app = _app(OTelTracer(provider))
    with HttpFake():
        async with TestClient(app) as client:
            await client.get("/one", headers={"traceparent": _INCOMING})
            async with app.scope(), karu.tracing.start("cron"):
                await Worker(app.queue, stop_when_empty=True).run()
                async with karu.tracing.start("after"):
                    pass
    spans = exporter.get_finished_spans()
    assert _trace_ids(spans, "queue.process", "http.client") == {_TRACE_ID}
    assert _trace_ids(spans, "cron") == _trace_ids(spans, "after") != {_TRACE_ID}


async def test_a_job_sent_after_a_commit_stays_in_the_trace_that_asked_for_it() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    app = _app(OTelTracer(provider))
    with HttpFake():
        async with app:
            async with app.scope(), app.db.transaction(), karu.tracing.start("checkout"):
                await app.queue.dispatch(_SendWebhook())
            await Worker(app.queue, stop_when_empty=True).run()
    spans = exporter.get_finished_spans()
    assert _named(spans, "queue.process")
    assert len(_trace_ids(spans, "checkout", "queue.process", "http.client")) == 1


@pytest.mark.parametrize("chain", [False, True])
async def test_a_job_joins_the_trace_of_its_dispatch_outside_a_request(chain: bool) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    app = _app(OTelTracer(provider))
    with HttpFake():
        async with app:
            async with app.scope():
                jobs = [_SendWebhook(), _SendWebhook()] if chain else [_SendWebhook()]
                await app.queue.dispatch_chain(jobs)
            await Worker(app.queue, stop_when_empty=True).run()
    spans = exporter.get_finished_spans()
    assert len(_named(spans, "queue.process")) == len(jobs)
    assert len(_trace_ids(spans, "queue.dispatch", "queue.process", "http.client")) == 1


@pytest.mark.parametrize("driver", ["memory", "sync"])
async def test_a_job_forwards_the_trace_without_a_tracer(driver: str) -> None:
    app = _app(driver=driver)
    with HttpFake() as fake:
        async with TestClient(app) as client:
            await client.get("/one", headers={"traceparent": _INCOMING})
            await Worker(app.queue, stop_when_empty=True).run()
        assert [sent.headers["traceparent"] for sent, _ in fake.recorded()] == [_INCOMING]


async def test_a_job_from_outside_a_trace_starts_its_own() -> None:
    app = _app()
    with HttpFake() as fake:
        async with app, app.scope():
            await require_app().queue.dispatch(_SendWebhook())
            await Worker(app.queue, stop_when_empty=True).run()
        assert "traceparent" not in fake.recorded()[0][0].headers


def test_jobs_queued_by_an_older_version_have_no_trace() -> None:
    stored = JobEnvelope(id="1", job_name="x", payload={}, traceparent=_INCOMING).to_dict()
    assert JobEnvelope.from_dict(stored).traceparent == _INCOMING
    del stored["traceparent"]
    assert JobEnvelope.from_dict(stored).traceparent is None


async def test_a_damaged_trace_does_not_stop_the_job() -> None:
    app = _app()
    with HttpFake() as fake:
        async with app, app.scope():
            job_envelope = JobEnvelope(
                id="1",
                job_name=f"{_SendWebhook.__module__}.{_SendWebhook.__qualname__}",
                payload={},
                traceparent="nonsense",
            )
            await app.queue.push_raw_envelope(job_envelope)
            await Worker(app.queue, stop_when_empty=True).run()
        assert "traceparent" not in fake.recorded()[0][0].headers
