"""Tests for Phase 4 core instrumentation hooks and watchers."""

from __future__ import annotations

from karu import Options, Routes, httpclient, require_app
from karu.mail import Email
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, Response, text

from karu_monitor import MonitorPackage
from karu_monitor.store import list_entries


async def test_phase4_core_hooks_and_watchers() -> None:
    def web_routes(router: Router) -> None:
        async def run_io(_request: Request) -> Response:
            app = require_app()
            # 1. Cache miss -> put -> hit -> forget
            await app.cache.get("greeting")
            await app.cache.put("greeting", "hello", ttl=60)
            await app.cache.get("greeting")
            await app.cache.forget("greeting")
            # 2. Mail delivery (log transport in testing)
            await app.mail.send(
                Email().to("alice@example.com").subject("Welcome").text("Hi Alice!")
            )
            # 3. Broadcast publish
            await app.broadcaster.publish("news", "article.published", {"id": 1})
            # 4. Outgoing HTTP request via HttpFake
            await httpclient.get("https://api.example.com/items?api_key=secret123")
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
            (await client.get("/io")).assert_ok()

        # 5. Console command (non-monitor command recorded; monitor:* ignored)
        assert (await client.command().run("route:list")).exit_code == 0
        assert (await client.command().run("monitor:resume")).exit_code == 0

        async with client.app.scope():
            caches = await list_entries("cache")
            mails = await list_entries("mail")
            broadcasts = await list_entries("broadcast")
            http_calls = await list_entries("http_client")
            commands = await list_entries("command")

        assert len(caches) >= 4
        assert {c.status for c in caches} >= {"miss", "write", "hit", "forget"}
        assert len(mails) == 1
        assert mails[0].summary == "Welcome"
        assert len(broadcasts) == 1
        assert "article.published" in broadcasts[0].summary
        assert len(http_calls) == 1
        assert http_calls[0].status == "200"
        assert "secret123" not in http_calls[0].summary
        assert "secret123" not in str(http_calls[0].content)
        assert [c.summary for c in commands] == ["route:list"]

        # Verify Activity UI filters work for Phase 4 types
        (await client.get("/monitor/activity?type=mail")).assert_ok().assert_see_text("Welcome")
        (await client.get("/monitor/activity?type=http_client")).assert_ok().assert_see_text(
            "api.example.com"
        )
