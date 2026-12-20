"""Alert fan-out through a real Redis queue worker, a real webhook receiver and live SSE."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from support import (
    PULSE_ROOT,
    admin,
    base_env,
    make_key,
    pg,
    reset_state,
    run_cli,
    server,
    services_available,
    spawn,
    wait_http,
)

pytestmark = pytest.mark.integration

if (reason := services_available()) is not None:
    pytest.skip(reason, allow_module_level=True)

SECRET = "topsecret-123"
FAST = {"PULSE_ROLLUP_INTERVAL": "1s", "PULSE_WEBHOOK_TIMEOUT": "1s", "RECEIVER_SECRET": SECRET}


@pytest.fixture(autouse=True)
def clean(tmp_path: Path) -> None:
    reset_state(tmp_path)


@contextlib.contextmanager
def receiver(tmp: Path) -> Iterator[None]:
    proc = spawn(
        ["-m", "pulse.receiver", "--port", "8408"],
        base_env(RECEIVER_SECRET=SECRET),
        tmp / "receiver.log",
    )
    try:
        wait_http("http://127.0.0.1:8408/", proc)
        yield
    finally:
        proc.stop()


@contextlib.contextmanager
def worker(tmp: Path, **extra: str) -> Iterator[None]:
    proc = spawn(
        ["main.py", "queue:work", "--queue=alerts,webhooks", "--concurrency=3"],
        base_env(**{**FAST, "PULSE_TICKS": "0", **extra}),
        tmp / "worker.log",
    )
    try:
        time.sleep(1.5)
        assert proc.popen.poll() is None, proc.output()
        yield
    finally:
        proc.stop()


def _poll(fn, timeout: float, what: str):  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(0.25)
    raise TimeoutError(f"timed out waiting for {what}; last={last!r}")


def test_alert_fan_out_retries_timeouts_and_failures(tmp_path: Path) -> None:
    base = "http://127.0.0.1:8404"
    with (
        contextlib.ExitStack() as stack,
        receiver(tmp_path),
        server(8404, tmp_path, **FAST) as srv,
        worker(tmp_path),
    ):
        key = make_key(8404, "alerts")
        h = {"Authorization": f"Bearer {key}"}
        http = httpx.Client(base_url=base, headers=h, timeout=15)
        stack.callback(http.close)
        http.post(
            "/api/rules", json={"name": "hot", "metric": "cpu.load", "threshold": 50}
        ).raise_for_status()
        for name, url in (
            ("flaky", "http://127.0.0.1:8408/flaky/2"),
            ("slow", "http://127.0.0.1:8408/slow"),
            ("refused", "http://127.0.0.1:8409/hook"),  # nothing listens here
        ):
            http.post(
                "/api/webhooks", json={"name": name, "url": url, "secret": SECRET}
            ).raise_for_status()
        events = [{"metric": "cpu.load", "value": v} for v in (70, 80, 90)]
        assert http.post("/api/ingest", json={"events": events}).status_code == 202

        def settled() -> list[dict] | None:
            rows = http.get("/api/deliveries").json()["data"]
            done = [d for d in rows if d["status"] in ("delivered", "failed")]
            return rows if len(rows) == 3 and len(done) == 3 else None

        rows = _poll(settled, 60, "all deliveries to settle")
        by_endpoint = {d["endpoint_id"]: d for d in rows}
        flaky, slow, refused = (by_endpoint[i] for i in (1, 2, 3))
        assert (flaky["status"], flaky["attempts"]) == ("delivered", 3)
        assert flaky["last_status"] == 200
        assert (slow["status"], slow["attempts"]) == ("failed", 4)
        assert (
            "timed out" in (slow["last_error"] or "").lower()
            or "timeout" in (slow["last_error"] or "").lower()
        )
        assert (refused["status"], refused["attempts"]) == ("failed", 4)

        got = httpx.get("http://127.0.0.1:8408/received").json()
        flaky_calls = [g for g in got if g["path"] == "/flaky/2"]
        assert [g["attempt"] for g in flaky_calls] == [1, 2, 3]
        assert all(g["signature_valid"] for g in got)
        assert flaky_calls[0]["payload"]["metric"] == "cpu.load"
        # one breach => exactly one alert even though server tick + worker may both evaluate rules
        assert len(http.get("/api/alerts").json()["items"]) == 1
        assert "Traceback" not in srv.output()


def test_alert_cooldown_dedupes_across_ticking_processes(tmp_path: Path) -> None:
    """Two servers tick every second against one DB; the Redis cooldown allows one alert."""
    with server(8405, tmp_path, **FAST), server(8406, tmp_path, **FAST):
        key = make_key(8405, "cool")
        h = {"Authorization": f"Bearer {key}"}
        httpx.post(
            "http://127.0.0.1:8405/api/rules",
            headers=h,
            json={"name": "r", "metric": "m", "threshold": 1},
        ).raise_for_status()
        httpx.post(
            "http://127.0.0.1:8406/api/ingest",
            headers=h,
            json={"events": [{"metric": "m", "value": 10}]},
        ).raise_for_status()
        _poll(lambda: _scalar("select count(*) from alerts") >= 1, 20, "an alert")
        time.sleep(4)  # several more ticks on both processes
        assert _scalar("select count(*) from alerts") == 1
        assert _scalar("select count(*) from rollups") == 1


def _scalar(sql: str) -> int:
    with pg() as conn:
        return int(conn.execute(sql).fetchone()[0])  # type: ignore[index]


async def test_sse_is_live_across_processes(tmp_path: Path) -> None:
    """Events ingested on server B appear on an SSE stream held open on server A."""
    with server(8405, tmp_path, **FAST), server(8406, tmp_path, **FAST):
        key = make_key(8405, "sse")
        h = {"Authorization": f"Bearer {key}"}
        share = httpx.post(
            "http://127.0.0.1:8405/api/share", headers=h, json={"metric": "live.m", "limit": 2}
        ).json()["url"]
        frames: list[dict] = []

        async def reader() -> None:
            async with httpx.AsyncClient(timeout=30) as c, c.stream("GET", share) as res:
                assert res.status_code == 200
                assert res.headers["content-type"].startswith("text/event-stream")
                event = ""
                async for line in res.aiter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: ") and event in ("rollup", "end"):
                        frames.append({"event": event, **json.loads(line[6:])})
                        if event == "end":
                            return

        task = asyncio.create_task(reader())
        await asyncio.sleep(1.0)  # let the stream subscribe
        async with httpx.AsyncClient() as c:
            for value in (1, 2):
                await c.post(
                    "http://127.0.0.1:8406/api/ingest",
                    headers=h,
                    json={"events": [{"metric": "live.m", "value": value}]},
                )
                await asyncio.sleep(2.2)
        await asyncio.wait_for(task, 20)
        rollups = [f for f in frames if f["event"] == "rollup"]
        assert len(rollups) == 2 and frames[-1]["event"] == "end"
        assert [r["count"] for r in rollups] == [1, 2]  # same minute bucket, aggregate grows


def test_two_schedule_runners_execute_a_task_once(tmp_path: Path) -> None:
    import redis

    with server(8407, tmp_path):
        key = make_key(8407, "sched")
        httpx.post(
            "http://127.0.0.1:8407/api/ingest",
            headers={"Authorization": f"Bearer {key}"},
            json={"events": [{"metric": "s.m", "value": 1}]},
        ).raise_for_status()
    minute_due = dt.datetime.now(dt.UTC).minute == 5  # the hourly backfill also fires at :05
    procs = [
        spawn(["main.py", "schedule:run"], base_env(), tmp_path / f"sched-{i}.log")
        for i in range(2)
    ]
    try:
        for p in procs:
            assert p.popen.wait(timeout=60) == 0, p.output()
    finally:
        for p in procs:
            p.stop()
    client = redis.Redis.from_url("redis://127.0.0.1:6379/4")
    raw = client.get("pulse:v:rollup:runs")  # JSON envelope written by the Redis cache store
    runs = int(json.loads(raw)["v"]) if raw else 0
    client.close()
    assert runs == (2 if minute_due else 1), [p.output() for p in procs]
    assert _scalar("select count(*) from rollups") == 1


def test_cli_isolated_commands_and_status(tmp_path: Path) -> None:
    res = run_cli(tmp_path, "migrate:status")
    assert res.returncode == 0 and "m20260101000002_create_alerting" in res.stdout + res.stderr
    assert PULSE_ROOT.exists() and admin(0)
