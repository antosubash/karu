"""Integration and contract tests for karu.slack drivers, middleware, and SlackFake."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from karu import App, Options, Routes, slack
from karu.slack import (
    ApiSlackDriver,
    LogSlackDriver,
    MemorySlackDriver,
    SlackError,
    SlackInteraction,
    SlackInteractionRouter,
    SlackMessage,
    SlackOAuthInstall,
    VerifySlackSignature,
    WebhookSlackDriver,
    authorize_url,
    context_block,
    divider_block,
    header_block,
    install,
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


async def test_slack_oauth_authorize_url_and_install() -> None:
    url = authorize_url(
        "12345.67890",
        scopes=("chat:write", "commands"),
        redirect_uri="https://app.example.test/slack/callback",
        state="csrf-state-123",
        user_scopes=("users:read",),
    )
    parsed = urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "slack.com"
    assert parsed.path == "/oauth/v2/authorize"
    qs = parse_qs(parsed.query)
    assert qs["client_id"] == ["12345.67890"]
    assert qs["scope"] == ["chat:write,commands"]
    assert qs["user_scope"] == ["users:read"]
    assert qs["redirect_uri"] == ["https://app.example.test/slack/callback"]
    assert qs["state"] == ["csrf-state-123"]

    with pytest.raises(TypeError, match="sequence of scope strings"):
        authorize_url(
            "12345.67890",
            scopes="chat:write",  # type: ignore[arg-type]
            redirect_uri="https://app.example.test/slack/callback",
            state="csrf-state-123",
        )
    for bad_user_scopes in ("users:read", ""):
        with pytest.raises(TypeError, match="sequence of scope strings"):
            authorize_url(
                "12345.67890",
                scopes=("chat:write",),
                user_scopes=bad_user_scopes,  # type: ignore[arg-type]
                redirect_uri="https://app.example.test/slack/callback",
                state="csrf-state-123",
            )

    with HttpFake() as http:
        http.fake(
            "https://slack.com/api/oauth.v2.access",
            HttpFake.response(
                {
                    "ok": True,
                    "access_token": "xoxb-oauth-secret-token",
                    "scope": "chat:write,commands",
                    "bot_user_id": "U_BOT_1",
                    "team": {"id": "T123", "name": "Karu HQ"},
                },
                status=200,
            ),
        )
        res = await install(
            "12345.67890",
            "client-secret-xyz",
            "auth-code-999",
            redirect_uri="https://app.example.test/slack/callback",
        )
        assert isinstance(res, SlackOAuthInstall)
        assert res.access_token.get_secret_value() == "xoxb-oauth-secret-token"
        assert "xoxb-oauth-secret-token" not in repr(res)
        assert res.team_id == "T123"
        assert res.team_name == "Karu HQ"
        assert res.bot_user_id == "U_BOT_1"
        assert res.scope == "chat:write,commands"

    with HttpFake() as http:
        http.fake(
            "https://slack.com/api/oauth.v2.access",
            HttpFake.response({"ok": False, "error": "invalid_code"}, status=200),
        )
        with pytest.raises(SlackError, match="invalid_code"):
            await install("12345.67890", "client-secret-xyz", "bad-code")


async def test_slack_interaction_parsing_ssrf_guard_and_router() -> None:
    raw = json.dumps(
        {
            "type": "block_actions",
            "trigger_id": "trig-1",
            "user": {"id": "U42"},
            "channel": {"id": "C99"},
            "team": {"id": "T77"},
            "response_url": "https://hooks.slack.com/actions/T77/123/abc",
            "actions": [{"action_id": "approve_deploy", "value": "release-42"}],
        }
    )
    interaction = SlackInteraction.from_form_payload(raw)
    assert interaction.type == "block_actions"
    assert interaction.action_id == "approve_deploy"
    assert interaction.trigger_id == "trig-1"
    assert interaction.user_id == "U42"
    assert interaction.channel_id == "C99"
    assert interaction.team_id == "T77"
    assert interaction.response_url == "https://hooks.slack.com/actions/T77/123/abc"
    assert interaction.value == "release-42"

    # SSRF guard rejects non-HTTPS response_url
    bad_raw = json.dumps(
        {
            "type": "block_actions",
            "response_url": "http://169.254.169.254/latest/meta-data",
            "actions": [{"action_id": "approve_deploy"}],
        }
    )
    with pytest.raises(ValueError, match="https://"):
        SlackInteraction.from_form_payload(bad_raw)

    # Inline and SlackAction protocol dispatch
    seen: list[str] = []

    class ApproveAction:
        action_id = "approve_deploy"

        async def handle(self, item: SlackInteraction) -> dict[str, Any]:
            seen.append(f"{item.user_id}:{item.value}")
            return {"approved": item.value}

    router = SlackInteractionRouter()
    router.register(ApproveAction())
    out = await router.dispatch(interaction)
    assert out == {"approved": "release-42"}
    assert seen == ["U42:release-42"]

    # Queued dispatch via app.queue (sync driver executes job immediately)
    app = App(Options())
    try:
        queued_router = SlackInteractionRouter(app)
        queued_router.register(ApproveAction())
        async with app.scope():
            await queued_router.dispatch(interaction, queued=True)
        assert seen == ["U42:release-42", "U42:release-42"]
    finally:
        await app.close()

    with pytest.raises(SlackError, match="No Slack interaction handler"):
        await router.dispatch(
            SlackInteraction.from_form_payload(
                {"type": "block_actions", "actions": [{"action_id": "unknown_btn"}]}
            )
        )

    # view_submission extracts action_id from view.callback_id
    view_seen: list[str] = []
    view_interaction = SlackInteraction.from_form_payload(
        {
            "type": "view_submission",
            "trigger_id": "trig-view",
            "user": {"id": "U77"},
            "team": {"id": "T77"},
            "view": {"callback_id": "deploy_modal"},
        }
    )
    assert view_interaction.action_id == "deploy_modal"
    router.register("deploy_modal", lambda item: view_seen.append(item.user_id))
    await router.dispatch(view_interaction)
    assert view_seen == ["U77"]

    # Non-sync worker app deserializes SlackInteractionJob via boot-time registry
    from karu.config.env import read_testing_env
    from karu.queue import MemoryDriver, Worker

    shared_driver = MemoryDriver()
    env = read_testing_env({"QUEUE_DRIVER": "memory"})
    producer_app = App(Options(env=env, queue_connections={"memory": shared_driver}))
    worker_app = App(Options(env=env, queue_connections={"memory": shared_driver}))
    worker_seen: list[str] = []
    try:
        producer_router = SlackInteractionRouter(producer_app)
        producer_router.register("approve_deploy", lambda _item: None)

        worker_router = SlackInteractionRouter(worker_app)
        worker_router.register("approve_deploy", lambda item: worker_seen.append(item.user_id))

        async with producer_app.scope():
            await producer_router.dispatch(interaction, queued=True)

        assert worker_seen == []
        processed = await Worker(
            worker_app.queue, connection="memory", once=True, log_jobs=False
        ).run()
        assert processed == 1
        assert worker_seen == ["U42"]
    finally:
        await producer_app.close()
        await worker_app.close()
