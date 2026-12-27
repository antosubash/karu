"""Reusable backend-agnostic contract suite for Karu queue drivers."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import suppress
from dataclasses import replace
from typing import Any

from karu.queue.contracts import Failer, JobEnvelope, QueueCounts, Renewer, Sizer, now_ts
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_lapsed_jobs", "contract_queue_driver"]

_TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
_REQUEST_ID = "contract-request"


def _make_envelope(
    queue: str, name: str, payload: dict[str, Any], delay: float = 0.0
) -> JobEnvelope:
    now = now_ts()
    return JobEnvelope(
        id=uuid.uuid4().hex,
        job_name=name,
        payload=payload,
        queue=queue,
        available_at=now + delay if delay > 0 else now,
        created_at=now,
        traceparent=_TRACEPARENT,
        request_id=_REQUEST_ID,
    )


async def contract_queue_driver(driver: Any, *, queue: str = "contract_q") -> None:
    """Exercise ``Driver`` (+ optional ``Sizer``): push/pop/ack/release/size/clear/delayed.

    ``Renewer``, ``waiting_since()``, ``counts()``, ``latest_failed()`` and ``failed_count()``
    are checked too if the driver has them.
    """
    other_queue = f"{queue}_other"
    if isinstance(driver, Sizer):
        await driver.clear(queue)
        await driver.clear(other_queue)

    try:
        # Empty queue returns None
        check(await driver.pop([queue]) is None, "pop() on empty queue must return None")

        # Push & size
        env1 = _make_envelope(queue, "contract.job", {"seq": 1})
        env2 = _make_envelope(queue, "contract.job", {"seq": 2})
        await driver.push(env1)
        await driver.push(env2)
        if isinstance(driver, Sizer):
            check(await driver.size(queue) == 2, "size() must report 2 after pushing 2 jobs")

        # Pop & ack first job
        popped1 = await driver.pop([queue])
        if popped1 is None:
            raise AssertionError("pop() must return first pushed job")
        receipt1, got1 = popped1
        check(got1.job_name == "contract.job", f"unexpected job_name: {got1.job_name!r}")
        check(got1.payload in ({"seq": 1}, {"seq": 2}), f"unexpected payload: {got1.payload!r}")
        check(got1.traceparent == _TRACEPARENT, "pop() must return the job's traceparent")
        check(got1.request_id == _REQUEST_ID, "pop() must return the job's request_id")
        check(got1.attempts >= 1, f"attempts must be >= 1 after pop(), got {got1.attempts}")
        if isinstance(driver, Renewer):
            check(driver.retry_after > 0, "retry_after must be positive")
            check(await driver.renew(receipt1) is True, "renew() must return True while reserved")
        check(await driver.ack(receipt1) is True, "ack() must return True while reserved")
        check(
            await driver.ack(receipt1) is False,
            "ack() must return False when the reservation is gone",
        )
        if isinstance(driver, Renewer):
            check(
                await driver.renew(receipt1) is False,
                "renew() must return False when the reservation is gone",
            )

        # Pop second job & release it back to the queue
        popped2 = await driver.pop([queue])
        if popped2 is None:
            raise AssertionError("pop() must return second pushed job")
        receipt2, got2 = popped2
        check(got2.payload != got1.payload, "second pop() returned duplicate of acked job")
        first_attempts = got2.attempts
        changed = replace(got2, unknown_since=12.5)
        check(
            await driver.release(receipt2, changed, delay=0.0) is True,
            "release() must return True while reserved",
        )
        check(
            await driver.release(receipt2, got2, delay=0.0) is False,
            "release() must return False when the reservation is gone",
        )

        # Re-pop released job and ack it
        popped_again = await driver.pop([queue])
        if popped_again is None:
            raise AssertionError("released job must be re-poppable")
        receipt_again, got_again = popped_again
        check(got_again.payload == got2.payload, "released job payload mismatch")
        check(got_again.unknown_since == 12.5, "release() must store the envelope it is given")
        check(
            got_again.attempts > first_attempts,
            f"re-popped job attempts must increase ({got_again.attempts} <= {first_attempts})",
        )
        await driver.ack(receipt_again)
        check(await driver.pop([queue]) is None, "queue must be empty after acking all jobs")

        # An earlier queue goes first, even when a later one has older jobs
        await driver.push(_make_envelope(other_queue, "contract.job", {"from": "other"}))
        await driver.push(_make_envelope(queue, "contract.job", {"from": "first"}))
        for expected in ("first", "other"):
            popped = await driver.pop([queue, other_queue])
            if popped is None:
                raise AssertionError("pop() must look at every queue it is given")
            receipt, got = popped
            check(got.payload == {"from": expected}, "pop() must follow the order of the queues")
            await driver.ack(receipt)

        # Delayed availability
        delayed = _make_envelope(queue, "contract.delayed", {"delayed": True}, delay=0.12)
        await driver.push(delayed)
        check(
            await driver.pop([queue]) is None,
            "delayed job must not be popped before available_at",
        )
        await asyncio.sleep(0.16)
        popped_delayed = await driver.pop([queue])
        if popped_delayed is None:
            raise AssertionError("delayed job must become available after delay elapses")
        receipt_delayed, got_delayed = popped_delayed
        check(got_delayed.payload == {"delayed": True}, "delayed job payload mismatch")
        await driver.ack(receipt_delayed)

        if hasattr(driver, "waiting_since"):
            await _check_waiting_since(driver, queue, other_queue)

        if hasattr(driver, "counts"):
            await _check_counts(driver, queue)

        if isinstance(driver, Failer) and hasattr(driver, "latest_failed"):
            await _check_latest_failed(driver, queue)

        # Clear (when driver implements Sizer)
        if isinstance(driver, Sizer):
            await driver.push(_make_envelope(queue, "contract.clear", {"n": 1}))
            await driver.push(_make_envelope(queue, "contract.clear", {"n": 2}))
            check(await driver.size(queue) == 2, "size() before clear() must be 2")
            removed = await driver.clear(queue)
            check(removed >= 2, f"clear() must remove at least 2 jobs, got {removed}")
            check(await driver.size(queue) == 0, "size() after clear() must be 0")
            check(await driver.pop([queue]) is None, "pop() after clear() must return None")
    finally:
        if isinstance(driver, Sizer):
            with suppress(Exception):
                await driver.clear(queue)
                await driver.clear(other_queue)


async def contract_lapsed_jobs(driver: Any, *, queue: str = "contract_lapse") -> None:
    """Check that jobs of dead workers wait from the time when their reservation lapsed.

    Give it a driver with ``waiting_since()`` and an empty queue, whose reservations lapse within
    a second, because this waits for them.
    """
    for number in range(2):
        job = _make_envelope(queue, "contract.lapse", {"n": number})
        await driver.push(replace(job, available_at=1.0))
    check(await driver.waiting_since() == {queue: 1.0}, "waiting_since() must be the job's time")
    earliest = now_ts() + driver.retry_after
    for _job in range(2):
        check(await driver.pop([queue]) is not None, "pop() must return both jobs")
    latest = now_ts() + driver.retry_after
    check(await driver.waiting_since() == {}, "waiting_since() must leave out running jobs")
    await asyncio.sleep(latest - now_ts() + 0.05)
    if hasattr(driver, "counts"):
        counts = (await driver.counts()).get(queue)
        check(
            counts == QueueCounts(waiting=2), f"counts() must have lapsed jobs wait, not {counts}"
        )
    since = (await driver.waiting_since()).get(queue, 0.0)
    check(
        earliest <= since <= latest, f"waiting_since() must be the time of the lapse, not {since}"
    )
    # This takes back both jobs, and leaves one.
    check(await driver.pop([queue]) is not None, "pop() must return a job whose worker died")
    since = (await driver.waiting_since()).get(queue, 0.0)
    check(earliest <= since <= latest, f"waiting_since() must stay the lapse's time, not {since}")


async def _check_counts(driver: Any, queue: str) -> None:
    check(queue not in await driver.counts(), "counts() must leave out queues without jobs")
    for number in range(3):
        await driver.push(_make_envelope(queue, "contract.counts", {"n": number}))
    await driver.push(_make_envelope(queue, "contract.counts", {}, delay=60.0))
    popped = await driver.pop([queue])
    if popped is None:
        raise AssertionError("pop() must return a waiting job")
    counts = (await driver.counts()).get(queue)
    check(counts == QueueCounts(waiting=2, delayed=1, running=1), f"counts() returned {counts}")
    await driver.ack(popped[0])
    if isinstance(driver, Sizer):
        await driver.clear(queue)


async def _check_waiting_since(driver: Any, queue: str, other_queue: str) -> None:
    check(queue not in await driver.waiting_since(), "waiting_since() must leave out empty queues")
    await driver.push(_make_envelope(queue, "contract.later", {}, delay=0.3))
    waiting = await driver.waiting_since()
    check(queue not in waiting, "waiting_since() must leave out jobs that aren't due yet")
    first = _make_envelope(other_queue, "contract.waits", {"n": 1})
    await driver.push(first)
    await asyncio.sleep(0.01)
    await driver.push(_make_envelope(other_queue, "contract.waits", {"n": 2}))
    since = (await driver.waiting_since()).get(other_queue)
    check(since == first.available_at, f"waiting_since() must be the first job's, not {since}")
    await asyncio.sleep(0.3)
    check(queue in await driver.waiting_since(), "waiting_since() must have a job that became due")
    for name in (queue, other_queue, other_queue):
        popped = await driver.pop([name])
        if popped is None:
            raise AssertionError("pop() must return the job that waited")
        waiting = await driver.waiting_since()
        check(name == other_queue or name not in waiting, "waiting_since() must skip running jobs")
        await driver.ack(popped[0])
    check(other_queue not in await driver.waiting_since(), "waiting_since() must forget done jobs")


async def _check_latest_failed(driver: Any, queue: str) -> None:
    uuids: list[str] = []
    for number in range(2):
        await driver.push(_make_envelope(queue, "contract.failed", {"n": number}))
        popped = await driver.pop([queue])
        if popped is None:
            raise AssertionError("pop() must return the job that is going to fail")
        uuids.append(await driver.fail(*popped, ValueError("contract"), connection="contract"))
        await asyncio.sleep(0.01)
    older, newer = uuids
    if hasattr(driver, "failed_count"):
        stored = len(await driver.failed_jobs())
        check(await driver.failed_count() == stored, "failed_count() must count the failed jobs")
    both = [record["uuid"] for record in await driver.latest_failed(2)]
    check(both == [newer, older], "latest_failed() must return the newest first")
    one = [record["uuid"] for record in await driver.latest_failed(1)]
    check(one == [newer], "latest_failed() must return no more than its limit")
    await driver.forget_failed(newer)
    left = [record["uuid"] for record in await driver.latest_failed(1)]
    check(left == [older], "latest_failed() must leave out a forgotten job")
    await driver.forget_failed(older)
