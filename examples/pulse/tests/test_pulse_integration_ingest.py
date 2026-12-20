"""Real uvicorn processes + Postgres + Redis: concurrent ingest, replicas, rate limits."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from support import admin, make_key, pg, reset_state, server, services_available

pytestmark = pytest.mark.integration

if (reason := services_available()) is not None:
    pytest.skip(reason, allow_module_level=True)


@pytest.fixture(autouse=True)
def clean(tmp_path: Path) -> None:
    reset_state(tmp_path)


def _count(sql: str) -> int:
    with pg() as conn:
        return int(conn.execute(sql).fetchone()[0])  # type: ignore[index]


async def test_hundreds_of_concurrent_clients_exact_counts(tmp_path: Path) -> None:
    clients, per_batch = 300, 10
    with server(8401, tmp_path):
        key = make_key(8401, "load")
        headers = {"Authorization": f"Bearer {key}"}
        limits = httpx.Limits(max_connections=100)
        async with httpx.AsyncClient(
            base_url="http://127.0.0.1:8401", limits=limits, timeout=60
        ) as http:

            def payload(i: int) -> dict[str, object]:
                events = [
                    {"event_id": f"c{i}-e{n}", "metric": f"load.m{i % 5}", "value": float(n)}
                    for n in range(per_batch)
                ]
                return {"events": events}

            async def send(i: int) -> httpx.Response:
                return await http.post("/api/ingest", json=payload(i), headers=headers)

            results = await asyncio.gather(*(send(i) for i in range(clients)))
            assert {r.status_code for r in results} == {202}, [
                r.text for r in results if r.status_code != 202
            ][:3]
            assert sum(r.json()["accepted"] for r in results) == clients * per_batch

            # Retry storm of the same payloads: idempotency keys => zero new rows.
            again = await asyncio.gather(*(send(i) for i in range(0, clients, 3)))
            bad = [
                r.text for r in again if not (r.status_code == 202 and r.json()["accepted"] == 0)
            ]
            assert not bad, bad[:3]

            stats = (await http.get("/api/admin/stats", headers=admin(8401))).json()
            assert stats["replicas"] == 1
            assert stats["routing"]["writes"] >= clients  # one insert per request
            assert stats["routing"]["errors"] == 0
            # auth lookups after the first are cached; the few DB reads hit the replica pool
            assert stats["routing"]["replica_reads"] >= 1
            assert stats["usage_total"] == clients * per_batch  # shared-cache counters via listener

        assert _count("select count(*) from events") == clients * per_batch
        assert _count("select count(distinct event_uid) from events") == clients * per_batch

        # Rollups computed in-process on Postgres add up exactly, too.
        from support import run_cli

        res = run_cli(tmp_path, "pulse:rollup", "--minutes=60")
        assert res.returncode == 0, res.stdout + res.stderr
        assert _count("select coalesce(sum(count),0) from rollups") == clients * per_batch
        assert _count("select count(distinct metric) from rollups") == 5


async def test_replica_connections_are_tagged_and_sticky_in_postgres(tmp_path: Path) -> None:
    """The 'replica' pool connects with application_name=pulse-replica (same database)."""
    with server(8401, tmp_path):
        key = make_key(8401, "sticky")
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8401", timeout=30) as http:
            await http.post(
                "/api/ingest",
                json={"events": [{"metric": "m", "value": 1}]},
                headers={"Authorization": f"Bearer {key}"},
            )
            # Wait until a replica-tagged backend exists (opened lazily for the first read).
            await http.get("/api/admin/keys", headers=admin(8401))
        names = set()
        with pg() as conn:
            for (name,) in conn.execute(
                "select application_name from pg_stat_activity where datname = 'pulse'"
            ).fetchall():
                names.add(name)
        assert "pulse-replica" in names


async def test_rate_limit_holds_across_two_processes(tmp_path: Path) -> None:
    limit, attempts = 40, 120
    with server(8402, tmp_path), server(8403, tmp_path):
        key = make_key(8402, "limited", rate_limit=limit)
        headers = {"Authorization": f"Bearer {key}"}
        async with httpx.AsyncClient(timeout=30, limits=httpx.Limits(max_connections=60)) as http:

            async def hit(i: int) -> int:
                port = 8402 + (i % 2)
                res = await http.get(f"http://127.0.0.1:{port}/api/me", headers=headers)
                return res.status_code

            codes = await asyncio.gather(*(hit(i) for i in range(attempts)))
        allowed = codes.count(200)
        denied = codes.count(429)
        assert allowed + denied == attempts, set(codes)
        assert allowed <= limit  # never exceeds the shared window, even across processes
        assert allowed == limit, f"only {allowed}/{limit} granted (CAS contention fails closed)"
        # A second key is unaffected.
        other = make_key(8403, "other", rate_limit=limit)
        res = httpx.get(
            "http://127.0.0.1:8403/api/me", headers={"Authorization": f"Bearer {other}"}
        )
        assert res.status_code == 200


async def test_karu_throttle_spurious_429_under_concurrency(tmp_path: Path) -> None:
    """Repro for FINDINGS #1: karu.rate.Throttle (CAS loop) denies requests far below the limit."""
    with server(8404, tmp_path, PULSE_THROTTLE="karu"):
        key = make_key(8404, "cas", rate_limit=1_000_000)
        headers = {"Authorization": f"Bearer {key}"}
        async with httpx.AsyncClient(timeout=30, limits=httpx.Limits(max_connections=80)) as http:
            res = await asyncio.gather(
                *(http.get("http://127.0.0.1:8404/api/me", headers=headers) for _ in range(80))
            )
        denied = sum(r.status_code == 429 for r in res)
        if denied:
            pytest.xfail(
                f"{denied}/80 requests got 429 with a 1,000,000/min limit (known framework bug)"
            )
