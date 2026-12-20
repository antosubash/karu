"""Process-level helpers for integration tests: spawn/kill real uvicorn nodes and workers."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from relay_testkit import APP_KEY, PG_URL, REDIS_URL, RELAY_ROOT

NODE_PORTS = (8501, 8502, 8503)


def base_env(prefix: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("RELAY_", "APP_", "DB_"))}
    env.update(
        {
            "APP_ENV": "local",
            "APP_KEY": APP_KEY,
            "APP_URL": "http://127.0.0.1:8501",
            "TRUSTED_PROXIES": "",
            "DB_URL": PG_URL,
            "REDIS_URL": REDIS_URL,
            "QUEUE_DRIVER": "redis",
            "CACHE_DRIVER": "redis",
            "MAIL_MAILER": "log",
            "LOG_CHANNEL": "stderr",
            "LOG_LEVEL": "WARNING",
            "RELAY_BRIDGE": "redis",
            "RELAY_PREFIX": prefix,
            "RELAY_HEARTBEAT": "0.5s",
            "RELAY_PRESENCE_TTL": "2s",
            "RELAY_OUTBOX_SIZE": "64",
            "PYTHONUNBUFFERED": "1",
        }
    )
    return env


def run_cli(env: dict[str, str], *args: str, timeout: float = 60) -> str:
    proc = subprocess.run(  # noqa: S603 - fixed interpreter + our own main.py
        [sys.executable, "main.py", *args],
        cwd=RELAY_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"{args} failed: {proc.stdout}\n{proc.stderr}")
    return proc.stdout


@dataclass
class Cluster:
    prefix: str
    logdir: Path
    procs: dict[str, subprocess.Popen[bytes]] = field(default_factory=dict)

    @property
    def env(self) -> dict[str, str]:
        return base_env(self.prefix)

    def spawn(self, name: str, args: list[str], extra: dict[str, str] | None = None) -> None:
        env = {**self.env, **(extra or {})}
        with (self.logdir / f"{name}.log").open("ab") as log:
            self.procs[name] = subprocess.Popen(  # noqa: S603
                [sys.executable, "main.py", *args],
                cwd=RELAY_ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

    def start_node(self, i: int) -> str:
        name = f"node-{i}"
        port = NODE_PORTS[i - 1]
        self.spawn(name, ["serve", "--host=127.0.0.1", f"--port={port}"], {"RELAY_NODE_ID": name})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            proc = self.procs[name]
            if proc.poll() is not None:
                raise RuntimeError(f"{name} exited: {self.log(name)}")
            with contextlib.suppress(httpx.HTTPError):
                if httpx.get(f"http://127.0.0.1:{port}/up", timeout=0.5).status_code == 200:
                    return f"ws://127.0.0.1:{port}"
            time.sleep(0.1)
        raise RuntimeError(f"{name} did not come up: {self.log(name)}")

    def kill(self, name: str, sig: int = signal.SIGKILL) -> None:
        proc = self.procs.pop(name, None)
        if proc is None or proc.poll() is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, sig)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)

    def stop_all(self) -> None:
        for name in list(self.procs):
            self.kill(name, signal.SIGTERM)

    def log(self, name: str) -> str:
        path = self.logdir / f"{name}.log"
        return path.read_text(errors="replace")[-3000:] if path.exists() else ""

    def http(self, i: int, method: str, path: str, token: str | None = None, **kw: Any) -> Any:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        url = f"http://127.0.0.1:{NODE_PORTS[i - 1]}{path}"
        res = httpx.request(method, url, headers=headers, timeout=10, **kw)
        res.raise_for_status()
        return res.json()

    def nodes(self) -> list[str]:
        out = run_cli(self.env, "relay:nodes", "--json")
        return sorted(n["node"] for n in json.loads(out))
