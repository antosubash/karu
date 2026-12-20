"""Two real uvicorn processes sharing Redis (sessions + cache) and Postgres.

Skipped cleanly when Redis (DB 3) or Postgres (``kanban``) is unreachable. Node A listens on
8301, node B on 8302. Every spawned process is terminated in the fixture's ``finally``.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import websockets

from karu.crypt import generate_key
from karu.testing._inertia import extract_inertia_page

pytestmark = pytest.mark.integration

APP_ROOT = Path(__file__).resolve().parents[1]
REDIS_URL = os.environ.get("KANBAN_TEST_REDIS_URL", "redis://127.0.0.1:6379/3")
PG_URL = os.environ.get("KANBAN_TEST_PG_URL", "postgresql://postgres@127.0.0.1:5432/kanban")
PORTS = (8301, 8302)
PASSWORD = "correct horse battery"


def _reachable(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


@pytest.fixture(scope="module")
def infra() -> None:
    if not (_reachable("127.0.0.1", 6379) and _reachable("127.0.0.1", 5432)):
        pytest.skip("Redis/Postgres not reachable")
    if any(_reachable("127.0.0.1", p) for p in PORTS):
        pytest.skip("ports 8301/8302 already in use")


def _env(node: str, key: str) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        APP_ENV="testing",
        APP_NAME="Kanban Live",
        APP_KEY=key,
        APP_URL="http://127.0.0.1",
        DB_URL=PG_URL,
        REDIS_URL=REDIS_URL,
        SESSION_DRIVER="redis",
        SESSION_SECURE_COOKIE="false",
        CACHE_DRIVER="redis",
        CACHE_PREFIX="kanban_cache",
        HASH_TIME_COST="1",
        HASH_MEMORY_COST="16384",
        MAIL_MAILER="memory",
        LOG_LEVEL="WARNING",
        KANBAN_NODE=node,
    )
    return env


def _flush_redis() -> None:
    import redis

    client = redis.Redis.from_url(REDIS_URL)
    try:
        for pattern in ("kanban:*", "kanban_cache:*"):
            for k in client.scan_iter(match=pattern, count=500):
                client.delete(k)
    finally:
        client.close()


def _redis_keys(pattern: str) -> list[str]:
    import redis

    client = redis.Redis.from_url(REDIS_URL)
    try:
        return sorted(k.decode() for k in client.scan_iter(match=pattern, count=500))
    finally:
        client.close()


class Node:
    def __init__(self, name: str, port: int, key: str, log: Path) -> None:
        self.name, self.port = name, port
        self.url = f"http://127.0.0.1:{port}"
        self.ws = f"ws://127.0.0.1:{port}"
        self._log = log.open("wb")
        self.proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "main.py", "serve", "--host=127.0.0.1", f"--port={port}"],
            cwd=APP_ROOT,
            env=_env(name, key),
            stdout=self._log,
            stderr=subprocess.STDOUT,
        )

    def wait_ready(self, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"node {self.name} exited early: {self._tail()}")
            try:
                if httpx.get(f"{self.url}/up", timeout=1.0).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.1)
        raise RuntimeError(f"node {self.name} not ready: {self._tail()}")

    def _tail(self) -> str:
        self._log.flush()
        return Path(self._log.name).read_text(errors="replace")[-1500:]

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self._log.close()


@pytest.fixture(scope="module")
def nodes(infra: None, tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Node, Node]]:
    key = generate_key()
    tmp = tmp_path_factory.mktemp("kanban-nodes")
    _flush_redis()
    spawned: list[Node] = []
    try:
        fresh = subprocess.run(
            [sys.executable, "main.py", "migrate:fresh", "--force"],
            cwd=APP_ROOT,
            env=_env("setup", key),
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        if fresh.returncode != 0:
            raise RuntimeError(f"migrate:fresh failed: {fresh.stdout}\n{fresh.stderr}")
        for name, port in zip("AB", PORTS, strict=True):
            spawned.append(Node(name, port, key, tmp / f"node-{name}.log"))
        for node in spawned:
            node.wait_ready()
        yield spawned[0], spawned[1]
    finally:
        for node in spawned:
            node.stop()
        _flush_redis()


async def _register(http: httpx.AsyncClient, name: str, email: str) -> None:
    await http.get("/register", headers={"Accept": "text/html"})
    res = await http.post(
        "/register",
        data={
            "name": name,
            "email": email,
            "password": PASSWORD,
            "password_confirmation": PASSWORD,
        },
        headers={"Accept": "text/html", "X-XSRF-TOKEN": (http.cookies.get("XSRF-TOKEN") or "")},
    )
    assert res.status_code == 303, res.text[:300]


def _cookie_header(http: httpx.AsyncClient) -> dict[str, str]:
    return {"Cookie": "; ".join(f"{k}={v}" for k, v in http.cookies.items())}


@pytest.fixture
async def scene(nodes: tuple[Node, Node]) -> AsyncIterator[dict[str, Any]]:
    """Ada registers on node A and creates a board with a column; Bob is invited as member."""
    a, b = nodes
    suffix = os.urandom(3).hex()
    async with httpx.AsyncClient(base_url=a.url) as ada, httpx.AsyncClient(base_url=a.url) as bob:
        await _register(ada, "Ada", f"ada-{suffix}@example.com")
        await _register(bob, "Bob", f"bob-{suffix}@example.com")
        tok = {"Accept": "text/html", "X-XSRF-TOKEN": (ada.cookies.get("XSRF-TOKEN") or "")}
        res = await ada.post("/boards", data={"name": f"Live {suffix}"}, headers=tok)
        assert res.status_code == 303
        board_id = int(res.headers["location"].rsplit("/", 1)[1])
        yield {"a": a, "b": b, "ada": ada, "bob": bob, "board_id": board_id, "suffix": suffix}


def _csrf(http: httpx.AsyncClient, **extra: str) -> dict[str, str]:
    return {"X-XSRF-TOKEN": (http.cookies.get("XSRF-TOKEN") or ""), **extra}


async def _first_column(http: httpx.AsyncClient, board_id: int) -> int:
    page = await http.get(f"/boards/{board_id}", headers={"Accept": "text/html"})
    return int(extract_inertia_page(page)["props"]["columns"][0]["id"])


async def test_session_created_on_node_a_works_on_node_b(scene: dict[str, Any]) -> None:
    a, b, ada = scene["a"], scene["b"], scene["ada"]
    cookies = _cookie_header(ada)
    async with httpx.AsyncClient(base_url=b.url) as on_b:
        seen = await on_b.get("/boards", headers={"Accept": "text/html", **cookies})
        assert seen.status_code == 200 and "Boards/Index" in seen.text
        who = await on_b.get("/api/node")
        assert who.json()["node"] == "B"
        # Logging out on A invalidates the shared Redis session for B too.
        out = await ada.post("/logout", headers={"Accept": "text/html", **_csrf(ada)})
        assert out.status_code == 303
        after = await on_b.get("/boards", headers={"Accept": "text/html", **cookies})
        assert after.status_code in (302, 303) and after.headers["location"] == "/login"
    assert a.name == "A"
    # Redis holds sessions under our own prefix, never the framework default.
    assert _redis_keys("kanban:sess:*") and not _redis_keys("karu_sess:*")
    assert all("ada-" not in k for k in _redis_keys("kanban*"))  # no PII in key names


async def test_cache_invalidation_and_versions_are_shared_between_nodes(
    scene: dict[str, Any],
) -> None:
    b, ada, board_id = scene["b"], scene["ada"], scene["board_id"]
    col = await _first_column(ada, board_id)
    cookies = _cookie_header(ada)
    async with httpx.AsyncClient(base_url=b.url, headers=cookies) as on_b:
        first = (await on_b.get(f"/api/boards/{board_id}/summary")).json()
        assert first["node"] == "B" and first["summary"]["cards"] == 0
        assert _redis_keys(f"kanban_cache:v:board:{board_id}:summary")

        created = await ada.post(
            f"/api/boards/{board_id}/cards",
            json={"title": "from A", "column_id": col},
            headers=_csrf(ada),
        )
        assert created.status_code == 201
        # Node A's listener forgot the key in Redis; node B recomputes instead of serving 0.
        second = (await on_b.get(f"/api/boards/{board_id}/summary")).json()
        assert second["summary"]["cards"] == 1
        assert second["rev"] == first["rev"] + 1

        # Same version submitted to both nodes at once: exactly one winner (409 for the loser).
        card = created.json()

        async def move(client: httpx.AsyncClient, headers: dict[str, str]) -> int:
            res = await client.post(
                f"/api/boards/{board_id}/cards/{card['id']}/move",
                json={"column_id": col, "position": 0, "version": card["version"]},
                headers=headers,
            )
            return res.status_code

        async with httpx.AsyncClient(base_url=scene["a"].url, headers=cookies) as on_a:
            codes = await asyncio.gather(
                move(on_a, _csrf(ada)), move(on_b, _csrf(ada)), move(on_a, _csrf(ada))
            )
        assert sorted(codes) == [200, 409, 409]


async def test_websocket_presence_and_broadcast_are_node_local(scene: dict[str, Any]) -> None:
    """Documents the single-node ``ChannelHub``: events only reach sockets on the same node."""
    a, b, ada, board_id = scene["a"], scene["b"], scene["ada"], scene["board_id"]
    col = await _first_column(ada, board_id)
    cookie = _cookie_header(ada)
    async with (
        websockets.connect(f"{a.ws}/ws/boards/{board_id}", additional_headers=cookie) as on_a,
        websockets.connect(f"{b.ws}/ws/boards/{board_id}", additional_headers=cookie) as on_b,
    ):
        hello_a = json.loads(await asyncio.wait_for(on_a.recv(), 5))
        hello_b = json.loads(await asyncio.wait_for(on_b.recv(), 5))
        assert hello_a["event"] == hello_b["event"] == "hello"
        assert hello_a["data"]["socket_id"] != hello_b["data"]["socket_id"]
        res = await ada.post(
            f"/api/boards/{board_id}/cards",
            json={"title": "ws", "column_id": col},
            headers=_csrf(ada),
        )
        assert res.status_code == 201
        got = json.loads(await asyncio.wait_for(on_a.recv(), 5))
        assert got["event"] == "card.created"  # same node as the HTTP request
        with pytest.raises(TimeoutError):  # other node never hears about it
            await asyncio.wait_for(on_b.recv(), 1.0)
