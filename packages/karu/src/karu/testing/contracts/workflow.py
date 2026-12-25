"""Reusable backend-agnostic contract suite for Karu durable workflow stores."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from karu.testing.contracts._helpers import require_capability as check
from karu.workflow.types import WorkflowError, WorkflowLeaseLostError

__all__ = ["contract_workflow_store"]


async def contract_workflow_store(store: Any) -> None:
    """Exercise ``WorkflowStore``: runs, atomic claim, leases, events, signals, statuses, upkeep."""
    base_time = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    run_id = f"wf-{uuid.uuid4().hex[:12]}"
    child_id = f"wf-child-{uuid.uuid4().hex[:12]}"

    # Missing run returns None
    check(await store.get_run(run_id) is None, "get_run() on missing run must return None")

    # Create run & retrieve
    created = await store.create_run(
        run_id=run_id,
        name="contract.order",
        payload={"order_id": 42, "items": ["a", "b"]},
        queue="priority",
        now=base_time,
    )
    check(created.id == run_id, "create_run() must preserve run_id")
    check(created.status == "pending", f"initial status must be pending, got {created.status!r}")
    check(created.payload == {"order_id": 42, "items": ["a", "b"]}, "payload mismatch")
    check(created.queue == "priority", f"create_run() must preserve queue, got {created.queue!r}")

    fetched = await store.get_run(run_id)
    check(fetched is not None and fetched.id == run_id, "get_run() must return created run")
    check(fetched is not None and fetched.queue == "priority", "get_run() must preserve queue")

    # Duplicate create_run raises WorkflowError
    try:
        await store.create_run(run_id=run_id, name="contract.order", payload={}, now=base_time)
    except WorkflowError:
        pass
    else:
        raise AssertionError("duplicate create_run() must raise WorkflowError")

    # Atomic claim_run succeeds once, second claim returns None while running
    claimed = await store.claim_run(run_id, expected_statuses=("pending", "waiting"), now=base_time)
    check(claimed is not None and claimed.status == "running", "first claim_run() must succeed")
    second_claim = await store.claim_run(
        run_id, expected_statuses=("pending", "waiting"), now=base_time
    )
    check(second_claim is None, "second concurrent claim_run() on running run must return None")

    await _check_leases(store, base_time)

    # Idempotent record_event + lazy decode_payload()
    ev1 = await store.record_event(run_id, "step", "charge", {"tx": "tx_1"}, now=base_time)
    ev1_dup = await store.record_event(
        run_id, "step", "charge", {"tx": "tx_DIFFERENT"}, now=base_time + timedelta(seconds=1)
    )
    check(
        ev1_dup.seq == ev1.seq, "duplicate record_event() must be idempotent and keep original seq"
    )
    check(
        ev1_dup.decode_payload() == {"tx": "tx_1"},
        "duplicate record_event() must preserve original payload",
    )

    ev2 = await store.record_event(
        run_id, "now", "now:1", base_time.isoformat(), now=base_time + timedelta(seconds=2)
    )
    events = await store.list_events(run_id)
    check([e.key for e in events] == ["charge", "now:1"], f"unexpected event order: {events!r}")
    check(events[0].seq < events[1].seq, "events must be ordered by ascending seq")
    check(ev2.decode_payload() == base_time.isoformat(), "lazy decode_payload() mismatch")

    # Signals: missing -> (False, None); has_pending_signal & FIFO consumption
    check(
        await store.has_pending_signal(run_id, "approved") is False,
        "has_pending_signal() must be False when no signals exist",
    )
    found, val = await store.consume_signal(run_id, "approved")
    check(found is False and val is None, "missing signal must return (False, None)")
    await store.record_signal(run_id, "approved", {"by": "alice"}, now=base_time)
    await store.record_signal(
        run_id, "approved", {"by": "bob"}, now=base_time + timedelta(seconds=1)
    )
    check(
        await store.has_pending_signal(run_id, "approved") is True,
        "has_pending_signal() must be True when unconsumed signals exist",
    )
    found1, val1 = await store.consume_signal(run_id, "approved")
    found2, val2 = await store.consume_signal(run_id, "approved")
    found3, val3 = await store.consume_signal(run_id, "approved")
    check(found1 is True and val1 == {"by": "alice"}, f"first signal mismatch: {(found1, val1)!r}")
    check(found2 is True and val2 == {"by": "bob"}, f"second signal mismatch: {(found2, val2)!r}")
    check(found3 is False and val3 is None, "exhausted signals must return (False, None)")
    check(
        await store.has_pending_signal(run_id, "approved") is False,
        "has_pending_signal() must be False after all signals are consumed",
    )

    # drain_signals: empty returns []; queued signals drained in FIFO order and cleared
    check(await store.drain_signals(run_id, "batch") == [], "empty drain_signals() must return []")
    await store.record_signal(run_id, "batch", {"seq": 1}, now=base_time)
    await store.record_signal(run_id, "batch", {"seq": 2}, now=base_time + timedelta(seconds=1))
    await store.record_signal(run_id, "batch", {"seq": 3}, now=base_time + timedelta(seconds=2))
    drained = await store.drain_signals(run_id, "batch")
    check(
        drained == [{"seq": 1}, {"seq": 2}, {"seq": 3}],
        f"drain_signals() FIFO mismatch: {drained!r}",
    )
    check(
        await store.drain_signals(run_id, "batch") == [],
        "drain_signals() must leave no remaining pending signals",
    )
    check(
        await store.has_pending_signal(run_id, "batch") is False,
        "has_pending_signal() must be False after drain_signals()",
    )

    # Waiting transition & wake_at/waiting_signal persistence
    wake_time = base_time + timedelta(minutes=5)
    waiting = await store.transition_status(
        run_id,
        "waiting",
        expected_statuses=("running",),
        wake_at=wake_time,
        waiting_signal="confirm",
        now=base_time + timedelta(seconds=3),
    )
    check(waiting.status == "waiting", "status must update to waiting")
    check(waiting.waiting_signal == "confirm", "waiting_signal mismatch")
    check(waiting.wake_at == wake_time, "wake_at mismatch")

    # Claiming a waiting run clears wake_at and waiting_signal
    reclaimed = await store.claim_run(run_id, expected_statuses=("waiting",), now=wake_time)
    check(reclaimed is not None and reclaimed.status == "running", "re-claim of waiting run failed")
    check(
        reclaimed.wake_at is None and reclaimed.waiting_signal is None,
        "claim must clear wait fields",
    )

    # Child run & status filtering via list_runs
    child = await store.create_run(
        run_id=child_id,
        name="contract.child",
        payload={"step": 1},
        parent_run_id=run_id,
        now=base_time + timedelta(seconds=5),
    )
    check(child.parent_run_id == run_id, "parent_run_id must be persisted")

    completed = await store.transition_status(
        run_id,
        "completed",
        expected_statuses=("running",),
        result={"ok": True, "count": 2},
        now=base_time + timedelta(seconds=10),
    )
    check(completed.status == "completed", "completed transition failed")
    check(completed.result == {"ok": True, "count": 2}, "result mismatch")
    check(completed.completed_at is not None, "completed_at must be set on terminal status")

    # Conditional transition_status refuses mismatched status
    no_op = await store.transition_status(
        run_id,
        "cancelled",
        expected_statuses=("pending", "running", "waiting"),
        now=base_time + timedelta(seconds=11),
    )
    check(no_op is None, "transition_status() must return None when expected status mismatches")

    completed_runs = await store.list_runs(status="completed", limit=20)
    check(any(r.id == run_id for r in completed_runs), "list_runs(status='completed') missing run")
    pending_runs = await store.list_runs(status="pending", limit=20)
    check(any(r.id == child_id for r in pending_runs), "list_runs(status='pending') missing child")

    count = await store.count_runs(status="pending", workflow_name="contract.child")
    check(count == 1, f"count_runs() must filter by status and name, and returned {count}")
    child = await store.get_run(child_id)
    check(child is not None, "get_run() missing child")
    for since, expected in ((child.updated_at, 1), (child.updated_at + timedelta(seconds=1), 0)):
        count = await store.count_runs(workflow_name="contract.child", updated_since=since)
        check(count == expected, f"count_runs(updated_since=...) returned {count}")

    # workflow_name filtering & offset pagination
    named_runs = await store.list_runs(workflow_name="contract.child", limit=20)
    check(
        [r.id for r in named_runs] == [child_id],
        f"list_runs(workflow_name=...) mismatch: {named_runs!r}",
    )
    all_two = await store.list_runs(limit=10)
    offset_one = await store.list_runs(limit=10, offset=1)
    check(
        len(all_two) >= 2 and offset_one == all_two[1:],
        f"list_runs(offset=1) mismatch: all={all_two!r}, offset={offset_one!r}",
    )

    missing = await store.transition_status(
        "missing-workflow-run-id", "cancelled", expected_statuses=("pending",)
    )
    check(missing is None, "transition_status() on missing run must return None")

    await _check_stranded(store, base_time)
    await _check_pruning(store, base_time)


async def _check_leases(store: Any, base_time: datetime) -> None:
    """A dead worker's run can be claimed again, and its old lease can no longer write to it."""
    run_id = f"wf-lease-{uuid.uuid4().hex[:12]}"
    await store.create_run(run_id=run_id, name="contract.lease", payload={}, now=base_time)
    first = await store.claim_run(run_id, lease_seconds=60, now=base_time)
    check(first is not None and bool(first.lease_token), "claim_run() must return a lease_token")
    check(first.leased_until == base_time + timedelta(seconds=60), "leased_until mismatch")

    renewed = await store.renew_lease(
        run_id, first.lease_token, lease_seconds=60, now=base_time + timedelta(seconds=30)
    )
    check(renewed == "running", "renew_lease() must return the status of the run it holds")
    early = await store.claim_run(run_id, now=base_time + timedelta(seconds=89))
    check(early is None, "claim_run() must respect a renewed lease")
    second = await store.claim_run(run_id, now=base_time + timedelta(seconds=90))
    check(second is not None, "claim_run() must claim a running run whose lease expired")
    check(second.lease_token != first.lease_token, "each claim must get a fresh lease_token")

    check(
        await store.renew_lease(run_id, first.lease_token, now=base_time) is None,
        "renew_lease() must return None for a lost lease",
    )
    stale = await store.transition_status(
        run_id, "completed", expected_statuses=("running",), lease_token=first.lease_token
    )
    check(stale is None, "transition_status() must ignore a lost lease")
    try:
        await store.record_event(run_id, "step", "late", 1, lease_token=first.lease_token)
    except WorkflowLeaseLostError:
        pass
    else:
        raise AssertionError("record_event() must raise for a lost lease")

    await store.record_signal(run_id, "go", {"n": 1}, now=base_time)
    try:
        await store.consume_signal(run_id, "go", event_key="go:1", lease_token=first.lease_token)
    except WorkflowLeaseLostError:
        pass
    else:
        raise AssertionError("consume_signal() must raise for a lost lease")
    taken = await store.consume_signal(
        run_id, "go", event_key="go:1", lease_token=second.lease_token
    )
    check(taken == (True, {"n": 1}), "consume_signal() must return the signal's payload")
    await store.record_signal(run_id, "go", {"n": 2}, now=base_time)
    again = await store.consume_signal(
        run_id, "go", event_key="go:1", lease_token=second.lease_token
    )
    check(again == taken, "consume_signal() must repeat the signal recorded under event_key")
    check(await store.has_pending_signal(run_id, "go"), "a repeated read must take no signal")
    events = await store.list_events(run_id)
    check(
        [(e.kind, e.key, e.decode_payload()) for e in events]
        == [("signal", "go:1", {"payload": {"n": 1}})],
        "consume_signal(event_key=...) must record the signal in the history",
    )

    await store.record_signal(run_id, "batch", 1, now=base_time)
    await store.record_signal(run_id, "batch", 2, now=base_time)
    try:
        await store.drain_signals(run_id, "batch", event_key="b:1", lease_token=first.lease_token)
    except WorkflowLeaseLostError:
        pass
    else:
        raise AssertionError("drain_signals() must raise for a lost lease")
    for event_key, expected in (("b:1", [1, 2]), ("b:1", [1, 2]), ("b:2", [])):
        batch = await store.drain_signals(
            run_id, "batch", event_key=event_key, lease_token=second.lease_token
        )
        check(batch == expected, "a lost lease must not take signals from drain_signals()")
    check(
        [(e.kind, e.key, e.decode_payload()) for e in (await store.list_events(run_id))[1:]]
        == [("signal_drain", "b:1", [1, 2]), ("signal_drain", "b:2", [])],
        "drain_signals(event_key=...) must record the batch in the history",
    )

    (await store.get_run(run_id)).payload["changed"] = True
    check((await store.get_run(run_id)).payload == {}, "a returned payload must be a copy")

    waiting = await store.transition_status(
        run_id, "waiting", expected_statuses=("running",), lease_token=second.lease_token
    )
    check(
        waiting is not None and waiting.lease_token is None and waiting.leased_until is None,
        "a suspended run must give up its lease",
    )

    third = await store.claim_run(run_id, now=base_time)
    check(third is not None, "claim_run() must claim a waiting run")
    cancelled = await store.transition_status(run_id, "cancelled", expected_statuses=("running",))
    check(
        cancelled is not None and cancelled.leased_until == third.leased_until,
        "a cancelled run must stay leased while its worker finishes a step",
    )
    check(
        await store.renew_lease(run_id, third.lease_token, now=base_time) == "cancelled",
        "renew_lease() must tell that the run was cancelled",
    )
    in_flight = await store.record_event(run_id, "step", "last", 1, lease_token=third.lease_token)
    check(in_flight.decode_payload() == 1, "a cancelled run must save the step still in flight")


async def _check_stranded(store: Any, start: datetime) -> None:
    """Runs that should have continued by now are listed; the others are not."""
    due = start + timedelta(minutes=10)
    prefix = f"wf-stranded-{uuid.uuid4().hex[:12]}"

    async def _run(
        name: str,
        status: str = "pending",
        *,
        at: datetime = start,
        parent: str | None = None,
        **changes: Any,
    ) -> None:
        run_id = f"{prefix}-{name}"
        parent_id = None if parent is None else f"{prefix}-{parent}"
        await store.create_run(
            run_id=run_id, name="contract.upkeep", payload={}, parent_run_id=parent_id, now=at
        )
        if status == "running":
            await store.claim_run(run_id, now=at, **changes)
        elif status != "pending":
            await store.transition_status(
                run_id, status, expected_statuses=("pending",), now=at, **changes
            )

    async def _stranded() -> set[str]:
        found = await store.list_stranded(overdue_since=due)
        return {r.id.removeprefix(f"{prefix}-") for r in found if r.id.startswith(prefix)}

    later = due + timedelta(minutes=1)
    await _run("pending")
    await _run("new", at=later)
    await _run("dead-worker", "running", lease_seconds=60)
    await _run("live-worker", "running", lease_seconds=3600)
    await _run("timer-due", "waiting", wake_at=due)
    await _run("timer-later", "waiting", wake_at=later)
    await _run("signal-arrived", "waiting", waiting_signal="go")
    await _run("signal-missing", "waiting", waiting_signal="go", wake_at=later)
    await store.record_signal(f"{prefix}-signal-arrived", "go", 1, now=start)
    await store.record_signal(f"{prefix}-signal-missing", "other", 1, now=start)
    await _run("child-done", "waiting")
    await _run("c1", "completed", parent="child-done")
    await _run("child-busy", "waiting")
    await _run("c2", "completed", parent="child-busy")
    await _run("c3", "waiting", parent="child-busy", wake_at=later)
    await _run("finished", "failed")

    expected = {"pending", "dead-worker", "timer-due", "signal-arrived", "child-done"}
    found = await _stranded()
    check(found == expected, f"list_stranded() returned {sorted(found)}, not {sorted(expected)}")
    check(
        len(await store.list_stranded(overdue_since=due, limit=2)) == 2,
        "list_stranded() must honour its limit",
    )
    await store.transition_status(
        f"{prefix}-timer-due", "waiting", expected_statuses=("waiting",), now=later
    )
    check("timer-due" not in await _stranded(), "list_stranded() must skip recently updated runs")


async def _check_pruning(store: Any, start: datetime) -> None:
    """Old finished runs go with their data, but a child stays while its parent is stored."""
    prefix = f"wf-prune-{uuid.uuid4().hex[:12]}"
    # Far in the past, so that pruning leaves the other checks' runs alone.
    old = start - timedelta(days=3650)
    cutoff = old + timedelta(days=1)

    async def _run(name: str, status: str, parent: str | None = None, at: datetime = old) -> None:
        run_id = f"{prefix}-{name}"
        await store.create_run(
            run_id=run_id,
            name="contract.upkeep",
            payload={},
            parent_run_id=None if parent is None else f"{prefix}-{parent}",
            now=at,
        )
        await store.record_event(run_id, "step", "one", 1, now=at)
        await store.record_signal(run_id, "unread", 1, now=at)
        await store.transition_status(run_id, status, expected_statuses=("pending",), now=at)

    async def _left() -> set[str]:
        names = ("old", "recent", "active", "child", "grandchild", "top", "nested", "deep")
        return {name for name in names if await store.get_run(f"{prefix}-{name}") is not None}

    await _run("old", "failed")
    await _run("recent", "completed", at=cutoff + timedelta(hours=1))
    await _run("active", "waiting")
    await _run("child", "completed", parent="active")
    await _run("grandchild", "completed", parent="child")
    await _run("top", "completed")
    await _run("nested", "completed", parent="top")
    await _run("deep", "cancelled", parent="nested")

    removed = await store.prune_runs(finished_before=cutoff)
    left = await _left()
    check(left == {"recent", "active", "child", "grandchild"}, f"prune_runs() kept {sorted(left)}")
    check(removed == 4, f"prune_runs() must return the number of deleted runs, got {removed}")
    check(await store.list_events(f"{prefix}-old") == [], "prune_runs() must delete history")
    check(
        await store.has_pending_signal(f"{prefix}-old", "unread") is False,
        "prune_runs() must delete signals",
    )
    check(len(await store.list_events(f"{prefix}-child")) == 1, "kept runs keep their history")

    await store.transition_status(
        f"{prefix}-active", "completed", expected_statuses=("waiting",), now=old
    )
    check(await store.prune_runs(finished_before=cutoff) == 3, "a family goes once its root does")
