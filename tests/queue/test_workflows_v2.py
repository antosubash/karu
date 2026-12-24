"""Tests for Workflow v2 primitives: retries/fatal, parallel, Inbox[T], claim tokens, RunSummary."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

import karu
from karu import App, Options
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.queue import MemoryDriver, Worker
from karu.testing import TestClient
from karu.tracing import RecordingTracer
from karu.workflow import (
    ClaimTokenPayload,
    FatalStepError,
    InvalidClaimTokenError,
    RunFilter,
    RunSummary,
    Workflow,
    WorkflowContext,
    WorkflowError,
    fatal,
    workflows_migration,
)


async def _make_app(
    tmp_path: Path,
    store_kind: str,
    workflows: tuple[type[Any], ...],
    *,
    env_extra: dict[str, str] | None = None,
    tracer: Any = None,
) -> tuple[App, MemoryDriver]:
    db_path = tmp_path / f"wf_v2_{store_kind}.db"
    env_overrides: dict[str, str] = {
        "DB_URL": f"sqlite+aiosqlite:///{db_path}",
        "QUEUE_DRIVER": "memory",
        "WORKFLOW_STORE": store_kind,
    }
    if env_extra:
        env_overrides.update(env_extra)
    mem_driver = MemoryDriver()
    app = App(
        Options(
            env=read_testing_env(env_overrides),
            migrations=(workflows_migration(),) if store_kind == "database" else (),
            workflows=workflows,
            queue_connections={"memory": mem_driver},
            tracer=tracer,
        )
    )
    if store_kind == "database":
        await app.migrator().run()
    return app, mem_driver


async def _drain_worker(app: App, *, queues: tuple[str, ...] = ("default",)) -> int:
    worker = Worker(app.queue, queues=queues, stop_when_empty=True, log_jobs=False)
    return await worker.run()


# --- 1. Per-step retries, backoff, timeout, and fatal() ---


async def test_step_retries_succeeds_on_third_attempt_and_records_span_attempts(
    tmp_path: Path,
) -> None:
    calls = 0

    class FlakyWorkflow(Workflow):
        name = "v2.flaky"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            _ = payload

            async def _flaky() -> str:
                nonlocal calls
                calls += 1
                if calls < 3:
                    raise RuntimeError(f"transient #{calls}")
                return "recovered"

            return await ctx.step("flaky_op", _flaky, tries=3, backoff=[0.0, 0.001])

    tracer = RecordingTracer()
    app, mem_drv = await _make_app(tmp_path, "memory", (FlakyWorkflow,), tracer=tracer)
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                rid = await karu.workflow.start(FlakyWorkflow)
                await _drain_worker(app)
                run = await karu.workflow.status(rid)
                assert run.status == "completed"
                assert run.result == "recovered"
                assert calls == 3

                step_spans = [s for s in tracer.spans if s.name == "workflow.step"]
                assert len(step_spans) == 1
                assert step_spans[0].attributes["karu.workflow.step.attempts"] == 3
                assert step_spans[0].exceptions == []
    finally:
        await app.close()


async def test_step_timeout_and_fatal_abort_without_retry(tmp_path: Path) -> None:
    fatal_calls = 0
    top_fatal_calls = 0
    timeout_calls = 0

    class ControlsWorkflow(Workflow):
        name = "v2.controls"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            mode = payload["mode"]
            if mode == "ctx_fatal":

                async def _die() -> None:
                    nonlocal fatal_calls
                    fatal_calls += 1
                    ctx.fatal("unrecoverable card decline")

                return await ctx.step("charge", _die, tries=5, backoff=0.01)

            if mode == "top_fatal":

                def _die_top() -> None:
                    nonlocal top_fatal_calls
                    top_fatal_calls += 1
                    fatal("hard failure")

                return await ctx.step("charge_top", _die_top, tries=4)

            if mode == "timeout":

                async def _slow() -> str:
                    nonlocal timeout_calls
                    timeout_calls += 1
                    await asyncio.sleep(0.5)
                    return "late"

                return await ctx.step("slow_call", _slow, tries=2, timeout=0.01)

            if mode == "bad_tries":
                return await ctx.step("bad", lambda: 1, tries=0)

            return "ok"

    tracer = RecordingTracer()
    app, mem_drv = await _make_app(tmp_path, "memory", (ControlsWorkflow,), tracer=tracer)
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                rid_fatal = await karu.workflow.start(ControlsWorkflow, {"mode": "ctx_fatal"})
                await _drain_worker(app)
                run_fatal = await karu.workflow.status(rid_fatal)
                assert run_fatal.status == "failed"
                assert "FatalStepError" in (run_fatal.error or "")
                assert "unrecoverable card decline" in (run_fatal.error or "")
                assert fatal_calls == 1

                rid_top = await karu.workflow.start(ControlsWorkflow, {"mode": "top_fatal"})
                await _drain_worker(app)
                run_top = await karu.workflow.status(rid_top)
                assert run_top.status == "failed"
                assert "FatalStepError" in (run_top.error or "")
                assert top_fatal_calls == 1

                rid_to = await karu.workflow.start(ControlsWorkflow, {"mode": "timeout"})
                await _drain_worker(app)
                run_to = await karu.workflow.status(rid_to)
                assert run_to.status == "failed"
                assert "TimeoutError" in (run_to.error or "")
                assert timeout_calls == 2

                rid_bad = await karu.workflow.start(ControlsWorkflow, {"mode": "bad_tries"})
                await _drain_worker(app)
                run_bad = await karu.workflow.status(rid_bad)
                assert run_bad.status == "failed"
                assert "ValueError" in (run_bad.error or "")

                # Verify FatalStepError recorded on span with attempts == 1
                fatal_span = next(
                    s
                    for s in tracer.spans
                    if s.name == "workflow.step" and s.attributes["karu.workflow.step"] == "charge"
                )
                assert fatal_span.attributes["karu.workflow.step.attempts"] == 1
                assert len(fatal_span.exceptions) == 1
                assert isinstance(fatal_span.exceptions[0], FatalStepError)
    finally:
        await app.close()


# --- 2. ctx.parallel() concurrent fan-out & deterministic replay ---


@pytest.mark.parametrize("store_kind", ["memory", "database"])
async def test_parallel_concurrent_order_and_replay_caching(
    tmp_path: Path, store_kind: str
) -> None:
    a_calls = 0
    b_calls = 0
    a_started = asyncio.Event()
    b_started = asyncio.Event()

    class FanOutWorkflow(Workflow):
        name = "v2.fanout"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            _ = payload

            async def _branch_a() -> str:
                nonlocal a_calls
                a_calls += 1
                a_started.set()
                # Wait for B to start (proves concurrent execution) and finish after B
                await asyncio.wait_for(b_started.wait(), timeout=2.0)
                await asyncio.sleep(0.02)
                return f"A-{a_calls}"

            async def _branch_b() -> str:
                nonlocal b_calls
                b_calls += 1
                b_started.set()
                await asyncio.wait_for(a_started.wait(), timeout=2.0)
                if b_calls == 1:
                    # Let A finish and persist its step before B fails
                    await asyncio.sleep(0.05)
                    raise RuntimeError("branch B transient failure")
                return f"B-{b_calls}"

            results = await ctx.parallel(_branch_a, ("named_b", _branch_b))
            empty = await ctx.parallel()
            return {"results": results, "empty": empty}

    app, mem_drv = await _make_app(tmp_path, store_kind, (FanOutWorkflow,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                rid = await karu.workflow.start(FanOutWorkflow)
                await _drain_worker(app)

                failed = await karu.workflow.status(rid)
                assert failed.status == "failed"
                assert "branch B transient failure" in (failed.error or "")
                assert a_calls == 1
                assert b_calls == 1

                # Reset events for retry: branch A is cached and MUST NOT run again
                a_started.set()
                b_started.clear()
                await karu.workflow.retry(rid)
                await _drain_worker(app)

                done = await karu.workflow.status(rid)
                assert done.status == "completed"
                assert a_calls == 1  # replayed from step cache
                assert b_calls == 2
                assert done.result == {"results": ["A-1", "B-2"], "empty": []}
    finally:
        await app.close()


async def test_parallel_rejects_suspending_branch(tmp_path: Path) -> None:
    class BadParallelWorkflow(Workflow):
        name = "v2.bad_parallel"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            _ = payload
            return await ctx.parallel(lambda: ctx.sleep(timedelta(seconds=5)))

    app, mem_drv = await _make_app(tmp_path, "memory", (BadParallelWorkflow,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                rid = await karu.workflow.start(BadParallelWorkflow)
                await _drain_worker(app)
                run = await karu.workflow.status(rid)
                assert run.status == "failed"
                assert "cannot suspend" in (run.error or "")
    finally:
        await app.close()


# --- 3. Typed Inbox[T] receive() and drain() ---


class _ApprovalMsg(BaseModel):
    approver: str
    score: int


@pytest.mark.parametrize("store_kind", ["memory", "database"])
async def test_inbox_typed_receive_and_deterministic_drain(tmp_path: Path, store_kind: str) -> None:
    class InboxWorkflow(Workflow):
        name = "v2.inbox"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            _ = payload
            approvals = ctx.inbox("approvals", schema=_ApprovalMsg)
            raw_notes = ctx.inbox("notes")

            first = await approvals.receive(timeout=timedelta(minutes=5))
            # Drain any queued batch notes without suspending, then sleep to force replay
            drained_notes = await raw_notes.drain()
            drained_approvals = await approvals.drain()
            await ctx.sleep(timedelta(seconds=10))
            return {
                "first": {"approver": first.approver, "score": first.score},
                "notes": drained_notes,
                "extra_approvals": [
                    {"approver": m.approver, "score": m.score} for m in drained_approvals
                ],
            }

    app, mem_drv = await _make_app(tmp_path, store_kind, (InboxWorkflow,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                rid = await karu.workflow.start(InboxWorkflow)
                await _drain_worker(app)
                assert (await karu.workflow.status(rid)).status == "waiting"

                # Queue notes and two approvals (including string-to-int coercion)
                await karu.workflow.signal(rid, "notes", "n1")
                await karu.workflow.signal(rid, "notes", "n2")
                await karu.workflow.signal(rid, "approvals", {"approver": "alice", "score": "10"})
                await karu.workflow.signal(rid, "approvals", {"approver": "bob", "score": 20})
                await _drain_worker(app)

                # Now sleeping — travel clock to force full replay of drain()
                assert (await karu.workflow.status(rid)).status == "waiting"
                client.travel(timedelta(seconds=15))
                await _drain_worker(app)

                done = await karu.workflow.status(rid)
                assert done.status == "completed"
                assert done.result == {
                    "first": {"approver": "alice", "score": 10},
                    "notes": ["n1", "n2"],
                    "extra_approvals": [{"approver": "bob", "score": 20}],
                }
    finally:
        await app.close()


# --- 4. Signed resume tokens (claim_token / verify_claim_token / resume_with_token) ---


async def test_claim_token_replay_determinism_verification_tamper_and_expiry(
    tmp_path: Path,
) -> None:
    seen_tokens: list[str] = []

    class TokenWorkflow(Workflow):
        name = "v2.token"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            _ = payload
            token = await ctx.claim_token("confirm", ttl=timedelta(minutes=30))
            seen_tokens.append(token)
            decision = await ctx.wait_for_signal("confirm")
            return {"token": token, "decision": decision}

    app_key = generate_key()
    app, mem_drv = await _make_app(
        tmp_path,
        "memory",
        (TokenWorkflow,),
        env_extra={"APP_KEY": app_key},
    )
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                rid = await karu.workflow.start(TokenWorkflow)
                await _drain_worker(app)
                assert (await karu.workflow.status(rid)).status == "waiting"
                assert len(seen_tokens) == 1
                token = seen_tokens[0]

                # Verify valid token
                claims = karu.workflow.verify_claim_token(token)
                assert isinstance(claims, ClaimTokenPayload)
                assert claims.run_id == rid
                assert claims.signal_name == "confirm"

                # Tampered signature or payload rejected
                parts = token.split(".")
                bad_sig = f"{parts[0]}.{parts[1]}.{'A' * len(parts[2])}"
                with pytest.raises(InvalidClaimTokenError):
                    karu.workflow.verify_claim_token(bad_sig)
                with pytest.raises(InvalidClaimTokenError):
                    karu.workflow.verify_claim_token("not-a-valid-token")

                # Travel 10 minutes (still valid) and resume with token
                client.travel(timedelta(minutes=10))
                resumed = await karu.workflow.resume_with_token(token, {"accepted": True})
                assert resumed.id == rid
                await _drain_worker(app)

                done = await karu.workflow.status(rid)
                assert done.status == "completed"
                assert done.result == {"token": token, "decision": {"accepted": True}}
                # Token was replayed identically from history despite clock travel
                assert len(seen_tokens) == 2
                assert seen_tokens[0] == seen_tokens[1]

                # Travel past 30-minute TTL -> token rejected as expired
                client.travel(timedelta(minutes=25))
                with pytest.raises(InvalidClaimTokenError, match="expired"):
                    karu.workflow.verify_claim_token(token)
                with pytest.raises(InvalidClaimTokenError, match="expired"):
                    await karu.workflow.resume_with_token(token, {"late": True})
    finally:
        await app.close()


async def test_claim_token_fails_closed_without_app_key(tmp_path: Path) -> None:
    class NeedsKeyWorkflow(Workflow):
        name = "v2.needs_key"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            _ = payload
            return await ctx.claim_token("go")

    app, mem_drv = await _make_app(
        tmp_path,
        "memory",
        (NeedsKeyWorkflow,),
        env_extra={"APP_KEY": ""},
    )
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                rid = await karu.workflow.start(NeedsKeyWorkflow)
                await _drain_worker(app)
                run = await karu.workflow.status(rid)
                assert run.status == "failed"
                assert "APP_KEY" in (run.error or "")

                with pytest.raises(WorkflowError, match="APP_KEY"):
                    karu.workflow.verify_claim_token("v1.abc.def")
    finally:
        await app.close()


# --- 5. RunSummary & WorkflowManager.runs(RunFilter) ---


@pytest.mark.parametrize("store_kind", ["memory", "database"])
async def test_manager_runs_filter_and_pagination(tmp_path: Path, store_kind: str) -> None:
    class AlphaWorkflow(Workflow):
        name = "v2.alpha"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            if payload.get("wait"):
                return await ctx.wait_for_signal("go")
            return {"ok": True}

    class BetaWorkflow(Workflow):
        name = "v2.beta"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            _ = ctx, payload
            return {"ok": True}

    app, mem_drv = await _make_app(tmp_path, store_kind, (AlphaWorkflow, BetaWorkflow))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                r1 = await karu.workflow.start(AlphaWorkflow, {"wait": False}, queue="q1")
                client.travel(timedelta(seconds=1))
                r2 = await karu.workflow.start(AlphaWorkflow, {"wait": True}, queue="q1")
                client.travel(timedelta(seconds=1))
                r3 = await karu.workflow.start(BetaWorkflow, {}, queue="q2")
                client.travel(timedelta(seconds=1))
                r4 = await karu.workflow.start(AlphaWorkflow, {"wait": False}, queue="q1")
                await _drain_worker(app, queues=("q1", "q2", "default"))

                all_runs = await karu.workflow.runs()
                assert all(isinstance(s, RunSummary) for s in all_runs)
                assert [s.run_id for s in all_runs] == [r4, r3, r2, r1]

                alpha_only = await app.workflows.runs(RunFilter(workflow_name="v2.alpha"))
                assert [s.run_id for s in alpha_only] == [r4, r2, r1]
                assert all(s.workflow_name == "v2.alpha" for s in alpha_only)

                alpha_completed = await app.workflows.runs(
                    RunFilter(workflow_name="v2.alpha", status="completed")
                )
                assert [s.run_id for s in alpha_completed] == [r4, r1]
                assert all(s.completed_at is not None for s in alpha_completed)

                paged = await app.workflows.runs(RunFilter(limit=2, offset=1))
                assert [s.run_id for s in paged] == [r3, r2]
    finally:
        await app.close()
