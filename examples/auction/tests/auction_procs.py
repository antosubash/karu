"""Process harness for the integration tier: real uvicorn nodes, scheduler and queue workers."""

from __future__ import annotations

import contextlib
import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any, LiteralString

import httpx

from karu.crypt import generate_key

APP_ROOT = Path(__file__).resolve().parent.parent
PG_URL = os.environ.get("AUCTION_TEST_DB_URL", "postgresql://postgres@127.0.0.1:5432/auction")
REDIS_URL = os.environ.get("AUCTION_TEST_REDIS_URL", "redis://127.0.0.1:6379/1")
PORTS = (8101, 8102)
_KEY = generate_key()


def _port_open(host: str, port: int) -> bool:
    with contextlib.closing(socket.socket()) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def services_available() -> str | None:
    """Return a skip reason when Redis or Postgres is unreachable, else ``None``."""
    if not _port_open("127.0.0.1", 6379):
        return "Redis not reachable on 127.0.0.1:6379"
    if not _port_open("127.0.0.1", 5432):
        return "Postgres not reachable on 127.0.0.1:5432"
    return None


def proc_env(**extra: str) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "APP_KEY": _KEY,
            "APP_ENV": "local",
            "APP_URL": "http://127.0.0.1:8101",
            "DB_URL": PG_URL,
            "DB_POOL_SIZE": "10",
            "CACHE_DRIVER": "redis",
            "CACHE_URL": REDIS_URL,
            "CACHE_PREFIX": "auction:",
            "REDIS_URL": REDIS_URL,
            "QUEUE_DRIVER": "redis",
            "MAIL_MAILER": "log",
            "HASH_TIME_COST": "1",
            "HASH_MEMORY_COST": "8192",
            "TRUSTED_PROXIES": "",
            "LOG_CHANNEL": "stderr",
            "AUCTION_BID_RATE_PER_MINUTE": "0",
            "AUCTION_API_THROTTLE": "0",
            "AUCTION_RELAY_INTERVAL": "0.2",
            "AUCTION_SSE_POLL_INTERVAL": "0.1",
            "PYTHONUNBUFFERED": "1",
        }
    )
    env.update(extra)
    return env


def reset_state() -> None:
    """Fresh Postgres schema + only *our* Redis keys (prefix scoped; DB 1 is ours)."""
    import redis

    client = redis.Redis.from_url(REDIS_URL)
    for pattern in ("auction:*", "karu_q:*", "throttle:*"):
        for key in client.scan_iter(pattern):
            client.delete(key)
    client.close()
    result = run_cli(["migrate:fresh", "--force"])
    if result.returncode != 0:
        raise RuntimeError(f"migrate:fresh failed:\n{result.stdout}\n{result.stderr}")


def run_cli(args: list[str], **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "main.py", *args],
        cwd=APP_ROOT,
        env=proc_env(**env),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


class Proc:
    """A spawned ``main.py`` process whose output is captured in a temp file."""

    def __init__(self, args: list[str], **env: str) -> None:
        self.args = args
        self._log = tempfile.NamedTemporaryFile("w+", suffix=".log", delete=False)  # noqa: SIM115
        self.popen = subprocess.Popen(
            [sys.executable, "main.py", *args],
            cwd=APP_ROOT,
            env=proc_env(**env),
            stdout=self._log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    def output(self) -> str:
        self._log.flush()
        return Path(self._log.name).read_text()

    def wait(self, timeout: float = 60.0) -> str:
        self.popen.wait(timeout=timeout)
        return self.output()

    def stop(self) -> None:
        if self.popen.poll() is None:
            self.popen.terminate()
            try:
                self.popen.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.popen.kill()
                self.popen.wait(timeout=5)
        self._log.close()
        with contextlib.suppress(OSError):
            Path(self._log.name).unlink()


@contextlib.contextmanager
def nodes(count: int = 2, **env: str) -> Generator[list[str]]:
    """Start ``count`` uvicorn nodes; always terminated on exit. Yields their base URLs."""
    procs: list[Proc] = []
    try:
        for i in range(count):
            procs.append(Proc(["serve", f"--port={PORTS[i]}"], **env))
        urls = [f"http://127.0.0.1:{PORTS[i]}" for i in range(count)]
        for url, proc in zip(urls, procs, strict=True):
            _wait_healthy(url, proc)
        yield urls
    finally:
        for proc in procs:
            proc.stop()


def _wait_healthy(url: str, proc: Proc, timeout: float = 40.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.popen.poll() is not None:
            raise RuntimeError(f"node exited early:\n{proc.output()}")
        try:
            if httpx.get(f"{url}/up", timeout=1.0).status_code == 200:
                return
        except httpx.HTTPError:
            time.sleep(0.2)
    raise RuntimeError(f"node {url} not healthy:\n{proc.output()}")


def sql(statement: LiteralString, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    import psycopg

    with psycopg.connect(PG_URL, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute(statement, params)
        return cur.fetchall() if cur.description else []
