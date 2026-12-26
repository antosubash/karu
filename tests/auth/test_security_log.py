"""Failed and refused logins and throttled requests leave a warning line."""

from __future__ import annotations

import io
import json
import logging
from typing import Any

import pytest
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import Options, Routes, orm
from karu.auth import ModelUsers, SessionGuard
from karu.config import DatabaseConfig, LogConfig, read_testing_env
from karu.crypt import SecretStr, generate_key
from karu.db import open_db
from karu.log import create_logger
from karu.rate import Throttle
from karu.routing import Router
from karu.schema import Schema
from karu.testing import TestClient
from karu.web import Request, Response, json_response

PASSWORD = "correct-horse"


class _Base(orm.Model, DeclarativeBase):
    pass


class Account(_Base):
    __tablename__ = "accounts"

    id: Mapped[int | None] = mapped_column(primary_key=True, default=None)
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN)
    token_hash: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)

    def auth_id(self) -> int:
        assert self.id is not None
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.token_hash = token


async def _database() -> Any:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    await Schema(db).create(
        "accounts",
        lambda t: (
            t.id(),
            t.string("email", 255),
            t.string("password", 255),
            t.string("token_hash", 64).nullable(),
        ),
    )
    return db


def _lines(out: io.StringIO, *events: str) -> list[dict[str, Any]]:
    found = [json.loads(line) for line in out.getvalue().splitlines()]
    return [line for line in found if line["event"] in events]


def _options(api: Any, out: io.StringIO, db: Any = None) -> Options:
    env = {"APP_KEY": generate_key(), "HASH_TIME_COST": "1", "HASH_MEMORY_COST": "16384"}
    logger = create_logger(LogConfig(format="json"), stream=out)
    return Options(env=read_testing_env(env), db=db, logger=logger, routes=Routes(api=api))


async def test_failed_and_refused_logins_are_logged_without_what_was_typed() -> None:
    db = await _database()
    users = ModelUsers(Account, remember_token_col="token_hash", db=db)
    guard = SessionGuard(users)

    async def login(request: Request) -> Response:
        form = await request.json()
        found = await guard.attempt_throttled(
            request, form["email"], form["password"], max_attempts=2
        )
        return json_response({"ok": found is not None}, status=200 if found else 401)

    def api(router: Router) -> None:
        router.post("/login", login).name("login")

    out = io.StringIO()
    async with TestClient(_options(api, out, db)) as client:
        hashed = await client.app.hasher.make(PASSWORD)
        async with db.session() as s:
            s.add(Account(email="ada@example.com", password=hashed))
        body = {"email": "ada@example.com", "password": "wrong-Secret1"}
        (await client.post("/api/login", json=body)).assert_status(401)
        typed = {"email": "Tr0ub4dor&3", "password": "wrong-Secret2"}
        for status in (401, 401, 429, 429, 429):
            (await client.post("/api/login", json=typed)).assert_status(status)

    failed = _lines(out, "auth.login.failed")
    assert len(failed) == 3
    assert failed[0]["level"] == "warning"
    assert failed[0]["user_id"] == 1 and failed[0]["user_type"].endswith("Account")
    assert failed[0]["route"] == "login" and failed[0]["client"] == "127.0.0.1"
    assert "user_id" not in failed[1]
    assert len(_lines(out, "auth.login.throttled")) == 1  # once per window, however many follow
    await db.close()
    for text in ("wrong-Secret", "Tr0ub4dor", "ada@example.com"):
        assert text not in out.getvalue()


async def test_throttle_logs_the_first_refusal_of_each_window_and_key() -> None:
    async def ping(request: Request) -> Response:
        return json_response({})

    def api(router: Router) -> None:
        router.get("/ping", ping).name("ping").middleware(Throttle(1, 60))

    out = io.StringIO()
    async with TestClient(_options(api, out)) as client:
        client.freeze_time()
        for _ in range(2):
            (await client.get("/api/ping")).assert_status(200)
            for _ in range(3):
                (await client.get("/api/ping")).assert_status(429)
            client.travel(61)

    refused = _lines(out, "http.request.throttled")
    assert len(refused) == 2
    assert refused[0]["route"] == "ping" and refused[0]["client"] == "127.0.0.1"
    assert refused[0]["limit"] == 1 and refused[0]["retry_after"] == 60


async def test_a_stdlib_logger_gets_the_line_too(caplog: pytest.LogCaptureFixture) -> None:
    async def ping(request: Request) -> Response:
        return json_response({})

    def api(router: Router) -> None:
        router.get("/ping", ping).middleware(Throttle(1, 60))

    logger = logging.getLogger("test.karu.security_log")
    async with TestClient(Options(logger=logger, routes=Routes(api=api))) as client:
        with caplog.at_level(logging.WARNING, logger=logger.name):
            (await client.get("/api/ping")).assert_status(200)
            (await client.get("/api/ping")).assert_status(429)

    assert "http.request.throttled" in caplog.text and "127.0.0.1" in caplog.text
