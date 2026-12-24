"""Round-3 regressions: web / testing helpers / db transactions / mail fakes / auth wiring."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from karu import App, Options, Routes
from karu.auth import Authenticate
from karu.config.env import read_testing_env
from karu.db.errors import TransactionConcurrencyError
from karu.mail.builder import Email
from karu.mail.manager import Mailer
from karu.migrate import Migration
from karu.schema import Schema
from karu.session import EncryptCookies, StartSession
from karu.testing import TestClient
from karu.testing.mail import MailFake
from karu.web import Request, abort, json_response

JSON = {"Accept": "application/json"}


# --- N1: concurrent requests under refresh_database serialize ---------------------------------


def _items_migration() -> Migration:
    async def up(schema: Schema) -> None:
        await schema.create("items", lambda t: (t.id(), t.string("label", 50)))

    return Migration(name="m001_items", up=up)


async def test_concurrent_requests_under_refresh_database_serialize() -> None:
    def routes(r: Any) -> None:
        async def read(req: Request) -> Any:
            return json_response({"n": await req.app.db.table("items").count()})

        async def write(req: Request) -> Any:
            await req.app.db.table("items").insert({"label": "x"})
            return json_response({"ok": True})

        r.get("/read", read)
        r.post("/write", write)

    opts = Options(
        env=read_testing_env({"DB_URL": "sqlite+aiosqlite:///:memory:"}),
        routes=Routes(web=routes),
        migrations=(_items_migration(),),
    )
    async with TestClient(opts) as client:
        await client.app.migrator().run()
        async with client.refresh_database():
            with client.without_csrf():
                results = await asyncio.gather(
                    *[client.get("/read") for _ in range(15)],
                    *[client.post("/write") for _ in range(10)],
                )
            assert [r.status_code for r in results] == [200] * 25
            assert (await client.get("/read")).json()["n"] == 10


async def test_real_concurrency_outside_test_transaction_still_guarded() -> None:
    opts = Options(env=read_testing_env({"DB_URL": "sqlite+aiosqlite:///:memory:"}))
    async with TestClient(opts) as client, client.scope(), client.app.db.transaction() as tx:
        with pytest.raises(TransactionConcurrencyError), tx.acquire_guard(), tx.acquire_guard():
            pass


# --- N2/N8/N6: abort reasons and production env ------------------------------------------------


def _abort_app(env: dict[str, str]) -> Options:
    def routes(r: Any) -> None:
        async def a(req: Request) -> Any:
            return abort(403, "nope")

        async def b(req: Request) -> Any:
            return abort(410, "gone", reason="book-retired")

        async def c(req: Request) -> Any:
            return abort(410, "gone")

        async def d(req: Request) -> Any:
            req.set_reason("quota-exceeded")
            return abort(429, "Quota used up")

        r.get("/a", a)
        r.get("/b", b)
        r.get("/c", c)
        r.get("/d", d)

    return Options(env=read_testing_env(env), routes=Routes(web=routes))


async def test_abort_carries_reason() -> None:
    async with TestClient(_abort_app({})) as client:
        assert (await client.get("/a")).headers["x-karu-reason"] == "forbidden"
        assert (await client.get("/b")).headers["x-karu-reason"] == "book-retired"
        assert "x-karu-reason" not in (await client.get("/c")).headers
        assert (await client.get("/d")).headers["x-karu-reason"] == "quota-exceeded"


async def test_app_env_production_alone_disables_diagnostics() -> None:
    async with TestClient(_abort_app({"APP_ENV": "production"})) as client:
        resp = await client.get("/a")
        assert resp.status_code == 403
        assert "x-karu-reason" not in resp.headers
    env = read_testing_env({"APP_ENV": "production", "APP_DEBUG": "true"})
    assert env.bool_("APP_DEBUG", False) is True


def test_testing_env_provides_deterministic_app_key() -> None:
    first = read_testing_env().string("APP_KEY", "")
    assert first and first == read_testing_env().string("APP_KEY", "")
    assert read_testing_env({"APP_KEY": "base64:x"}).string("APP_KEY", "") == "base64:x"


async def test_encrypt_cookies_works_with_default_testing_env() -> None:
    def routes(r: Any) -> None:
        async def ping(req: Request) -> Any:
            return json_response({"ok": True})

        r.get("/ping", ping)

    def mw(stacks: Any) -> None:
        stacks.web.append(EncryptCookies())
        stacks.web.append(StartSession())

    opts = Options(env=read_testing_env(), routes=Routes(web=routes), middleware=mw)
    async with TestClient(opts) as client:
        assert (await client.get("/ping")).status_code == 200


# --- NEW-5: MailFake ---------------------------------------------------------------------------


async def test_mailfake_predicates_see_built_message_and_queued_not_sent(tmp_path: Path) -> None:
    from karu.mail.transports import MemoryTransport
    from karu.view import ViewEngine

    mailer = Mailer({"memory": MemoryTransport()}, default="memory", views=ViewEngine(tmp_path))
    with MailFake(mailer) as fake:
        fake.assert_nothing_sent()
        fake.assert_nothing_outgoing()
        await mailer.queue(
            Email().from_("a@x.test").to("bob@x.test").subject("Hello Bob").text("hi"),
            queue="mail",
        )
        fake.assert_nothing_sent()  # queued mail is not sent mail
        with pytest.raises(AssertionError):
            fake.assert_nothing_outgoing()
        fake.assert_queued(lambda m: m.subject == "Hello Bob")
        fake.assert_queued_to("bob@x.test")
        with pytest.raises(AssertionError):
            fake.assert_queued(lambda m: m.subject == "other")
        await mailer.send(Email().from_("a@x.test").to("c@x.test").subject("Sent one").text("hi"))
        fake.assert_sent(lambda m: m.subject == "Sent one")
        with pytest.raises(AssertionError):
            fake.assert_nothing_sent()


# --- huddle #1: sync handlers fail fast ---------------------------------------------------------


def test_sync_route_handler_rejected_at_registration() -> None:
    def sync_handler(request: Request) -> Any:
        return json_response({})

    def routes(r: Any) -> None:
        r.get("/x", sync_handler)

    with pytest.raises(Exception, match="async def"):
        App(Options(env=read_testing_env(), routes=Routes(web=routes)))


def test_sync_websocket_handler_rejected() -> None:
    def bad_ws(ws: Any) -> None: ...

    def routes(r: Any) -> None:
        r.websocket("/ws", bad_ws)

    with pytest.raises(Exception, match="async def"):
        App(Options(env=read_testing_env(), routes=Routes(web=routes)))


async def test_sync_middleware_rejected() -> None:
    class SyncMw:
        def handle(self, request: Any, next: Any) -> Any:
            return next(request)

    def routes(r: Any) -> None:
        async def ok(req: Request) -> Any:
            return json_response({})

        r.middleware(SyncMw()).group(lambda g: g.get("/y", ok))

    async with TestClient(Options(env=read_testing_env(), routes=Routes(web=routes))) as c:
        resp = await c.get("/y", headers=JSON)
        assert resp.status_code == 500
        assert "async def" in resp.text


async def test_sync_lambda_handler_gets_actionable_error() -> None:
    def routes(r: Any) -> None:
        r.get("/lam", lambda req: json_response({"ok": 1}))

    async with TestClient(Options(env=read_testing_env(), routes=Routes(web=routes))) as client:
        resp = await client.get("/lam", headers=JSON)
        assert resp.status_code == 500
        assert "async def" in resp.text


# --- huddle #5: default guard from Options.users -------------------------------------------------


@dataclass
class _User:
    id: int

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return "x"

    def remember_token(self) -> str | None:
        return None

    def set_remember_token(self, token: str | None) -> None:
        return None


class _Users:
    async def find_by_id(self, user_id: int | str) -> _User | None:
        return _User(int(user_id))

    async def find_by_email(self, email: str) -> _User | None:
        return None

    async def find_by_remember_token(self, user_id: int | str, raw_token: str) -> _User | None:
        return None

    async def update_remember_token(self, user: _User, raw_token: str | None) -> None:
        return None

    async def update_password(self, user: _User, hashed_password: str) -> None:
        return None


async def test_authenticate_without_guard_uses_options_users() -> None:
    def routes(r: Any) -> None:
        async def me(req: Request) -> Any:
            return json_response({"ok": True})

        r.middleware(Authenticate()).group(lambda g: g.get("/me", me))

    def mw(stacks: Any) -> None:
        stacks.web.append(EncryptCookies())
        stacks.web.append(StartSession())

    opts = Options(
        env=read_testing_env({"SESSION_SECURE_COOKIE": "false"}),
        routes=Routes(web=routes),
        middleware=mw,
        users=_Users(),
    )
    async with TestClient(opts) as client:
        assert client.app.session_guard is client.app.session_guard
        assert (await client.get("/me", headers=JSON)).status_code == 401
        client.acting_as(_User(1))
        assert (await client.get("/me", headers=JSON)).status_code == 200


# --- NEW-12: post_json payload --------------------------------------------------------------------


async def test_http_client_post_json_accepts_payload_and_fake_response_dict() -> None:
    import json as _json

    from karu.httpclient import Client

    seen: dict[str, Any] = {}

    async with TestClient(Options(env=read_testing_env())) as tc:
        with tc.fake_http() as fake:

            def responder(req: Any) -> Any:
                seen["body"] = _json.loads(req.content)
                return fake.response({"ok": True})

            fake.fake({"https://api.test/*": responder})
            async with Client().base_url("https://api.test") as http:
                out = await http.post_json("/charge", {"amount": 5})
            assert out == {"ok": True}
            assert seen["body"] == {"amount": 5}


# --- huddle #4: authorizer raising -> 500 -------------------------------------------------------


async def test_channel_authorizer_exception_is_500() -> None:
    from karu.broadcast import routes as broadcast_routes

    def web(r: Any) -> None:
        broadcast_routes(r)

    opts = Options(env=read_testing_env({"BROADCAST_DRIVER": "local"}), routes=Routes(web=web))
    async with TestClient(opts) as client:

        def boom(_ws: Any, room: str) -> bool:
            raise RuntimeError("authorizer exploded")

        client.app.reverb.authorize("private-room.{room}", boom)
        with client.without_csrf():
            resp = await client.post(
                "/broadcasting/auth",
                json={"socket_id": "1234.5678", "channel_name": "private-room.1"},
                headers=JSON,
            )
        assert resp.status_code == 500
