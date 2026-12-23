"""Integration and contract tests for karu.slack drivers, middleware, and SlackFake."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from karu import App, Options, Routes, slack
from karu.slack import (
    ApiSlackDriver,
    LogSlackDriver,
    MemorySlackDriver,
    SlackError,
    SlackMessage,
    VerifySlackSignature,
    WebhookSlackDriver,
    context_block,
    divider_block,
    header_block,
    section_block,
    sign_slack_request,
)
from karu.testing import HttpFake, TestClient
from karu.testing.contracts import contract_slack_driver
from karu.web import Request, Response
from karu.web import json as json_response


async def test_slack_memory_and_log_drivers_and_blocks() -> None:
    mem = MemorySlackDriver()
    await contract_slack_driver(mem, inspect_sent=lambda: mem.messages)

    log_drv = LogSlackDriver()
    await contract_slack_driver(log_drv)

    blk_h = header_block("Deploy")
    blk_s = section_block("*Ready*")
    blk_d = divider_block()
    blk_c = context_block("env: prod", markdown=False)
    assert blk_h["type"] == "header"
    assert blk_s["text"]["type"] == "mrkdwn"
    assert blk_d == {"type": "divider"}
    assert blk_c["elements"][0] == {"type": "plain_text", "text": "env: prod"}


def test_slack_message_and_driver_validation() -> None:
    with pytest.raises(ValueError, match="at least one block"):
        SlackMessage(text="   ")

    with pytest.raises(ValueError, match="https://"):
        WebhookSlackDriver("http://hooks.slack.local/services/T/B/X")
    with pytest.raises(ValueError, match="https://"):
        WebhookSlackDriver("https://")
    WebhookSlackDriver("http://localhost:8080/hook", allow_http_for_testing=True)

    with pytest.raises(ValueError, match="https://"):
        ApiSlackDriver("xoxb-tok", endpoint_url="http://slack.local/api/chat.postMessage")
    with pytest.raises(ValueError, match="https://"):
        ApiSlackDriver("xoxb-tok", endpoint_url="https://")
    local_api = ApiSlackDriver(
        "xoxb-tok",
        endpoint_url="http://localhost:8081/chat.postMessage",
        allow_http_for_testing=True,
    )
    assert local_api.endpoint == "http://localhost:8081/chat.postMessage"

    for bad_tolerance in (-1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="tolerance"):
            VerifySlackSignature("secret", tolerance=bad_tolerance)


async def test_slack_webhook_and_api_drivers_over_http_fake() -> None:
    webhook = WebhookSlackDriver("https://hooks.slack.com/services/T00/B00/SECRETTOKEN")
    assert "SECRETTOKEN" not in repr(webhook)

    with HttpFake() as http:
        http.fake("https://hooks.slack.com/*", HttpFake.response("ok", status=200))
        await contract_slack_driver(webhook)
        http.assert_sent_count(2)

    with HttpFake() as http:
        http.fake("https://hooks.slack.com/*", HttpFake.response("invalid_payload", status=400))
        with pytest.raises(SlackError, match="HTTP 400"):
            await webhook.send(SlackMessage(text="boom"))

    api = ApiSlackDriver("xoxb-super-secret-bot-token", default_channel="#general")
    assert "xoxb-super-secret-bot-token" not in repr(api)

    captured: list[Any] = []

    def api_handler(req: Any) -> Any:
        captured.append(req)
        return HttpFake.response({"ok": True, "channel": "C123", "ts": "1700.1"}, status=200)

    with HttpFake() as http:
        http.fake("https://slack.com/api/chat.postMessage", api_handler)
        await contract_slack_driver(api)
        http.assert_sent_count(2)

    assert captured[0].headers["authorization"] == "Bearer xoxb-super-secret-bot-token"

    with HttpFake() as http:
        http.fake(
            "https://slack.com/api/chat.postMessage",
            HttpFake.response({"ok": False, "error": "channel_not_found"}, status=200),
        )
        with pytest.raises(SlackError, match="channel_not_found"):
            await api.send(SlackMessage(text="hello"))

    with HttpFake() as http:
        http.fake(
            "https://slack.com/api/chat.postMessage",
            HttpFake.response("<html>proxy error</html>", status=200),
        )
        with pytest.raises(SlackError, match="invalid JSON"):
            await api.send(SlackMessage(text="bad json"))


async def test_verify_slack_signature_middleware_and_boundaries() -> None:
    secret = "slack-signing-secret-123"
    dynamic_secret = "dynamic-tenant-secret"

    def api_routes(router: Any) -> None:
        async def webhook(r: Request) -> Response:
            body = await r.body()
            return json_response({"received": body.decode("utf-8")})

        router.middleware(VerifySlackSignature(secret, tolerance=300.0)).group(
            lambda rt: rt.post("/slack/events", webhook)
        )
        router.middleware(VerifySlackSignature(secret, tolerance=0.0)).group(
            lambda rt: rt.post("/slack/strict", webhook)
        )
        router.middleware(VerifySlackSignature(lambda _r: dynamic_secret)).group(
            lambda rt: rt.post("/slack/dynamic", webhook)
        )
        router.middleware(VerifySlackSignature(None)).group(
            lambda rt: rt.post("/slack/no-secret", webhook)
        )

    app = App(Options(routes=Routes(api=api_routes, api_prefix="/api")))
    try:
        async with TestClient(app) as client:
            now_dt = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
            client.freeze_time(now_dt)
            ts = str(int(now_dt.timestamp()))
            payload = b'{"type":"url_verification","challenge":"abc"}'
            valid_sig = sign_slack_request(secret, ts, payload)

            # 1. Valid request succeeds
            res = await client.post(
                "/api/slack/events",
                content=payload,
                headers={
                    "Content-Type": "application/json",
                    "X-Slack-Request-Timestamp": ts,
                    "X-Slack-Signature": valid_sig,
                },
            )
            res.assert_ok()
            assert res.json()["received"] == payload.decode("utf-8")

            # 2. Exact ±300s boundary succeeds
            for delta in (-300, 300):
                edge_ts = str(int((now_dt + timedelta(seconds=delta)).timestamp()))
                edge_sig = sign_slack_request(secret, edge_ts, payload)
                edge_res = await client.post(
                    "/api/slack/events",
                    content=payload,
                    headers={
                        "X-Slack-Request-Timestamp": edge_ts,
                        "X-Slack-Signature": edge_sig,
                    },
                )
                edge_res.assert_ok()

            # 3. tolerance=0 accepts exact timestamp and rejects ±1s
            strict_ok = await client.post(
                "/api/slack/strict",
                content=payload,
                headers={"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": valid_sig},
            )
            strict_ok.assert_ok()
            off_ts = str(int((now_dt + timedelta(seconds=1)).timestamp()))
            strict_bad = await client.post(
                "/api/slack/strict",
                content=payload,
                headers={
                    "X-Slack-Request-Timestamp": off_ts,
                    "X-Slack-Signature": sign_slack_request(secret, off_ts, payload),
                },
            )
            strict_bad.assert_unauthorized()

            # 4. Callable signing_secret(request) resolves secret dynamically
            dyn_res = await client.post(
                "/api/slack/dynamic",
                content=payload,
                headers={
                    "X-Slack-Request-Timestamp": ts,
                    "X-Slack-Signature": sign_slack_request(dynamic_secret, ts, payload),
                },
            )
            dyn_res.assert_ok()

            # 5. Tampered body, ±301s skew, non-integer timestamp, missing headers, no secret -> 401
            bad_cases = [
                ("/api/slack/events", b'{"type":"tampered"}', ts, valid_sig),
                (
                    "/api/slack/events",
                    payload,
                    str(int((now_dt - timedelta(seconds=301)).timestamp())),
                    sign_slack_request(
                        secret, str(int((now_dt - timedelta(seconds=301)).timestamp())), payload
                    ),
                ),
                (
                    "/api/slack/events",
                    payload,
                    str(int((now_dt + timedelta(seconds=301)).timestamp())),
                    sign_slack_request(
                        secret, str(int((now_dt + timedelta(seconds=301)).timestamp())), payload
                    ),
                ),
                ("/api/slack/events", payload, "not-an-int", valid_sig),
                ("/api/slack/no-secret", payload, ts, valid_sig),
            ]
            for path, body, req_ts, sig in bad_cases:
                r = await client.post(
                    path,
                    content=body,
                    headers={"X-Slack-Request-Timestamp": req_ts, "X-Slack-Signature": sig},
                )
                r.assert_unauthorized()

            missing = await client.post("/api/slack/events", content=payload)
            missing.assert_unauthorized()
    finally:
        await app.close()


async def test_slack_fake_and_module_helper() -> None:
    app = App(Options())
    try:
        async with TestClient(app) as client:
            with client.fake_slack() as fake:
                fake.assert_nothing_sent()
                async with app.scope():
                    await slack.send("Deployment succeeded", channel="#deploys")
                fake.assert_count(1)
                fake.assert_sent(lambda m: "Deployment" in m.text)
                fake.assert_sent_to("#deploys")
                with pytest.raises(AssertionError):
                    fake.assert_sent_to("#random")
    finally:
        await app.close()
