"""Tests for Phase 4 core instrumentation hooks and watchers."""

from __future__ import annotations

from karu import Options, Registrar, Routes, httpclient, require_app
from karu.cache import CacheEvent
from karu.httpclient import HttpRequestFinished
from karu.mail import Email, MailSent
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, Response, text

from karu_monitor import MonitorPackage
from karu_monitor.store import list_entries, tags_for_entries


async def test_phase4_core_hooks_and_watchers() -> None:
    def web_routes(router: Router) -> None:
        async def run_io(_request: Request) -> Response:
            app = require_app()
            # 1. Cache miss -> put -> hit -> forget
            await app.cache.get("greeting")
            await app.cache.put("greeting", "hello", ttl=60)
            await app.cache.get("greeting")
            await app.cache.forget("greeting")
            # 2. Mail delivery (bodies with reset tokens must NEVER be persisted)
            await app.mail.send(
                Email()
                .to("alice@example.com")
                .subject("Reset your password")
                .text("Use token: reset_tok_super_secret")
            )
            # 3. Broadcast publish
            await app.broadcaster.publish("news", "article.published", {"id": 1})
            # 4. Outgoing HTTP request with userinfo & query secret
            await httpclient.get("https://user:s3cr3t@api.example.com/items?api_key=secret123")
            # 5. Outgoing HTTP with public_only(hide_urls=True) strips secret path
            await httpclient.public_only(hide_urls=True).get(
                "https://hooks.example.com/services/T1/B2/SECRET_HOOK_TOKEN"
            )
            return text("done")

        router.get("/io", run_io).name("io")

    async with (
        TestClient(
            Options(
                routes=Routes(web=web_routes),
                packages=(MonitorPackage(),),
            ),
            env={"APP_ENV": "local", "MAIL_MAILER": "log", "BROADCAST_DRIVER": "null"},
        ) as client,
        client.refresh_database(),
    ):
        with client.fake_http() as fake_http:
            fake_http.fake(
                "https://api.example.com/*",
                fake_http.response({"ok": True}, status=200),
            )
            fake_http.fake(
                "https://hooks.example.com/*",
                fake_http.response({"ok": True}, status=200),
            )
            (await client.get("/io")).assert_ok()

        # Console command (non-monitor command recorded; monitor:* ignored)
        assert (await client.command().run("route:list")).exit_code == 0
        assert (await client.command().run("monitor:resume")).exit_code == 0

        async with client.app.scope():
            caches = await list_entries("cache")
            mails = await list_entries("mail")
            broadcasts = await list_entries("broadcast")
            http_calls = await list_entries("http_client")
            http_tags = await tags_for_entries([h.id for h in http_calls])
            commands = await list_entries("command")

        assert len(caches) >= 4
        assert {c.status for c in caches} >= {"miss", "write", "hit", "forget"}
        assert len(mails) == 1
        assert mails[0].summary == "Reset your password"
        assert mails[0].content["has_text"] is True
        assert "reset_tok_super_secret" not in str(mails[0].content)
        assert len(broadcasts) == 1
        assert "article.published" in broadcasts[0].summary
        assert len(http_calls) == 2
        for call in http_calls:
            assert "s3cr3t" not in call.summary
            assert "s3cr3t" not in str(call.content)
            assert "s3cr3t" not in str(http_tags.get(call.id, []))
            assert "secret123" not in call.summary
            assert "secret123" not in str(call.content)
            assert "SECRET_HOOK_TOKEN" not in call.summary
            assert "SECRET_HOOK_TOKEN" not in str(call.content)
        assert [c.summary for c in commands] == ["route:list"]

        # Verify Activity UI filters work for Phase 4 types
        (await client.get("/monitor/activity?type=mail")).assert_ok().assert_see_text(
            "Reset your password"
        )
        (await client.get("/monitor/activity?type=http_client")).assert_ok().assert_see_text(
            "api.example.com"
        )


async def test_core_event_listener_errors_and_cache_reentrancy_are_isolated() -> None:
    def register(r: Registrar) -> None:
        async def bad_http(_e: HttpRequestFinished) -> None:
            raise RuntimeError("http listener boom")

        async def bad_mail(_e: MailSent) -> None:
            raise RuntimeError("mail listener boom")

        async def recursive_cache(_e: CacheEvent) -> None:
            # Nested cache read inside CacheEvent listener must not recurse infinitely
            await require_app().cache.get("nested")
            raise RuntimeError("cache listener boom")

        r.listen(HttpRequestFinished, bad_http)
        r.listen(MailSent, bad_mail)
        r.listen(CacheEvent, recursive_cache)

    def web_routes(router: Router) -> None:
        async def hit(_request: Request) -> Response:
            app = require_app()
            await app.cache.put("k", "v", ttl=10)
            val = await app.cache.get("k")
            await app.mail.send(Email().to("bob@example.com").subject("Hi").text("Body"))
            resp = await httpclient.get("https://api.example.com/ping")
            return text(f"{val}:{resp.status}")

        router.get("/isolated", hit).name("isolated")

    async with (
        TestClient(
            Options(
                routes=Routes(web=web_routes),
                register=register,
                packages=(MonitorPackage(),),
            ),
            env={"APP_ENV": "local", "MAIL_MAILER": "log"},
        ) as client,
        client.refresh_database(),
    ):
        with client.fake_http() as fake_http:
            fake_http.fake(
                "https://api.example.com/*",
                fake_http.response({"ok": True}, status=200),
            )
            res = await client.get("/isolated")
            res.assert_ok().assert_see_text("v:200")


async def test_stream_caller_exception_emits_only_once() -> None:
    def web_routes(router: Router) -> None:
        async def stream_fail(_request: Request) -> Response:
            try:
                async with httpclient.stream("GET", "https://api.example.com/stream") as resp:
                    assert resp.status == 200
                    raise ValueError("caller parse failure")
            except ValueError:
                return text("handled")

        router.get("/stream-fail", stream_fail).name("stream_fail")

    async with (
        TestClient(
            Options(
                routes=Routes(web=web_routes),
                packages=(MonitorPackage(),),
            ),
            env={"APP_ENV": "local"},
        ) as client,
        client.refresh_database(),
    ):
        with client.fake_http() as fake_http:
            fake_http.fake(
                "https://api.example.com/*",
                fake_http.response({"ok": True}, status=200),
            )
            (await client.get("/stream-fail")).assert_ok().assert_see_text("handled")

        async with client.app.scope():
            http_calls = await list_entries("http_client")
        assert len(http_calls) == 1
        assert http_calls[0].status == "200"
