"""Regression and boundary tests for Workflow v2 primitives."""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

import karu
from karu import App, Options
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.queue import MemoryDriver, Worker
from karu.testing import TestClient, fake_workflows
from karu.workflow import (
    InvalidClaimTokenError,
    Workflow,
    WorkflowCancelledError,
    WorkflowContext,
    workflows_migration,
)
from karu.workflow.tokens import sign_claim_token, verify_claim_token_raw


async def _make_app(
    tmp_path: Path,
    workflows: tuple[type[Any], ...],
    *,
    env_extra: dict[str, str] | None = None,
) -> tuple[App, MemoryDriver]:
    db_path = tmp_path / "wf_v2_edge.db"
    env_overrides: dict[str, str] = {
        "DB_URL": f"sqlite+aiosqlite:///{db_path}",
        "QUEUE_DRIVER": "memory",
        "WORKFLOW_STORE": "memory",
    }
    if env_extra:
        env_overrides.update(env_extra)
    mem_driver = MemoryDriver()
    app = App(
        Options(
            env=read_testing_env(env_overrides),
            migrations=(workflows_migration(),),
            workflows=workflows,
            queue_connections={"memory": mem_driver},
        )
    )
    return app, mem_driver


async def _drain_worker(app: App) -> int:
    worker = Worker(app.queue, queues=("default",), stop_when_empty=True, log_jobs=False)
    return await worker.run()


# --- 1. Claim token canonicality, non-ASCII, naive datetimes, expiry boundary, key rotation ---


def test_claim_token_rejects_non_canonical_mac_and_non_ascii_payload() -> None:
    key = b"\x11" * 32
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    expires = now + timedelta(hours=1)
    token = sign_claim_token("run-1", "approve", expires, (key,))
    version, b64_payload, b64_mac = token.split(".")

    # Valid baseline
    claims = verify_claim_token_raw(token, (key,), now=now)
    assert claims.run_id == "run-1"
    assert claims.signal_name == "approve"

    # Non-ASCII payload must raise InvalidClaimTokenError, never UnicodeEncodeError
    with pytest.raises(InvalidClaimTokenError):
        verify_claim_token_raw(f"v1.é.{'A' * 43}", (key,), now=now)

    # Padded MAC, junk/whitespace in MAC, standard base64 chars
    for malformed_mac in (
        f"{b64_mac}=",
        f"{b64_mac}!",
        f"{b64_mac} ",
        f" {b64_mac}",
        b64_mac.replace("-", "+") if "-" in b64_mac else f"{b64_mac}+",
    ):
        with pytest.raises(InvalidClaimTokenError):
            verify_claim_token_raw(f"{version}.{b64_payload}.{malformed_mac}", (key,), now=now)

    # Flip one of the 2 unused trailing bits in the 43rd base64url char of the 32-byte MAC
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    last_idx = alphabet.index(b64_mac[-1])
    flipped_last = alphabet[last_idx ^ 1]
    malleated_mac = b64_mac[:-1] + flipped_last
    assert malleated_mac != b64_mac
    with pytest.raises(InvalidClaimTokenError):
        verify_claim_token_raw(f"{version}.{b64_payload}.{malleated_mac}", (key,), now=now)

    # Tampered payload
    tampered_payload = (
        base64.urlsafe_b64encode(b'{"r":"run-2","s":"approve","e":"2026-06-01T13:00:00+00:00"}')
        .decode("ascii")
        .rstrip("=")
    )
    with pytest.raises(InvalidClaimTokenError):
        verify_claim_token_raw(f"{version}.{tampered_payload}.{b64_mac}", (key,), now=now)

    # Exact expiry boundary (now == expires_at) is expired
    with pytest.raises(InvalidClaimTokenError, match="expired"):
        verify_claim_token_raw(token, (key,), now=expires)

    # Naive datetime normalization for both sign_claim_token and verify_claim_token_raw
    naive_now = datetime(2026, 6, 1, 12, 0, 0)
    naive_exp = datetime(2026, 6, 1, 13, 0, 0)
    naive_token = sign_claim_token("run-naive", "sig", naive_exp, (key,))
    verified = verify_claim_token_raw(naive_token, (key,), now=naive_now)
    assert verified.run_id == "run-naive"
    assert verified.expires_at.tzinfo is not None


async def test_claim_token_key_rotation_and_fake_workflows_and_ttl_validation(
    tmp_path: Path,
) -> None:
    old_key = generate_key()
    new_key = generate_key()
    issued: list[str] = []

    class TokenWf(Workflow):
        name = "v2.edge.token"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            if payload.get("bad_ttl") is not None:
                raw_ttl = payload["bad_ttl"]
                ttl_val = timedelta(seconds=0) if raw_ttl == "zero_td" else raw_ttl
                await ctx.claim_token("go", ttl=ttl_val)
            tok = await ctx.claim_token("go", ttl=timedelta(hours=2))
            issued.append(tok)
            return await ctx.wait_for_signal("go")

    # Sign with old_key
    app_old, mem_old = await _make_app(tmp_path, (TokenWf,), env_extra={"APP_KEY": old_key})
    try:
        async with TestClient(app_old) as client:
            mem_old._clock = app_old.clock
            async with client.scope():
                rid = await karu.workflow.start(TokenWf)
                await _drain_worker(app_old)
                assert len(issued) == 1
                tok = issued[0]

                # Non-positive ttl rejected
                for bad in (0, -5, "zero_td"):
                    bad_rid = await karu.workflow.start(TokenWf, {"bad_ttl": bad})
                    await _drain_worker(app_old)
                    bad_run = await karu.workflow.status(bad_rid)
                    assert bad_run.status == "failed"
                    assert "ValueError" in (bad_run.error or "")

                # fake_workflows preserves app encrypter for verify_claim_token
                with fake_workflows(app_old):
                    claims = karu.workflow.verify_claim_token(tok)
                    assert claims.run_id == rid
    finally:
        await app_old.close()

    # Rotate APP_KEY to new_key with old_key in APP_PREVIOUS_KEYS -> verifies cleanly
    app_rot, _ = await _make_app(
        tmp_path,
        (TokenWf,),
        env_extra={"APP_KEY": new_key, "APP_PREVIOUS_KEYS": old_key},
    )
    try:
        async with TestClient(app_rot) as client, client.scope():
            claims = karu.workflow.verify_claim_token(issued[0])
            assert claims.signal_name == "go"
    finally:
        await app_rot.close()

    # Drop old_key from APP_PREVIOUS_KEYS -> fails verification
    app_dropped, _ = await _make_app(tmp_path, (TokenWf,), env_extra={"APP_KEY": new_key})
    try:
        async with TestClient(app_dropped) as client, client.scope():
            with pytest.raises(InvalidClaimTokenError):
                karu.workflow.verify_claim_token(issued[0])
    finally:
        await app_dropped.close()


# --- 2. ctx.parallel() namespace isolation & argument validation ---


async def test_parallel_named_branches_isolated_from_steps_and_other_groups(
    tmp_path: Path,
) -> None:
    counts = {"step": 0, "p1": 0, "p2": 0}

    class ParallelIsolationWf(Workflow):
        name = "v2.edge.parallel_iso"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            _ = payload

            def _step() -> str:
                counts["step"] += 1
                return "from_step"

            def _p1() -> str:
                counts["p1"] += 1
                return "from_p1"

            def _p2() -> str:
                counts["p2"] += 1
                return "from_p2"

            s = await ctx.step("fetch", _step)
            p1 = await ctx.parallel(("fetch", _p1))
            await ctx.sleep(timedelta(seconds=5))
            p2 = await ctx.parallel(("fetch", _p2))
            return {"step": s, "p1": p1, "p2": p2}

    app, mem_drv = await _make_app(tmp_path, (ParallelIsolationWf,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                rid = await karu.workflow.start(ParallelIsolationWf)
                await _drain_worker(app)
                assert (await karu.workflow.status(rid)).status == "waiting"
                assert counts == {"step": 1, "p1": 1, "p2": 0}

                client.travel(timedelta(seconds=10))
                await _drain_worker(app)
                run = await karu.workflow.status(rid)
                assert run.status == "completed"
                assert run.result == {"step": "from_step", "p1": ["from_p1"], "p2": ["from_p2"]}
                assert counts == {"step": 1, "p1": 1, "p2": 1}
    finally:
        await app.close()


async def test_parallel_validation_errors(tmp_path: Path) -> None:
    class BadParallelWf(Workflow):
        name = "v2.edge.bad_parallel"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            case = payload["case"]
            if case == "dup":
                return await ctx.parallel(("a", lambda: 1), ("a", lambda: 2))
            if case == "empty":
                return await ctx.parallel(("   ", lambda: 1))
            bad_branch: Any = "not-callable"
            return await ctx.parallel(bad_branch)

    app, mem_drv = await _make_app(tmp_path, (BadParallelWf,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                for case, expected in (
                    ("dup", "ValueError"),
                    ("empty", "ValueError"),
                    ("invalid", "TypeError"),
                ):
                    rid = await karu.workflow.start(BadParallelWf, {"case": case})
                    await _drain_worker(app)
                    run = await karu.workflow.status(rid)
                    assert run.status == "failed"
                    assert expected in (run.error or "")
    finally:
        await app.close()


# --- 3. ctx.step() cancellation, exhaustion, validation, replay after retry ---


async def test_step_cancellation_aborts_without_retry_and_exhaustion_and_replay(
    tmp_path: Path,
) -> None:
    cancel_calls = 0
    exhaust_calls = 0
    retry_replay_calls = 0

    class StepEdgeWf(Workflow):
        name = "v2.edge.step"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            mode = payload["mode"]
            if mode == "cancel":

                def _cancel() -> None:
                    nonlocal cancel_calls
                    cancel_calls += 1
                    raise WorkflowCancelledError("operator cancelled")

                return await ctx.step("c", _cancel, tries=3, backoff=0.0)
            if mode == "exhaust":

                def _fail() -> None:
                    nonlocal exhaust_calls
                    exhaust_calls += 1
                    raise RuntimeError("boom")

                return await ctx.step("e", _fail, tries=3, backoff=0.0)
            if mode == "retry_then_sleep":

                def _flaky() -> str:
                    nonlocal retry_replay_calls
                    retry_replay_calls += 1
                    if retry_replay_calls == 1:
                        raise RuntimeError("first try fails")
                    return "ok-after-retry"

                val = await ctx.step("r", _flaky, tries=3, backoff=0.0)
                await ctx.sleep(timedelta(seconds=5))
                return val
            if mode == "bad_bool_tries":
                return await ctx.step("b", lambda: 1, tries=True)
            if mode == "bad_timeout":
                return await ctx.step("t", lambda: 1, timeout=float("nan"))
            return await ctx.step("k", lambda: 1, backoff=-1.0)

    app, mem_drv = await _make_app(tmp_path, (StepEdgeWf,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                # WorkflowCancelledError does NOT retry
                r_cancel = await karu.workflow.start(StepEdgeWf, {"mode": "cancel"})
                await _drain_worker(app)
                run_c = await karu.workflow.status(r_cancel)
                assert run_c.status == "cancelled"
                assert cancel_calls == 1

                # Regular exception exhausts tries=3
                r_ex = await karu.workflow.start(StepEdgeWf, {"mode": "exhaust"})
                await _drain_worker(app)
                run_ex = await karu.workflow.status(r_ex)
                assert run_ex.status == "failed"
                assert exhaust_calls == 3

                # Replay after retried step succeeds does not re-execute step
                r_rep = await karu.workflow.start(StepEdgeWf, {"mode": "retry_then_sleep"})
                await _drain_worker(app)
                assert (await karu.workflow.status(r_rep)).status == "waiting"
                assert retry_replay_calls == 2
                client.travel(timedelta(seconds=10))
                await _drain_worker(app)
                run_rep = await karu.workflow.status(r_rep)
                assert run_rep.status == "completed"
                assert run_rep.result == "ok-after-retry"
                assert retry_replay_calls == 2

                # Invalid tries/timeout/backoff raise ValueError
                for mode in ("bad_bool_tries", "bad_timeout", "bad_backoff"):
                    r_bad = await karu.workflow.start(StepEdgeWf, {"mode": mode})
                    await _drain_worker(app)
                    run_bad = await karu.workflow.status(r_bad)
                    assert run_bad.status == "failed"
                    assert "ValueError" in (run_bad.error or "")
    finally:
        await app.close()


# --- 4. Inbox[T] boundary cases + karu.workflow.list_runs() parity ---


async def test_inbox_validation_empty_drain_replay_and_list_runs_facade(tmp_path: Path) -> None:
    class StrictMsg(BaseModel):
        count: int

    class InboxEdgeWf(Workflow):
        name = "v2.edge.inbox"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            mode = payload["mode"]
            if mode == "empty_name":
                ctx.inbox("   ")
            if mode == "bad_schema":
                box = ctx.inbox("items", StrictMsg)
                msg = await box.receive()
                return msg.count
            box = ctx.inbox("items", StrictMsg)
            drained = await box.drain()
            await ctx.sleep(timedelta(seconds=5))
            return [m.count for m in drained]

    app, mem_drv = await _make_app(tmp_path, (InboxEdgeWf,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                r_empty = await karu.workflow.start(InboxEdgeWf, {"mode": "empty_name"})
                await _drain_worker(app)
                assert "ValueError" in ((await karu.workflow.status(r_empty)).error or "")

                r_bad = await karu.workflow.start(InboxEdgeWf, {"mode": "bad_schema"})
                await karu.workflow.signal(r_bad, "items", {"count": "not-an-int"})
                await _drain_worker(app)
                bad_run = await karu.workflow.status(r_bad)
                assert bad_run.status == "failed"
                assert ValidationError.__name__ in (bad_run.error or "")

                # Empty drain() replays deterministically as [] even if signals arrive later
                r_drain = await karu.workflow.start(InboxEdgeWf, {"mode": "empty_drain"})
                await _drain_worker(app)
                assert (await karu.workflow.status(r_drain)).status == "waiting"
                await karu.workflow.signal(r_drain, "items", {"count": 99})
                client.travel(timedelta(seconds=10))
                await _drain_worker(app)
                drain_run = await karu.workflow.status(r_drain)
                assert drain_run.status == "completed"
                assert drain_run.result == []

                assert await karu.workflow.count_runs() == len(await karu.workflow.list_runs())
                no_zone = datetime(2020, 1, 1)
                assert await karu.workflow.count_runs(updated_since=no_zone) > 0

                # karu.workflow.list_runs() accepts workflow_name and offset
                filtered = await karu.workflow.list_runs(
                    workflow_name="v2.edge.inbox", limit=2, offset=1
                )
                assert len(filtered) == 2
                assert all(r.name == "v2.edge.inbox" for r in filtered)
    finally:
        await app.close()
