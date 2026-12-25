"""Errors that a job doesn't try again after, because another try can't help."""

from __future__ import annotations

from typing import Any

import pytest

from karu import App, Options
from karu.config import read_testing_env
from karu.queue import Worker, job

_RAN: list[str] = []


class _RefusedError(Exception):
    pass


class _ForGoodError(_RefusedError):
    pass


@job(tries=5, backoff=0.0, dont_retry=_RefusedError)
async def _call(error: str) -> None:
    _RAN.append(error)
    raise {"refused": _ForGoodError, "busy": ConnectionError}[error]("no")


@job
class _Base:
    tries = 5
    backoff = 0.0
    dont_retry = (_RefusedError, KeyError)

    async def handle(self) -> None:
        _RAN.append("class")
        raise KeyError("gone")


@pytest.fixture(autouse=True)
def _forget_runs() -> None:
    _RAN.clear()


async def _work(queued: Any) -> int:
    """Run ``queued`` until it is settled, and return how many failed jobs there are."""
    app = App(Options(env=read_testing_env({"QUEUE_DRIVER": "memory"}), jobs=(_call, _Base)))
    async with app, app.scope():
        await app.queue.dispatch(queued)
        await Worker(app.queue, stop_when_empty=True).run()
        return len(await app.queue.failed_jobs())


async def test_a_permanent_error_fails_the_job_on_its_first_try() -> None:
    assert await _work(_call(error="refused")) == 1
    assert _RAN == ["refused"]


async def test_other_errors_still_use_every_try() -> None:
    assert await _work(_call(error="busy")) == 1
    assert _RAN == ["busy"] * 5


async def test_a_job_class_can_name_its_permanent_errors() -> None:
    assert await _work(_Base()) == 1
    assert _RAN == ["class"]


@pytest.mark.parametrize("wrong", ["ValueError", ("ValueError",), (ValueError("x"),), int])
def test_only_exception_classes_are_accepted(wrong: Any) -> None:
    with pytest.raises(TypeError, match="dont_retry"):
        job(dont_retry=wrong)(_call)
