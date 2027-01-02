"""Round 5 DX regressions: queue job options, middleware, listeners, and worker logs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from karu import App, Options
from karu.config import Env
from karu.errors import StartupError
from karu.queue import JobEnvelope, job, job_options_of
from karu.testing import TestClient

_seen: list[str] = []


class _Recorder:
    def __init__(self, label: str = "rec") -> None:
        self.label = label

    async def handle(self, job_obj: Any, envelope: JobEnvelope, next: Any) -> Any:
        _seen.append(self.label)
        return await next()


@job
class _MethodMiddlewareJob:
    def middleware(self) -> list[Any]:
        return [_Recorder("method")]

    async def handle(self) -> None:
        _seen.append("handled")


@job(middleware=(_Recorder("decorator"),))
class _MergedMiddlewareJob:
    def middleware(self) -> list[Any]:
        return [_Recorder("method")]

    async def handle(self) -> None:
        _seen.append("handled")


async def test_job_middleware_method_is_honoured() -> None:
    _seen.clear()
    async with TestClient(Options(jobs=[_MethodMiddlewareJob])) as c:
        await c.app.queue.dispatch(_MethodMiddlewareJob())
    assert _seen == ["method", "handled"]


async def test_job_middleware_method_merges_with_decorator_middleware() -> None:
    _seen.clear()
    async with TestClient(Options(jobs=[_MergedMiddlewareJob])) as c:
        await c.app.queue.dispatch(_MergedMiddlewareJob())
    assert _seen == ["decorator", "method", "handled"]
    assert len(job_options_of(_MergedMiddlewareJob())["middleware"]) == 2


def test_job_middleware_invalid_type_fails_at_decoration() -> None:
    with pytest.raises(TypeError, match="middleware"):

        @job
        class _Bad:
            middleware = "nope"

            async def handle(self) -> None:
                return None


class _QueueBase:
    queue = "default"
    tries = 1
    timeout = 10.0
    backoff = (2.0,)


@job(queue="polls", tries=3, timeout=60.0, backoff=(1.0, 5.0, 30.0))
class _SubclassedJob(_QueueBase):
    async def handle(self) -> None:
        return None


@job
class _PlainSubclass(_QueueBase):
    async def handle(self) -> None:
        return None


def test_explicit_decorator_arguments_always_win() -> None:
    # Even when the explicit value equals the decorator's default.
    assert _SubclassedJob.queue == "polls"
    assert _SubclassedJob.tries == 3
    assert _SubclassedJob.timeout == 60.0
    assert _SubclassedJob.backoff == (1.0, 5.0, 30.0)


def test_class_attributes_win_when_decorator_argument_omitted() -> None:
    assert _PlainSubclass.queue == "default"
    assert _PlainSubclass.tries == 1
    assert _PlainSubclass.timeout == 10.0
    assert _PlainSubclass.backoff == (2.0,)


# --- queued listeners: options + fake assertions (feedwatch#5) -----------------------------


@dataclass
class _FeedPolled:
    source_id: int


def _send_digest(event: _FeedPolled) -> None:
    return None


def _other_listener(event: _FeedPolled) -> None:
    return None


def _register_listeners(r: Any) -> None:
    r.listen(
        _FeedPolled, _send_digest, queued=True, queue="mail", tries=7, backoff=(2.0, 4.0),
        timeout=15.0,
    )  # fmt: skip
    r.listen(_FeedPolled, _other_listener, queued=True, name="other")


async def test_queued_listener_options_reach_the_envelope_and_fake_assertions() -> None:
    from karu.event import QueuedEventJob

    async with TestClient(
        Options(env=Env({"QUEUE_DRIVER": "sync"}), register=_register_listeners)
    ) as c:
        with c.fake_queue() as queue:
            async with c.scope():
                await c.app.events.dispatch(_FeedPolled(42))
        queue.assert_pushed(QueuedEventJob)
        queue.assert_listener_queued(_send_digest)
        queue.assert_listener_queued(_send_digest, lambda event: event.source_id == 42)
        queue.assert_listener_queued("other")
        with pytest.raises(AssertionError):
            queue.assert_listener_queued(_send_digest, lambda event: event.source_id == 1)
        queue.assert_listener_not_queued(_FeedPolled)
        [digest] = queue.queued_listeners(_send_digest)
        assert digest.to_payload() == {
            "listener_name": digest.listener_name,
            "event_data": {"source_id": 42},
            "event_type": None,
        }
        envelopes = {j.listener_name: env for j, env, _ in queue._pushed}
        env = envelopes[digest.listener_name]
        assert (env.queue, env.max_tries, env.backoff, env.timeout) == ("mail", 7, (2.0, 4.0), 15.0)
        assert envelopes["other"].max_tries == 3


def test_queued_listener_options_are_validated_at_boot() -> None:
    def not_queued(r: Any) -> None:
        r.listen(_FeedPolled, _send_digest, tries=3)

    with pytest.raises(StartupError, match="sets tries but not queued=True"):
        App(Options(env=Env({"QUEUE_DRIVER": "sync"}), register=not_queued))

    def bad_tries(r: Any) -> None:
        r.listen(_FeedPolled, _send_digest, queued=True, tries=0)

    with pytest.raises(StartupError, match="tries must be an int >= 1"):
        App(Options(env=Env({"QUEUE_DRIVER": "sync"}), register=bad_tries))


# --- feedwatch#10: releases do not consume tries ---------------------------------------------

_runs: list[int] = []


@job(tries=2, backoff=(0.0,))
class _ReleasedThenFlaky:
    async def handle(self) -> None:
        from karu.queue import JobReleasedError

        _runs.append(1)
        if len(_runs) <= 3:
            raise JobReleasedError(delay=0.0)
        if len(_runs) == 4:
            raise RuntimeError("transient")


async def test_released_jobs_do_not_consume_tries() -> None:
    from karu.queue import Worker

    _runs.clear()
    async with TestClient(
        Options(env=Env({"QUEUE_DRIVER": "memory"}), jobs=[_ReleasedThenFlaky])
    ) as c:
        await c.app.queue.dispatch(_ReleasedThenFlaky())
        worker = Worker(c.app.queue, stop_when_empty=True)
        await worker.run()
    assert len(_runs) == 5
    assert (worker.succeeded_count, worker.failed_count) == (1, 0)


def test_job_meta_returns_typed_metadata_for_classes_functions_and_instances() -> None:
    from dataclasses import FrozenInstanceError

    from karu.queue import JobMeta, job_meta

    class _FatalError(Exception):
        pass

    rec = _Recorder("meta")

    @job(
        name="emails.send",
        queue="emails",
        tries=5,
        backoff=(2.0, 10.0),
        timeout=45.0,
        unique=True,
        unique_for=120.0,
        middleware=(rec,),
        after_commit=False,
        dont_retry=_FatalError,
    )
    class _EmailJob:
        async def handle(self) -> None:
            return None

    @job(queue="reports", tries=2, debounce_for=3.0, max_wait=15.0)
    async def _build_report(report_id: int) -> None:
        return None

    cls_meta = job_meta(_EmailJob)
    assert isinstance(cls_meta, JobMeta)
    assert cls_meta.name == "emails.send"
    assert cls_meta.queue == "emails"
    assert cls_meta.tries == 5
    assert cls_meta.backoff == (2.0, 10.0)
    assert cls_meta.timeout == 45.0
    assert cls_meta.unique is True
    assert cls_meta.unique_for == 120.0
    assert cls_meta.debounce_for is None
    assert cls_meta.max_wait is None
    assert cls_meta.middleware == (rec,)
    assert cls_meta.after_commit is False
    assert cls_meta.dont_retry == (_FatalError,)

    inst_meta = job_meta(_EmailJob())
    assert inst_meta == cls_meta

    fn_meta = job_meta(_build_report)
    assert fn_meta.queue == "reports"
    assert fn_meta.tries == 2
    assert fn_meta.debounce_for == 3.0
    assert fn_meta.max_wait == 15.0

    with pytest.raises(FrozenInstanceError):
        cls_meta.tries = 10  # ty: ignore[invalid-assignment]
