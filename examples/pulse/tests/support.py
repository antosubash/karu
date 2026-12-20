"""Helpers for integration tests: real processes, Postgres/Redis access, cleanup."""

from __future__ import annotations

import contextlib
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping
from pathlib import Path

import httpx

PULSE_ROOT = Path(__file__).resolve().parent.parent
PG_URL = "postgresql://postgres@127.0.0.1:5432/pulse"
REDIS_URL = "redis://127.0.0.1:6379/4"
ADMIN_TOKEN = "integration-admin-token"


def services_available() -> str | None:
    """Return a skip reason, or None when Postgres and Redis (DB 4) are reachable."""
    for name, port in (("postgres", 5432), ("redis", 6379)):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        except OSError:
            return f"{name} is not reachable on 127.0.0.1:{port}"
    return None


def _session_key() -> str:
    from karu.crypt import generate_key

    return generate_key()


APP_KEY = os.environ.get("PULSE_TEST_APP_KEY") or _session_key()  # one key for all processes


def base_env(**extra: str) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "APP_ENV": "production",
            "APP_KEY": APP_KEY,
            "APP_URL": "http://127.0.0.1:8401",
            "TRUSTED_PROXIES": "",
            "DB_URL": PG_URL,
            "DB_READ_URLS": PG_URL + "?application_name=pulse-replica",
            "DB_POOL_SIZE": "4",
            "DB_MAX_OVERFLOW": "4",
            "REDIS_URL": REDIS_URL,
            "CACHE_DRIVER": "redis",
            "CACHE_PREFIX": "pulse",
            "QUEUE_DRIVER": "redis",
            "LOG_CHANNEL": "stderr",
            "LOG_LEVEL": "WARNING",
            "PULSE_ADMIN_TOKEN": ADMIN_TOKEN,
            "PULSE_ROLLUP_INTERVAL": "3600",
            "PULSE_SAMPLE_ODDS": "0/1",
            "PULSE_PRUNE_ODDS": "0/1",
            "PYTHONUNBUFFERED": "1",
        }
    )
    env.update(extra)
    return env


class Proc:
    """A spawned process whose output goes to a file; always killed on exit."""

    def __init__(self, args: list[str], env: Mapping[str, str], log: Path) -> None:
        self.log = log
        self._fh = log.open("wb")
        self.popen = subprocess.Popen(  # noqa: S603
            args, cwd=PULSE_ROOT, env=dict(env), stdout=self._fh, stderr=subprocess.STDOUT
        )

    def output(self) -> str:
        self._fh.flush()
        return self.log.read_text(errors="replace")

    def stop(self) -> None:
        if self.popen.poll() is None:
            self.popen.terminate()
            try:
                self.popen.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.popen.kill()
                self.popen.wait(timeout=5)
        self._fh.close()


def spawn(args: list[str], env: Mapping[str, str], log: Path) -> Proc:
    return Proc([sys.executable, *args], env, log)


def wait_http(url: str, proc: Proc, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.popen.poll() is not None:
            raise RuntimeError(f"process exited early:\n{proc.output()}")
        try:
            if httpx.get(url, timeout=1.0).status_code < 500:
                return
        except httpx.HTTPError:
            time.sleep(0.15)
    raise TimeoutError(f"{url} not ready:\n{proc.output()}")


@contextlib.contextmanager
def server(port: int, tmp: Path, **extra: str) -> Iterator[Proc]:
    env = base_env(APP_URL=f"http://127.0.0.1:{port}", **extra)
    proc = spawn(["main.py", "serve", f"--port={port}"], env, tmp / f"server-{port}.log")
    try:
        wait_http(f"http://127.0.0.1:{port}/api/ping", proc)
        yield proc
    finally:
        proc.stop()


def run_cli(
    tmp: Path, *args: str, timeout: float = 60.0, **extra: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, "main.py", *args],
        cwd=PULSE_ROOT,
        env=base_env(**extra),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def pg():  # type: ignore[no-untyped-def]
    import psycopg

    return psycopg.connect(PG_URL, autocommit=True)


def reset_state(tmp: Path) -> None:
    """Fresh schema in the (app-private) pulse DB and no leftover ``pulse:*`` Redis keys."""
    res = run_cli(tmp, "migrate:fresh", "--force")
    if res.returncode != 0:
        raise RuntimeError(res.stdout + res.stderr)
    import redis

    client = redis.Redis.from_url(REDIS_URL)
    for key in client.scan_iter("pulse:*"):
        client.delete(key)
    client.close()


def admin(port: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {ADMIN_TOKEN}"}


def make_key(port: int, name: str, rate_limit: int = 1_000_000) -> str:
    res = httpx.post(
        f"http://127.0.0.1:{port}/api/admin/keys",
        json={"name": name, "rate_limit": rate_limit},
        headers=admin(port),
        timeout=10,
    )
    res.raise_for_status()
    return str(res.json()["key"])
