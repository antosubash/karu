"""Contract suite for BatchRepository implementations (exactly-once transition claims)."""

from __future__ import annotations

import asyncio
from typing import Any

from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_batch_repository"]


async def contract_batch_repository(store_a: Any, store_b: Any | None = None) -> None:
    """Exercise a BatchRepository; ``store_b`` is a second handle on the same backend.

    Passing two handles that share storage but no in-process state (separate DB pools or
    Redis clients) proves the finish/first-failure transitions are claimed atomically by
    the backend, not by process-local memory.
    """
    other = store_b if store_b is not None else store_a
    cbs = {"then": [{"fn": "x"}]}

    batch = await store_a.create(name="c1", total_jobs=6, options={"callbacks": cbs})
    found = await other.find(batch.id)
    check(found is not None and found.total_jobs == 6, f"find failed: {found!r}")
    check(found is not None and found.options.get("callbacks") == cbs, "options not persisted")

    stores = [store_a, other] * 3
    outcomes = await asyncio.gather(*(s.record_success(batch.id) for s in stores))
    finished = [o for o in outcomes if o is not None and o.finished_now]
    check(len(finished) == 1, f"finished_now must be claimed exactly once, got {len(finished)}")
    final = await store_a.find(batch.id)
    check(final is not None and final.finished() and final.pending_jobs == 0, f"{final!r}")
    late = await other.record_success(batch.id)
    check(late is not None and not late.finished_now, "finish must not be re-claimed")

    strict = await store_a.create(name="c2", total_jobs=4, options={"allow_failures": False})
    fails = await asyncio.gather(
        *(s.record_failure(strict.id, f"job-{i}") for i, s in enumerate(stores[:4]))
    )
    firsts = [o for o in fails if o is not None and o.first_failure]
    done = [o for o in fails if o is not None and o.finished_now]
    check(len(firsts) == 1, f"first_failure must be claimed exactly once, got {len(firsts)}")
    check(len(done) == 1, f"finish after failures must be claimed once, got {len(done)}")
    strict_final = await other.find(strict.id)
    check(
        strict_final is not None
        and strict_final.cancelled()
        and strict_final.failed_jobs == 4
        and sorted(strict_final.failed_job_ids) == [f"job-{i}" for i in range(4)],
        f"bad strict batch state: {strict_final!r}",
    )

    lenient = await store_a.create(name="c3", total_jobs=2, options={"allow_failures": True})
    out = await other.record_failure(lenient.id, "j1")
    check(out is not None and out.first_failure and not out.batch.cancelled(), "lenient cancel")

    empty = await store_a.create(name="c4", total_jobs=0)
    check(empty.finished(), "empty batch must be created finished")

    cancelled = await other.cancel(lenient.id)
    check(cancelled is not None and cancelled.cancelled(), "cancel failed")
    first_ts = cancelled.cancelled_at if cancelled is not None else None
    again = await store_a.cancel(lenient.id)
    check(again is not None and again.cancelled_at == first_ts, "cancel must be idempotent")

    check(await store_a.record_success("missing-batch") is None, "missing batch must be None")
    check(await store_a.delete(batch.id), "delete failed")
    check(await other.find(batch.id) is None, "deleted batch still visible")
