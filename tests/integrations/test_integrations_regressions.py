"""Regression tests covering all 10 Phase 6 Codex review findings."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest

from karu import process
from karu.app import App
from karu.config.env import read_testing_env
from karu.httpclient import Client, HttpConnectionError, HttpRetryWarning
from karu.mail import Email, Mailer, MemoryTransport, SendMailJob
from karu.options import Options
from karu.process import ProcessTimeoutError
from karu.queue.worker import Worker
from karu.storage.contracts import PathConflictError
from karu.storage.local import LocalDisk
from karu.testing import HttpFake, MailFake, ProcessFake
from karu.testing.httpclient import current_http_fake
from karu.testing.process import current_process_fake


def _fd_count() -> int:
    return sum(1 for _ in Path("/proc/self/fd").iterdir())


async def _wait_for_fd_baseline(baseline: int, *, timeout: float = 1.0) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = _fd_count()
        if current <= baseline:
            return current
        await asyncio.sleep(0.01)
    return _fd_count()


# ---------------------------------------------------------------------------
# Finding 1: process timeouts kill descendant processes holding pipes
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group semantics")
async def test_process_timeout_kills_descendant_holding_pipes() -> None:
    t0 = time.monotonic()
    with pytest.raises(ProcessTimeoutError):
        await process.timeout(0.2).shell("sleep 30 & wait")
    assert (time.monotonic() - t0) < 2.5

    # Child ignoring SIGTERM still cannot hang run()/shell() past bounded cleanup.
    t1 = time.monotonic()
    with pytest.raises(ProcessTimeoutError):
        await process.timeout(0.2).shell("trap '' TERM; sleep 30 & wait")
    assert (time.monotonic() - t1) < 3.0


# ---------------------------------------------------------------------------
# Finding 2: non-idempotent HTTP methods are not retried by default
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["POST", "PATCH"])
async def test_httpclient_does_not_retry_non_idempotent_by_default(method: str) -> None:
    calls = 0

    def _handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(503, text="unavailable")

    client = Client().with_transport(httpx2.MockTransport(_handler)).retry(2, backoff=0.0)
    try:
        with pytest.warns(HttpRetryWarning):
            resp = await client.send(method, "https://api.test/items")
        assert resp.status == 503
        assert calls == 1
    finally:
        await client.close()


async def test_httpclient_non_idempotent_transport_error_not_retried_by_default() -> None:
    calls = 0

    def _handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        raise httpx2.ConnectError("boom", request=request)

    client = Client().with_transport(httpx2.MockTransport(_handler)).retry(2, backoff=0.0)
    try:
        with pytest.warns(HttpRetryWarning), pytest.raises(HttpConnectionError):
            await client.post("https://api.test/items")
        assert calls == 1
    finally:
        await client.close()


async def test_httpclient_retries_non_idempotent_when_opted_in() -> None:
    calls = 0

    def _handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls < 2:
            return httpx2.Response(503, text="retry")
        return httpx2.Response(201, json={"created": True})

    client = (
        Client()
        .with_transport(httpx2.MockTransport(_handler))
        .retry(2, backoff=0.0, allow_non_idempotent=True)
    )
    try:
        resp = await client.post("https://api.test/items", json={"x": 1})
        assert resp.status == 201
        assert resp.json() == {"created": True}
        assert calls == 2
    finally:
        await client.close()


# ---------------------------------------------------------------------------
# Finding 3: MailFake intercepts send_message() (including queued worker jobs)
# ---------------------------------------------------------------------------


async def test_mail_fake_intercepts_send_message_from_queued_job() -> None:
    mem = MemoryTransport()
    env = read_testing_env({"QUEUE_DRIVER": "memory", "MAIL_MAILER": "memory"})
    app = App(Options(env=env, mailers={"memory": mem}))
    async with app:
        assert app.queue.registry.is_registered(SendMailJob.__karu_job_name__)
        await app.mail.to("bob@example.com").queue(Email().subject("Queued Hello").text("Body"))
        with MailFake(app.mail) as fake:
            worker = Worker(app.queue, connection="memory", once=True)
            processed = await worker.run()
            assert processed == 1
            assert mem.messages == []
            fake.assert_sent_to("bob@example.com")
            assert len(fake.sent_messages()) == 1
            assert fake.sent_messages()[0].subject == "Queued Hello"


# ---------------------------------------------------------------------------
# Finding 4: failed LocalDisk.copy() does not leak source fd
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not Path("/proc/self/fd").exists(), reason="Requires /proc/self/fd")
async def test_local_disk_failed_copy_does_not_leak_fd(tmp_path: Path) -> None:
    disk = LocalDisk(tmp_path)
    await disk.put("src.txt", b"hello")
    await disk.put("blocker", b"not-a-dir")
    baseline = _fd_count()
    for _ in range(20):
        with pytest.raises(PathConflictError):
            await disk.copy("src.txt", "blocker/dst.txt")
    assert _fd_count() <= baseline


# ---------------------------------------------------------------------------
# Finding 5: derived fluent HTTP clients are closed by parent close()
# ---------------------------------------------------------------------------


async def test_httpclient_parent_close_closes_derived_clients() -> None:
    transport = httpx2.MockTransport(lambda _r: httpx2.Response(200, text="ok"))
    parent = Client().with_transport(transport)
    child = parent.base_url("https://api.test").with_header("X-Derived", "1")
    grandchild = child.with_header("X-Grand", "2")

    assert (await child.get("/one")).text == "ok"
    assert (await grandchild.get("/two")).text == "ok"
    child_raw = child._client
    grandchild_raw = grandchild._client
    assert child_raw is not None and not child_raw.is_closed
    assert grandchild_raw is not None and not grandchild_raw.is_closed

    await parent.close()
    assert child_raw.is_closed
    assert grandchild_raw.is_closed

    # Reusing a derived client after parent.close() lazily builds a fresh client.
    assert (await child.get("/three")).text == "ok"
    rebuilt = child._client
    assert rebuilt is not None and rebuilt is not child_raw
    await parent.close()
    assert rebuilt.is_closed
    assert child._client is None


# ---------------------------------------------------------------------------
# Finding 6: streaming LocalDisk ops do not leak fds on cancellation
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not Path("/proc/self/fd").exists(), reason="Requires /proc/self/fd")
async def test_local_disk_stream_cancellation_does_not_leak_fds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import karu.storage._stream_ops as stream_ops

    disk = LocalDisk(tmp_path)
    await disk.put("file.bin", b"a" * 8192)
    baseline = _fd_count()

    # Cancel get_stream while open_read_fd_safe is still running in a thread.
    started_open = threading.Event()
    release_open = threading.Event()
    finished_open = threading.Event()
    real_open_read = stream_ops.open_read_fd_safe

    def _slow_open_read(root: Path, norm: str) -> int:
        started_open.set()
        release_open.wait(timeout=2.0)
        try:
            return real_open_read(root, norm)
        finally:
            finished_open.set()

    monkeypatch.setattr(stream_ops, "open_read_fd_safe", _slow_open_read)

    async def _consume() -> bytes:
        async for chunk in disk.get_stream("file.bin", chunk_size=1024):
            return chunk
        return b""

    read_task = asyncio.create_task(_consume())
    await asyncio.to_thread(started_open.wait, 2.0)
    read_task.cancel()
    release_open.set()
    with pytest.raises(asyncio.CancelledError):
        await read_task
    await asyncio.to_thread(finished_open.wait, 2.0)
    await asyncio.sleep(0.02)
    assert await _wait_for_fd_baseline(baseline) <= baseline

    # Cancel put_stream while open_temp_write_safe is still running in a thread.
    started_tmp = threading.Event()
    release_tmp = threading.Event()
    finished_tmp = threading.Event()
    real_open_tmp = stream_ops.open_temp_write_safe

    def _slow_open_tmp(root: Path, norm: str) -> tuple[int, str, int, str]:
        started_tmp.set()
        release_tmp.wait(timeout=2.0)
        try:
            return real_open_tmp(root, norm)
        finally:
            finished_tmp.set()

    monkeypatch.setattr(stream_ops, "open_temp_write_safe", _slow_open_tmp)

    async def _chunks() -> AsyncIterator[bytes]:
        yield b"part-1"
        await asyncio.sleep(5)
        yield b"part-2"

    put_task = asyncio.create_task(disk.put_stream("out.bin", _chunks()))
    await asyncio.to_thread(started_tmp.wait, 2.0)
    put_task.cancel()
    release_tmp.set()
    with pytest.raises(asyncio.CancelledError):
        await put_task
    await asyncio.to_thread(finished_tmp.wait, 2.0)
    await asyncio.sleep(0.02)
    assert await _wait_for_fd_baseline(baseline) <= baseline
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and any(
        p.name.startswith(".karu-tmp-") for p in tmp_path.iterdir()
    ):
        await asyncio.sleep(0.01)
    assert [p for p in tmp_path.iterdir() if p.name.startswith(".karu-tmp-")] == []

    # Cancel put_stream mid-iteration after temp file has already been opened.
    monkeypatch.setattr(stream_ops, "open_temp_write_safe", real_open_tmp)
    yielding = asyncio.Event()

    async def _slow_chunks() -> AsyncIterator[bytes]:
        yield b"first"
        yielding.set()
        await asyncio.sleep(5)

    put_task2 = asyncio.create_task(disk.put_stream("mid.bin", _slow_chunks()))
    await asyncio.wait_for(yielding.wait(), timeout=2.0)
    put_task2.cancel()
    with pytest.raises(asyncio.CancelledError):
        await put_task2
    assert await _wait_for_fd_baseline(baseline) <= baseline
    assert [p for p in tmp_path.iterdir() if p.name.startswith(".karu-tmp-")] == []


# ---------------------------------------------------------------------------
# Finding 7: Mailer resolves queue_manager dynamically and resets on shutdown
# ---------------------------------------------------------------------------


async def test_mailer_queue_manager_stays_current_across_restarts() -> None:
    env = read_testing_env({"QUEUE_DRIVER": "memory", "MAIL_MAILER": "discard"})
    app = App(Options(env=env))
    async with app:
        m1 = app.mail
        assert m1.queue_manager is app.queue
    assert app._mail is None

    async with app:
        m2 = app.mail
        assert m2 is not m1
        assert m2.queue_manager is app.queue
        assert m1.queue_manager is app.queue


# ---------------------------------------------------------------------------
# Finding 8: start() / start_shell() reject unsupported timeout / idle / input
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("use_fake", [False, True])
async def test_process_start_rejects_timeout_idle_timeout_and_input(use_fake: bool) -> None:
    ctx = ProcessFake() if use_fake else None
    if ctx is not None:
        ctx.__enter__()
    try:
        with pytest.raises(ValueError, match="timeout"):
            await process.timeout(1.0).start([sys.executable, "-c", "pass"])
        with pytest.raises(ValueError, match="idle_timeout"):
            await process.idle_timeout(1.0).start([sys.executable, "-c", "pass"])
        with pytest.raises(ValueError, match="input"):
            await process.input("hi").start([sys.executable, "-c", "pass"])
        with pytest.raises(ValueError, match="timeout"):
            await process.timeout(1.0).start_shell("echo hi")
        with pytest.raises(ValueError, match="idle_timeout"):
            await process.idle_timeout(1.0).start_shell("echo hi")
        with pytest.raises(ValueError, match="input"):
            await process.input("hi").start_shell("echo hi")
    finally:
        if ctx is not None:
            ctx.__exit__(None, None, None)


# ---------------------------------------------------------------------------
# Finding 9: CI provisions RustFS bucket explicitly with fail-loud checks
# ---------------------------------------------------------------------------


def test_ci_workflow_provisions_rustfs_bucket() -> None:
    ci_text = (Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    assert "Start RustFS (S3)" in ci_text
    assert "RustFS failed to become healthy" in ci_text
    assert "AWS4-HMAC-SHA256" in ci_text
    assert '"karu-test"' in ci_text
    assert "(200, 204, 409)" in ci_text


# ---------------------------------------------------------------------------
# Finding 10: nested re-entry on the same fake instance restores cleanly
# ---------------------------------------------------------------------------


def test_nested_reentry_restores_all_fakes_cleanly() -> None:
    # MailFake
    mailer = Mailer({"memory": MemoryTransport()}, default="memory")

    def _outer_interceptor(_kind: str, _data: dict[str, Any]) -> None:
        return None

    mailer.set_interceptor(_outer_interceptor)
    mf = MailFake(mailer)
    with mf:
        assert mailer.interceptor == mf._intercept
        with mf:
            assert mailer.interceptor == mf._intercept
        assert mailer.interceptor == mf._intercept
    assert mailer.interceptor is _outer_interceptor

    # HttpFake
    assert current_http_fake() is None
    outer_http = HttpFake()
    inner_http = HttpFake()
    with outer_http:
        assert current_http_fake() is outer_http
        with inner_http:
            assert current_http_fake() is inner_http
            with inner_http:
                assert current_http_fake() is inner_http
            assert current_http_fake() is inner_http
        assert current_http_fake() is outer_http
    assert current_http_fake() is None

    # ProcessFake
    assert current_process_fake() is None
    outer_proc = ProcessFake()
    inner_proc = ProcessFake()
    with outer_proc:
        assert current_process_fake() is outer_proc
        with inner_proc:
            assert current_process_fake() is inner_proc
            with inner_proc:
                assert current_process_fake() is inner_proc
            assert current_process_fake() is inner_proc
        assert current_process_fake() is outer_proc
    assert current_process_fake() is None
