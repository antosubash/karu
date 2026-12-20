"""Test helpers shared by the in-process and integration suites (not imported by the app)."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from kanban.bootstrap import create_options
from kanban.models import Board, Column, User
from karu import model
from karu.config import Env, read_testing_env
from karu.crypt import generate_key
from karu.testing import TestClient, TestResponse

PASSWORD = "correct horse battery"  # noqa: S105 - test credential
HTML = {"Accept": "text/html"}


def testing_env(tmp_path: Path, **extra: str) -> Env:
    values = {
        "APP_NAME": "Kanban Live",
        "APP_KEY": generate_key(),
        "APP_URL": "http://localhost",
        "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'kanban.db'}",
        "SESSION_SECURE_COOKIE": "false",
        "SESSION_DRIVER": "memory",
        "HASH_TIME_COST": "1",
        "HASH_MEMORY_COST": "16384",
        "HASH_PARALLELISM": "1",
        "MAIL_MAILER": "memory",
        **extra,
    }
    return read_testing_env(values)


@asynccontextmanager
async def kanban_client(tmp_path: Path, **extra: str) -> AsyncGenerator[TestClient]:
    async with TestClient(create_options(testing_env(tmp_path, **extra))) as client:
        yield client


def csrf_headers(client: TestClient) -> dict[str, str]:
    """Headers a browser/Inertia client sends back from the readable ``XSRF-TOKEN`` cookie."""
    return {"X-XSRF-TOKEN": client.cookies.get("XSRF-TOKEN", "")}


async def make_user(client: TestClient, name: str = "Ada", email: str | None = None) -> User:
    hashed = await client.app.hasher.make(PASSWORD)
    return await model.create(
        User,
        {"name": name, "email": email or f"{name.lower()}@example.com", "password": hashed},
        db=client.app.db,
    )


async def login(client: TestClient, email: str, password: str = PASSWORD) -> TestResponse:
    await client.get("/login", headers=HTML)
    return await client.post(
        "/login",
        data={"email": email, "password": password},
        headers={**HTML, **csrf_headers(client)},
    )


async def make_board(
    client: TestClient, owner: User, *members: User, name: str = "Roadmap"
) -> Board:
    """Board with default columns; ``owner`` gets the owner role, others ``member``."""
    db = client.app.db
    board = await model.create(
        Board,
        {"owner_id": owner.id, "name": name, "slug": name.lower().replace(" ", "-")},
        db=db,
    )
    await model.attach(board, owner, pivot={"role": "owner"}, relation="members", db=db)
    for member in members:
        await model.attach(board, member, pivot={"role": "member"}, relation="members", db=db)
    for i, col in enumerate(("To do", "Doing", "Done")):
        await model.create(Column, {"board_id": board.id, "name": col, "position": i}, db=db)
    return board


async def columns_of(client: TestClient, board: Board) -> list[Column]:
    return await (
        model.query(Column, db=client.app.db).where("board_id", board.id).order_by("position").get()
    )


def api(board: Board, tail: str = "") -> str:
    return f"/api/boards/{board.id}{tail}"


def json_headers(client: TestClient, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    return {**csrf_headers(client), **(extra or {})}


__all__ = [
    "HTML",
    "PASSWORD",
    "LiveApp",
    "api",
    "columns_of",
    "csrf_headers",
    "json_headers",
    "kanban_client",
    "live_app",
    "login",
    "make_board",
    "make_user",
    "testing_env",
]


# ---------------------------------------------------------------------------
# Live in-process server (real sockets, one process) for WebSocket tests
# ---------------------------------------------------------------------------


class LiveApp:
    """A running uvicorn server around an ``App`` plus helpers for cookie-authenticated clients."""

    def __init__(self, app: Any, port: int) -> None:
        self.app = app
        self.port = port
        self.http_url = f"http://127.0.0.1:{port}"
        self.ws_url = f"ws://127.0.0.1:{port}"

    async def login(self, http: Any, email: str, password: str = PASSWORD) -> str:
        """Log in over real HTTP; returns the ``Cookie`` header value for WebSocket handshakes."""
        await http.get("/login", headers=HTML)
        res = await http.post(
            "/login",
            data={"email": email, "password": password},
            headers={**HTML, "X-XSRF-TOKEN": (http.cookies.get("XSRF-TOKEN") or "")},
        )
        if res.status_code not in (302, 303):
            raise RuntimeError(f"login failed: {res.status_code} {res.text[:200]}")
        return "; ".join(f"{k}={v}" for k, v in http.cookies.items())


@asynccontextmanager
async def live_app(tmp_path: Path, **extra: str) -> AsyncGenerator[LiveApp]:
    import asyncio
    import socket

    import uvicorn

    from karu import App

    app = App(create_options(testing_env(tmp_path, **extra)))
    async with app.scope():
        await app.migrator().run()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(64)
    server = uvicorn.Server(
        uvicorn.Config(app, log_level="error", ws="websockets-sansio", proxy_headers=False)
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if task.done():
                task.result()
            await asyncio.sleep(0.02)
        yield LiveApp(app, sock.getsockname()[1])
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=10.0)
        sock.close()
        await app.close()
