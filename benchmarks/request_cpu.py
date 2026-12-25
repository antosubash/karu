"""Measure the CPU time that Karu spends on a request, without a server or a network.

    uv run python benchmarks/request_cpu.py --save before.json
    uv run python benchmarks/request_cpu.py --compare before.json

The database is a temporary SQLite file. ``--db-url`` uses another one instead, in which the
script creates the table ``karu_benchmark`` and drops it at the end. Close other programs, and
don't trust a difference of less than about 5%: run it again.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import os
import tempfile
import time
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, Routes, db, orm
from karu.config import read_testing_env
from karu.routing import Router
from karu.schema import Schema
from karu.web import Request, Response, json_response

ROUNDS = 12
ROUND_SECONDS = 0.2
BODY = b'{"name": "first", "tags": ["a", "b"]}'


class Base(orm.Model, DeclarativeBase):
    pass


class Item(Base):
    __tablename__ = "karu_benchmark"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]


class NewItem(BaseModel):
    name: str
    tags: list[str]


async def plain(request: Request) -> Response:
    del request
    return json_response({"status": "ok"})


async def validated(request: Request) -> Response:
    data = await request.validate(NewItem)
    return json_response({"name": data.name, "tags": len(data.tags)})


async def session_row(request: Request) -> Response:
    del request
    async with db.session() as session:
        item = await session.get(Item, 1)
    return json_response(item)


async def builder_row(request: Request) -> Response:
    del request
    return json_response(await db.table("karu_benchmark").where("id", 1).first())


async def builder_rows(request: Request) -> Response:
    del request
    return json_response(await db.table("karu_benchmark").order_by("id").limit(50).get())


def routes(router: Router) -> None:
    router.get("/plain", plain)
    router.post("/validated", validated)
    router.get("/session-row", session_row)
    router.get("/builder-row", builder_row)
    router.get("/builder-rows", builder_rows)


CASES = {
    "JSON": ("GET", "/api/plain"),
    "validated JSON body": ("POST", "/api/validated"),
    "one row, session": ("GET", "/api/session-row"),
    "one row, query builder": ("GET", "/api/builder-row"),
    "50 rows, query builder": ("GET", "/api/builder-rows"),
}


def request_scope(method: str, path: str) -> dict[str, Any]:
    headers = [(b"host", b"localhost")]
    if method == "POST":
        headers += [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(BODY)).encode()),
        ]
    return {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 5000),
        "server": ("127.0.0.1", 8000),
    }


async def send_request(app: App, method: str, path: str) -> None:
    async def receive() -> MutableMapping[str, Any]:
        return {"type": "http.request", "body": BODY if method == "POST" else b""}

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start" and message["status"] != 200:
            raise RuntimeError(f"{method} {path} answered {message['status']}")

    await app(request_scope(method, path), receive, send)


async def _cpu_seconds(app: App, method: str, path: str, count: int) -> float:
    started = time.process_time()
    for _ in range(count):
        await send_request(app, method, path)
    return time.process_time() - started


async def cpu_microseconds(
    app: App, method: str, path: str, *, rounds: int, round_seconds: float
) -> float:
    """Return the CPU time of all threads for one request, in the fastest round.

    Other programs can only make a round slower, so the fastest one varies the least.
    """
    count = 50
    while (spent := await _cpu_seconds(app, method, path, count)) < round_seconds:
        # Also fills caches. The clock of some systems doesn't see a short round at all.
        count = (
            count * 2 if spent == 0 else max(count + 1, math.ceil(count * round_seconds / spent))
        )
    times = [await _cpu_seconds(app, method, path, count) for _ in range(rounds)]
    return min(times) / count * 1e6


async def measure(
    db_url: str, *, rounds: int = ROUNDS, round_seconds: float = ROUND_SECONDS
) -> dict[str, float]:
    """Return the microseconds for each case, with the settings of production."""
    env = read_testing_env(
        {"APP_ENV": "production", "APP_URL": "http://localhost", "DB_URL": db_url}
        | {"LOG_CHANNEL": "stderr", "LOG_LEVEL": "info"}
    )
    # The access log is part of the work of a request, but not of this script's output.
    with Path(os.devnull).open("w") as nowhere, contextlib.redirect_stderr(nowhere):
        app = App(Options(env=env, routes=Routes(api=routes)))
        async with app:
            schema = Schema(app.db)
            await schema.create("karu_benchmark", lambda t: (t.id(), t.string("name", 100)))
            try:
                await app.db.table("karu_benchmark").insert_many(
                    [{"name": f"item {number}"} for number in range(1, 101)]
                )
                return {
                    name: await cpu_microseconds(
                        app, method, path, rounds=rounds, round_seconds=round_seconds
                    )
                    for name, (method, path) in CASES.items()
                }
            finally:
                await schema.drop("karu_benchmark")


def report(results: dict[str, float], before: dict[str, float]) -> str:
    lines = [f"{'':24}{'us/request':>12}" + (f"{'before':>12}{'change':>10}" if before else "")]
    for name, value in results.items():
        line = f"{name:24}{value:12.0f}"
        if name in before:
            line += f"{before[name]:12.0f}{(value / before[name] - 1) * 100:+9.1f}%"
        lines.append(line)
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--db-url", help="for example postgresql://user:secret@localhost/scratch")
    parser.add_argument("--save", type=Path, help="write the results to this JSON file")
    parser.add_argument("--compare", type=Path, help="show the change since this saved file")
    options = parser.parse_args()
    before = json.loads(options.compare.read_text()) if options.compare else {}
    with tempfile.TemporaryDirectory() as folder:
        results = asyncio.run(measure(options.db_url or f"sqlite:///{folder}/benchmark.db"))
    print(report(results, before))
    if options.save:
        options.save.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
