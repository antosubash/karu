"""Regression tests: TestClient acting_as/without_csrf/travel, PrecognitionClient, MailFake."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest

from karu import App, Options, Routes
from karu.auth import SessionGuard
from karu.auth.middleware import Authenticate
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.session import EncryptCookies, MemorySessionStore, StartSession, ValidateCSRFToken
from karu.testing import TestClient
from karu.web import Request
from karu.web.response import json_response


@dataclass
class _User:
    id: int
    name: str

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return "x"

    def remember_token(self) -> str | None:
        return None

    def set_remember_token(self, token: str | None) -> None:
        return None


class _Users:
    def __init__(self, *users: _User) -> None:
        self._by_id = {u.id: u for u in users}

    async def find_by_id(self, user_id: int | str) -> _User | None:
        return self._by_id.get(int(user_id))

    async def find_by_email(self, email: str) -> _User | None:
        return None

    async def update_remember_token(self, user: _User, raw_token: str | None) -> None:
        return None

    async def update_password(
        self, user: _User, hashed_password: str, *, verified: str | None = None
    ) -> bool:
        del user, hashed_password, verified
        return True


def _make_app(users: _Users) -> App:
    store = MemorySessionStore()
    guard = SessionGuard(users)

    def _routes(r: Any) -> None:
        async def me(req: Request) -> Any:
            from karu.auth import user

            u = user(_User)
            return json_response({"name": u.name if u else None})

        async def submit(req: Request) -> Any:
            return json_response({"ok": True})

        r.get("/me", me)
        r.post("/submit", submit)
        r.middleware(Authenticate(guard)).group(lambda g: g.get("/guarded", me))

    def _mw(stacks: Any) -> None:
        stacks.web.append(EncryptCookies())
        stacks.web.append(StartSession(store, lottery=(0, 100)))
        stacks.web.append(ValidateCSRFToken())

    return App(
        Options(
            env=read_testing_env({"APP_KEY": generate_key(), "SESSION_SECURE_COOKIE": "false"}),
            routes=Routes(web=_routes),
            middleware=_mw,
        )
    )


JSON = {"Accept": "application/json"}


async def test_without_csrf_skips_csrf_only_inside_context() -> None:
    app = _make_app(_Users())
    try:
        async with TestClient(app) as client:
            assert (await client.post("/submit", headers=JSON)).status_code == 419
            with client.without_csrf():
                assert (await client.post("/submit", headers=JSON)).status_code == 200
            assert (await client.post("/submit", headers=JSON)).status_code == 419
    finally:
        await app.close()


async def test_acting_as_authenticates_through_the_session_guard() -> None:
    alice = _User(1, "alice")
    app = _make_app(_Users(alice, _User(2, "bob")))
    try:
        async with TestClient(app) as client:
            assert (await client.get("/guarded", headers=JSON)).status_code == 401
            with client.acting_as(alice):
                res = await client.get("/guarded", headers=JSON)
                assert res.status_code == 200
                assert res.json() == {"name": "alice"}
            assert (await client.get("/guarded", headers=JSON)).status_code == 401

            # Non-context usage is sticky until cleared; raw ids are accepted.
            client.acting_as(2)
            assert (await client.get("/guarded", headers=JSON)).json() == {"name": "bob"}
            client.acting_as(None)
            assert (await client.get("/guarded", headers=JSON)).status_code == 401
    finally:
        await app.close()


async def test_acting_as_rejects_objects_without_auth_id() -> None:
    app = _make_app(_Users())
    try:
        async with TestClient(app) as client:
            with pytest.raises(TypeError, match="auth_id"):
                client.acting_as(object())
    finally:
        await app.close()


async def test_precognition_client_post_json() -> None:
    app = _make_app(_Users())
    seen: dict[str, Any] = {}

    def _routes(r: Any) -> None:
        async def echo(req: Request) -> Any:
            seen["precognition"] = req.headers.get("precognition")
            seen["body"] = await req.json()
            return json_response({"ok": True})

        r.post("/echo", echo)

    app2 = App(Options(env=read_testing_env(), routes=Routes(web=_routes)))
    try:
        async with TestClient(app2) as client:
            await client.with_precognition("name").post_json("/echo", {"a": 1})
            assert seen == {"precognition": "true", "body": {"a": 1}}
            await client.with_precognition().post_json("/echo")
            assert seen["body"] == {}
    finally:
        await app.close()
        await app2.close()


async def test_travel_accepts_seconds_and_rejects_bad_types() -> None:
    app = App(Options(env=read_testing_env()))
    try:
        async with TestClient(app) as client:
            client.freeze_time()
            before = app.clock.now()
            client.travel(30)
            assert app.clock.now() - before == timedelta(seconds=30)
            client.travel(1.5)
            assert app.clock.now() - before == timedelta(seconds=31.5)
            with pytest.raises(TypeError, match="timedelta"):
                client.travel("soon")  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
            with pytest.raises(TypeError, match="timedelta"):
                client.travel(True)  # bool is not a duration
    finally:
        await app.close()


class _Welcome:
    pass


class _Other:
    pass


async def test_mailfake_assert_queued_ergonomics() -> None:
    stub: Any = object()
    app = App(Options(env=read_testing_env()))
    try:
        async with TestClient(app) as client:
            with client.fake_mail() as fake:
                fake.assert_nothing_queued()
                with pytest.raises(AssertionError, match="queued"):
                    fake.assert_queued()
                fake._intercept(
                    "queue",
                    {"mailable": _Welcome(), "message": stub, "mailer": "m", "queue": None},
                )
                fake.assert_queued()
                fake.assert_queued(_Welcome)
                fake.assert_queued(lambda m: isinstance(m, _Welcome))
                fake.assert_queued(_Welcome, lambda m: True)
                fake.assert_queued_times(_Welcome, 1)
                fake.assert_queued_times(1)
                with pytest.raises(AssertionError):
                    fake.assert_queued_times(_Welcome, 2)
                with pytest.raises(AssertionError):
                    fake.assert_nothing_queued()
                fake.assert_not_queued(_Other)
                with pytest.raises(AssertionError):
                    fake.assert_not_queued(_Welcome)
    finally:
        await app.close()


async def test_mailfake_assert_sent_times_supports_count_and_class_forms() -> None:
    stub: Any = object()
    app = App(Options(env=read_testing_env()))
    try:
        async with TestClient(app) as client:
            with client.fake_mail() as fake:
                fake.assert_sent_times(0)
                fake.assert_sent_times(_Welcome, 0)
                fake._intercept(
                    "send",
                    {"mailable": _Welcome(), "message": stub, "mailer": "m"},
                )
                fake._intercept(
                    "send",
                    {"mailable": _Other(), "message": stub, "mailer": "m"},
                )

                fake.assert_sent_times(2)
                fake.assert_sent_times(_Welcome, 1)
                fake.assert_sent_times(_Other, 1)

                with pytest.raises(
                    AssertionError, match=r"Expected an email to be sent 3 time\(s\), got 2\."
                ):
                    fake.assert_sent_times(3)

                with pytest.raises(
                    AssertionError,
                    match=r"Expected mailable _Welcome to be sent 2 time\(s\), got 1\.",
                ):
                    fake.assert_sent_times(_Welcome, 2)

                untyped_fake: Any = fake
                with pytest.raises(TypeError, match="requires a count"):
                    untyped_fake.assert_sent_times(_Welcome)

                with pytest.raises(TypeError, match="single count"):
                    untyped_fake.assert_sent_times(1, 2)

                with pytest.raises(TypeError, match="mailable class or an int count"):
                    untyped_fake.assert_sent_times(True)

                with pytest.raises(TypeError, match="expects an int count"):
                    untyped_fake.assert_sent_times(_Welcome, True)

                with pytest.raises(TypeError, match="expects an int count"):
                    untyped_fake.assert_sent_times(_Welcome, "1")
    finally:
        await app.close()
