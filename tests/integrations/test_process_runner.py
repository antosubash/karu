"""Timeouts and output callbacks of supervised subprocesses."""

from __future__ import annotations

import sys
import time

import pytest

from karu.process import PendingProcess, ProcessTimeoutError

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="uses a POSIX shell")


@pytest.mark.parametrize("limit", ["timeout", "idle_timeout"])
async def test_timeouts_cover_a_background_child_that_holds_the_output(limit: str) -> None:
    process = getattr(PendingProcess(), limit)(0.3)
    started = time.monotonic()
    with pytest.raises(ProcessTimeoutError) as caught:
        await process.shell("echo ready; sleep 20 &")
    assert time.monotonic() - started < 3
    assert caught.value.result.stdout == "ready\n"


async def test_output_postpones_the_idle_timeout() -> None:
    process = PendingProcess().idle_timeout(0.6)
    result = await process.shell("for i in 1 2 3 4; do echo $i; sleep 0.25; done")
    assert result.stdout.split() == ["1", "2", "3", "4"]
    with pytest.raises(ProcessTimeoutError, match=r"idle timeout of 0\.2s"):
        await PendingProcess().idle_timeout(0.2).run(["sleep", "20"])


@pytest.mark.parametrize("error", [ValueError("bad line"), TimeoutError("callback timed out")])
async def test_a_failing_callback_stops_the_process(error: Exception) -> None:
    def callback(_text: str) -> None:
        raise error

    started = time.monotonic()
    with pytest.raises(type(error)) as caught:
        await PendingProcess().timeout(15).on_stdout(callback).shell("echo hi; sleep 20")
    assert caught.value is error
    assert time.monotonic() - started < 3
