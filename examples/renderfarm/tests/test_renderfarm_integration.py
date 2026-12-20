"""Real processes: 1 web server + several ``queue:work`` workers on Redis and Postgres.

Skipped cleanly when Redis (DB 2), Postgres (``renderfarm``) or port 8201 are unavailable.
Every spawned process is terminated in a ``finally``.
"""

from __future__ import annotations

import itertools
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import httpx
import psycopg
import pytest
import redis

from karu.crypt import generate_key

pytestmark = [pytest.mark.integration, pytest.mark.timeout(180)]

APP_ROOT = Path(__file__).resolve().parents[1]
REDIS_URL = os.environ.get("RENDERFARM_TEST_REDIS_URL", "redis://127.0.0.1:6379/2")
PG_URL = os.environ.get("RENDERFARM_TEST_PG_URL", "postgresql://postgres@127.0.0.1:5432/renderfarm")
PORT = 8201
BASE = f"http://127.0.0.1:{PORT}"
ALL_QUEUES = "frames,assemble,notify,probe,default"


def _reachable(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


class Farm:
    """Owns the spawned processes and the shared environment."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.procs: list[subprocess.Popen[bytes]] = []
        self.env = dict(os.environ)
        self.env.update(
            APP_ENV="local", APP_KEY=generate_key(), APP_URL=BASE, TRUSTED_PROXIES="",
            DB_URL=PG_URL, REDIS_URL=REDIS_URL, CACHE_DRIVER="redis", CACHE_PREFIX="renderfarm",
            QUEUE_DRIVER="database", QUEUE_RETRY_AFTER="30s", RENDERFARM_STORAGE=str(root / "st"),
            RENDERFARM_FRAME_MS="150", LOG_LEVEL="WARNING", SERVER_HOST="127.0.0.1",
            RENDERFARM_REDIS_QUEUE_PREFIX="renderfarm:q:",
        )  # fmt: skip

    def cli(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(
            [sys.executable, "main.py", *args], cwd=APP_ROOT, env=self.env,
            capture_output=True, text=True, timeout=90, check=False,
        )  # fmt: skip
        if check and done.returncode != 0:
            raise RuntimeError(f"{args} failed:\n{done.stdout}\n{done.stderr}")
        return done

    def spawn(self, name: str, *args: str) -> subprocess.Popen[bytes]:
        with (self.root / f"{name}.log").open("wb") as log:  # child keeps its own dup of the fd
            proc = subprocess.Popen(
                [sys.executable, "main.py", *args], cwd=APP_ROOT, env=self.env,
                stdout=log, stderr=subprocess.STDOUT,
            )  # fmt: skip
        self.procs.append(proc)
        return proc

    def worker(self, name: str, connection: str, queues: str = ALL_QUEUES, conc: int = 2) -> Any:
        return self.spawn(
            name, "queue:work", f"--connection={connection}", f"--queue={queues}",
            f"--concurrency={conc}",
        )  # fmt: skip

    def stop_workers(self) -> None:
        for proc in self.procs:
            self._stop(proc)
        self.procs.clear()

    @staticmethod
    def _stop(proc: subprocess.Popen[bytes]) -> None:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    def sql(self, query: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        with psycopg.connect(PG_URL, autocommit=True) as conn:
            cur = conn.execute(cast(Any, query), params)
            return cur.fetchall() if cur.description else []


def _flush_redis() -> None:
    client = redis.Redis.from_url(REDIS_URL)
    try:
        for key in client.scan_iter(match="renderfarm*", count=500):
            client.delete(key)
    finally:
        client.close()


@pytest.fixture(scope="module")
def farm(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Farm]:
    if not (_reachable(6379) and _reachable(5432)):
        pytest.skip("Redis/Postgres not reachable")
    if _reachable(PORT):
        pytest.skip(f"port {PORT} already in use")
    try:
        redis.Redis.from_url(REDIS_URL).ping()
    except redis.RedisError:
        pytest.skip("Redis ping failed")
    f = Farm(tmp_path_factory.mktemp("renderfarm"))
    try:
        _flush_redis()
        f.cli("migrate:fresh", "--force")
        server = f.spawn("server", "serve", f"--port={PORT}")
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if server.poll() is not None:
                raise RuntimeError("server exited early")
            try:
                if httpx.get(f"{BASE}/up", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        else:
            raise RuntimeError("server not ready")
        yield f
    finally:
        f.stop_workers()
        _flush_redis()


@pytest.fixture
def workers(farm: Farm) -> Iterator[Callable[..., None]]:
    started: list[subprocess.Popen[bytes]] = []

    def start(name: str, connection: str, **kw: Any) -> None:
        started.append(farm.worker(name, connection, **kw))

    try:
        yield start
    finally:
        for proc in started:
            farm._stop(proc)
            farm.procs.remove(proc)


def _scene(frames: int) -> int:
    res = httpx.post(
        f"{BASE}/api/scenes",
        data={"name": "it", "frames": str(frames)},
        files={"scene": ("it.scene", b"scene\n", "text/plain")},
        timeout=10,
    )
    assert res.status_code == 201, res.text
    return int(res.json()["id"])


def _render(frames: int, connection: str, **extra: Any) -> int:
    res = httpx.post(
        f"{BASE}/api/renders",
        json={"scene_id": _scene(frames), "connection": connection, **extra},
        timeout=10,
    )
    assert res.status_code == 202, res.text
    return int(res.json()["id"])


def _wait_status(render_id: int, wanted: set[str], timeout: float = 60) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        body = httpx.get(f"{BASE}/api/renders/{render_id}", timeout=10).json()
        if body["status"] in wanted:
            return body
        time.sleep(0.25)
    raise AssertionError(f"render {render_id} never reached {wanted}: {body}")


@pytest.mark.parametrize("connection", ["redis", "database"])
def test_frames_processed_exactly_once_across_worker_processes(
    farm: Farm, workers: Callable[..., None], connection: str
) -> None:
    frames = 24
    render_id = _render(frames, connection)
    workers("wa", connection)
    workers("wb", connection)
    if connection == "redis":  # queued listener jobs land on the *default* connection
        workers("wn", "database", queues="notify", conc=1)

    seen: list[dict[str, Any]] = []
    names: list[str] = []
    with httpx.stream("GET", f"{BASE}/api/renders/{render_id}/events?poll=0.1", timeout=60) as sse:
        assert sse.headers["content-type"].startswith("text/event-stream")
        event = ""
        for line in sse.iter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                seen.append(json.loads(line[6:]))
                names.append(event)
        assert names[-1] == "done"
    percents = [s["percent"] for s in seen]
    assert percents == sorted(percents) and percents[-1] == 100.0  # monotonic live progress

    body = _wait_status(render_id, {"done"})
    listing = httpx.get(f"{BASE}/api/renders/{render_id}/frames", timeout=10).json()["frames"]
    assert len(listing) == frames
    assert [f["runs"] for f in listing] == [1] * frames  # exactly once
    pids = {f["worker_pid"] for f in listing}
    assert len(pids) >= 2, f"work was not shared across processes: {pids}"
    assert body["batch"]["finished"] is True and body["batch"]["failed"] == 0
    assert len(body["workers"]) >= 2
    links = httpx.get(f"{BASE}/api/renders/{render_id}/links", timeout=10).json()
    assert httpx.get(f"{BASE}{links['thumbnail_url']}", timeout=10).status_code == 200
    ranged = httpx.get(links["route_signed_url"], headers={"Range": "bytes=0-9"}, timeout=10)
    assert ranged.status_code == 206 and len(ranged.content) == 10
    # then/catch/finally were registered in the *server* process: they never fire when other
    # processes finish the batch (documented caveat, see FINDINGS.md).
    kinds = [e["kind"] for e in body["timeline"]]
    assert "batch.then" not in kinds and "batch.finally" not in kinds
    assert kinds.count("render.assembled") == 1  # finalisation claimed exactly once
    if connection == "database":
        deadline = time.monotonic() + 20
        while "render.notified" not in kinds and time.monotonic() < deadline:
            time.sleep(0.3)
            kinds = [
                e["kind"] for e in httpx.get(f"{BASE}/api/renders/{render_id}").json()["timeline"]
            ]
        assert "render.notified" in kinds


def test_poison_frame_failed_jobs_retry_forget_flush(
    farm: Farm, workers: Callable[..., None]
) -> None:
    workers("wa", "redis", queues="frames,assemble")  # leave `probe` for the clear test below
    workers("wb", "redis", queues="frames,assemble")
    render_id = _render(6, "redis", poison=[3])
    body = _wait_status(render_id, {"failed"})
    assert body["frames"].get("failed") == 1 and body["frames"].get("done") == 5
    listing = json.loads(farm.cli("queue:failed", "--connection=redis", "--json").stdout)
    assert len(listing) == 1 and listing[0]["job"] == "renderfarm.frame.render"
    assert "PoisonedFrameError" in listing[0]["exception"]
    assert (
        httpx.get(f"{BASE}/api/queue/failed?connection=redis").json()["failed"][0]["uuid"]
        == listing[0]["uuid"]
    )

    farm.sql("update frames set poison = false where render_id = %s and number = 3", (render_id,))
    farm.cli("queue:retry", listing[0]["uuid"], "--connection=redis")
    assert _wait_status(render_id, {"done"})["frames"] == {"done": 6}
    assert json.loads(farm.cli("queue:failed", "--connection=redis", "--json").stdout) == []

    # forget one failure, flush the rest, clear a queue
    second = _render(4, "redis", poison=[1])
    _wait_status(second, {"failed"})
    uuid = json.loads(farm.cli("queue:failed", "--connection=redis", "--json").stdout)[0]["uuid"]
    farm.cli("queue:forget", uuid, "--connection=redis")
    assert json.loads(farm.cli("queue:failed", "--connection=redis", "--json").stdout) == []
    third = _render(4, "redis", poison=[2])
    _wait_status(third, {"failed"})
    farm.cli("queue:flush", "--connection=redis")
    assert json.loads(farm.cli("queue:failed", "--connection=redis", "--json").stdout) == []
    farm.cli("renderfarm:probe", "--kind=record", "--key=gone", "--count=3", "--connection=redis")
    assert httpx.get(f"{BASE}/api/queue").json()["connections"]["redis"]["pending"]["probe"] == 3
    farm.cli("queue:clear", "--queue=probe", "--connection=redis")
    assert httpx.get(f"{BASE}/api/queue").json()["connections"]["redis"]["pending"]["probe"] == 0


def test_unique_jobs_deduplicated_across_processes(
    farm: Farm, workers: Callable[..., None]
) -> None:
    args = ("renderfarm:probe", "--kind=unique", "--key=once", "--count=5", "--connection=redis")
    procs = [
        subprocess.Popen(
            [sys.executable, "main.py", *args],
            cwd=APP_ROOT,
            env=farm.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for _ in range(3)
    ]
    outs = [p.communicate(timeout=60)[0] for p in procs]
    enqueued = sum(int(o.split("enqueued=")[1].split()[0]) for o in outs)
    assert enqueued == 1, outs  # 3 processes x 5 dispatches -> a single queued job
    workers("wa", "redis", queues="probe")
    workers("wb", "redis", queues="probe")
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if farm.sql("select count(*) from probe_runs where kind='unique' and key='once'")[0][0]:
            break
        time.sleep(0.3)
    time.sleep(1.0)
    assert farm.sql("select count(*) from probe_runs where kind='unique' and key='once'")[0][0] == 1
    # lock released after the run: a new dispatch is accepted again
    assert (
        "enqueued=1"
        in farm.cli("renderfarm:probe", "--kind=unique", "--key=once", "--connection=redis").stdout
    )


def test_isolated_command_two_concurrent_invocations_run_once(farm: Farm) -> None:
    args = ("renderfarm:sweep", "--hold=2.5", "--isolated=9")
    procs = [
        subprocess.Popen(
            [sys.executable, "main.py", *args],
            cwd=APP_ROOT,
            env=farm.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for _ in range(2)
    ]
    outs = [p.communicate(timeout=60) for p in procs]
    codes = sorted(p.returncode for p in procs)
    assert codes == [0, 9], outs
    assert sum("already running" in o[0] for o in outs) == 1
    assert farm.sql("select count(*) from probe_runs where kind='sweep-start'")[0][0] == 1


def test_without_overlapping_and_rate_limit_hold_across_workers(
    farm: Farm, workers: Callable[..., None]
) -> None:
    farm.cli(
        "renderfarm:probe",
        "--kind=overlap",
        "--key=ov",
        "--count=1",
        "--ms=300",
        "--connection=redis",
    )
    # every invocation numbers its probes from 0 -> all six share the lock key "ov-0"
    for _ in range(5):
        farm.cli(
            "renderfarm:probe",
            "--kind=overlap",
            "--key=ov",
            "--count=1",
            "--ms=300",
            "--connection=redis",
        )
    workers("wa", "redis", queues="probe")
    workers("wb", "redis", queues="probe")
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        if farm.sql("select count(*) from probe_runs where kind='overlap'")[0][0] >= 6:
            break
        time.sleep(0.3)
    runs = farm.sql(
        "select started_at, finished_at, pid from probe_runs where kind='overlap' order by started_at"
    )
    assert len(runs) == 6
    # keys are ov-0 for every invocation (index restarts) -> the same lock key
    for earlier, later in itertools.pairwise(runs):
        assert earlier[1] <= later[0] + 1e-3, "overlapping executions across workers"

    farm.cli("renderfarm:probe", "--kind=rate", "--key=rl", "--count=7", "--connection=redis")
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        if farm.sql("select count(*) from probe_runs where kind='rate'")[0][0] >= 7:
            break
        time.sleep(0.3)
    started = [
        r[0]
        for r in farm.sql("select started_at from probe_runs where kind='rate' order by started_at")
    ]
    assert len(started) == 7
    assert started[3] - started[0] >= 2.0, "4th run must wait for the 3s rate window to roll over"
