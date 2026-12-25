"""Reusable backend-agnostic contract suite for Karu queue drivers."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import suppress
from typing import Any

from karu.queue.contracts import Failer, JobEnvelope, Renewer, Sizer, now_ts
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_queue_driver"]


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
    )


async def contract_queue_driver(driver: Any, *, queue: str = "contract_q") -> None:
    """Exercise ``Driver`` (+ optional ``Sizer``): push/pop/ack/release/size/clear/delayed.

    ``Renewer`` and ``latest_failed()`` are checked too when the driver has them.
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
        check(
            await driver.release(receipt2, got2, delay=0.0) is True,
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
    both = [record["uuid"] for record in await driver.latest_failed(2)]
    check(both == [newer, older], "latest_failed() must return the newest first")
    one = [record["uuid"] for record in await driver.latest_failed(1)]
    check(one == [newer], "latest_failed() must return no more than its limit")
    await driver.forget_failed(newer)
    left = [record["uuid"] for record in await driver.latest_failed(1)]
    check(left == [older], "latest_failed() must leave out a forgotten job")
    await driver.forget_failed(older)
