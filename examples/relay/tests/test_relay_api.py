"""HTTP API tier: token auth, validation, policies, encryption at rest, signed webhooks."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from relay_testkit import make_app

from karu import db, model
from karu._internal.json import encode_json
from karu.testing import TestClient
from relay.jobs import DeliverWebhook, sign_payload
from relay.models import Message, User


@pytest.fixture
async def client() -> AsyncIterator[TestClient]:
    async with TestClient(make_app()) as c, c.refresh_database():
        yield c


async def _register(c: TestClient, name: str) -> dict[str, str]:
    res = await c.post_json("/api/users", {"name": name, "email": f"{name}@example.com"})
    res.assert_created()
    return {"Authorization": f"Bearer {res.json()['token']}"}


async def test_register_validates_and_rejects_duplicates(client: TestClient) -> None:
    await _register(client, "alice")
    dup = await client.post_json("/api/users", {"name": "x", "email": "alice@example.com"})
    dup.assert_status(422)
    assert "email" in dup.json()["errors"]
    bad = await client.post_json("/api/users", {"name": "", "email": "nope"})
    bad.assert_status(422)
    assert set(bad.json()["errors"]) >= {"name", "email"}
    (await client.get("/api/rooms/x/messages")).assert_unauthorized()


async def test_rooms_messages_are_encrypted_at_rest_and_paginated(client: TestClient) -> None:
    alice = await _register(client, "alice")
    bob = await _register(client, "bob")
    (
        await client.post_json("/api/rooms", {"slug": "lobby", "name": "Lobby"}, headers=alice)
    ).assert_created()
    (
        await client.post_json("/api/rooms", {"slug": "lobby", "name": "x"}, headers=alice)
    ).assert_status(422)
    # bob is not a member yet: policy denies posting
    (
        await client.post_json("/api/rooms/lobby/messages", {"body": "hi"}, headers=bob)
    ).assert_forbidden()
    (await client.post("/api/rooms/lobby/join", headers=bob)).assert_ok()
    for i in range(3):
        res = await client.post_json(
            "/api/rooms/lobby/messages", {"body": f"secret {i}"}, headers=bob
        )
        res.assert_created()
    assert res.json()["seq"] == 3

    async with client.scope():
        raw = await db.table("messages").order_by("id").pluck("body")
        msg = await model.query(Message).first()
    assert len(raw) == 3 and all("secret" not in v for v in raw)  # AES-GCM ciphertext

    page = await client.get("/api/rooms/lobby/messages", headers=alice)
    page.assert_ok()
    assert [m["body"] for m in page.json()["data"]] == ["secret 2", "secret 1", "secret 0"]

    assert msg is not None
    with pytest.raises(TypeError, match="Refusing to serialize secret"):
        encode_json(msg)  # Encrypted[T] fails closed - to_public() must opt in


async def test_private_room_is_hidden_from_non_members(client: TestClient) -> None:
    alice = await _register(client, "alice")
    eve = await _register(client, "eve")
    body = {"slug": "secret", "name": "S", "is_private": True}
    (await client.post_json("/api/rooms", body, headers=alice)).assert_created()
    (await client.get("/api/rooms/secret/messages", headers=eve)).assert_not_found()
    (await client.post("/api/rooms/secret/join", headers=eve)).assert_not_found()
    (await client.get("/api/rooms/secret/presence", headers=alice)).assert_ok()


async def test_inbound_webhook_requires_signed_url_and_body_hmac(client: TestClient) -> None:
    alice = await _register(client, "alice")
    await client.post_json("/api/rooms", {"slug": "ci", "name": "CI"}, headers=alice)
    created = await client.post_json(
        "/api/rooms/ci/integrations", {"name": "github"}, headers=alice
    )
    created.assert_created()
    url, secret = created.json()["url"], created.json()["secret"]
    parts = urlsplit(url)
    path = f"{parts.path}?{parts.query}"
    body = json.dumps({"text": "build #42 passed"}).encode()
    ts = str(int(client.app.clock.now().timestamp()))
    good = {"X-Relay-Timestamp": ts, "X-Relay-Signature": sign_payload(secret, ts, body)}

    res = await client.post(path, content=body, headers=good)
    res.assert_ok()
    assert res.json()["seq"] == 1
    # tampered body / wrong secret / missing URL signature / expired URL / replayed timestamp
    (await client.post(path, content=body + b" ", headers=good)).assert_status(401)
    (await client.post(parts.path, content=body, headers=good)).assert_forbidden()
    tampered = path.replace(f"/hooks/{created.json()['id']}", "/hooks/999")
    (await client.post(tampered, content=body, headers=good)).assert_forbidden()
    client.travel(timedelta(minutes=10))
    ts2 = str(int(client.app.clock.now().timestamp()))
    fresh = {"X-Relay-Timestamp": ts2, "X-Relay-Signature": sign_payload(secret, ts2, body)}
    (await client.post(path, content=body, headers=good)).assert_status(401)  # stale ts
    (await client.post(path, content=body, headers=fresh)).assert_ok()
    client.travel(timedelta(days=31))
    (await client.post(path, content=body, headers=fresh)).assert_forbidden()  # URL expired


async def test_finding_after_commit_listener_never_runs_under_refresh_database(
    client: TestClient,
) -> None:
    """FINDINGS #2 repro: with RefreshDatabase, after_commit=True listeners are discarded."""
    alice = await _register(client, "alice")
    await client.post_json("/api/rooms", {"slug": "ops", "name": "Ops"}, headers=alice)
    await client.post_json("/api/rooms/ops/webhooks", {"url": "https://x.test/"}, headers=alice)
    with client.fake_queue() as queue:
        await client.post_json("/api/rooms/ops/messages", {"body": "deploy"}, headers=alice)
        queue.assert_nothing_pushed()  # Laravel would have run the listener (and pushed)


@pytest.fixture
async def committed_client(tmp_path: Path) -> AsyncIterator[TestClient]:
    """Real commits (file SQLite, no RefreshDatabase) so after_commit listeners fire."""
    app = make_app({"DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'c.db'}"})
    async with TestClient(app) as c:
        async with c.scope():
            await app.migrator().run()
        yield c


async def test_outbound_webhooks_are_queued_signed_and_retried(
    committed_client: TestClient,
) -> None:
    client = committed_client
    alice = await _register(client, "alice")
    await client.post_json("/api/rooms", {"slug": "ops", "name": "Ops"}, headers=alice)
    hook = await client.post_json(
        "/api/rooms/ops/webhooks", {"url": "https://hooks.example.test/in"}, headers=alice
    )
    hook.assert_created()
    secret = hook.json()["secret"]
    async with client.scope():
        raw_secret = await db.table("webhooks").value("secret")
    assert secret not in raw_secret  # encrypted at rest

    with client.fake_queue() as queue:
        await client.post_json("/api/rooms/ops/messages", {"body": "deploy"}, headers=alice)
        queue.assert_pushed(DeliverWebhook)
        queue.assert_pushed_on("webhooks", DeliverWebhook)

    with client.fake_http() as http:
        http.prevent_stray_requests()
        http.sequence(
            [http.response(status=500), http.response(json={"ok": True})],
            pattern="https://hooks.example.test/*",
        )
        job = DeliverWebhook(webhook_id=1, event="message.posted", payload={"body": "x"})
        async with client.scope():
            with pytest.raises(RuntimeError, match="HTTP 500"):
                await job.handle()  # worker would retry with backoff
            await job.handle()
        http.assert_sent_count(2)
        req = http._recorded[-1][0]
        ts = req.headers["X-Relay-Timestamp"]
        mac = hmac.new(secret.encode(), ts.encode() + b"." + req.content, hashlib.sha256)
        assert req.headers["X-Relay-Signature"] == "sha256=" + mac.hexdigest()


async def test_users_have_hashed_tokens_only(client: TestClient) -> None:
    headers = await _register(client, "alice")
    token = headers["Authorization"].split()[1]
    async with client.scope():
        user = await model.query(User).first()
    assert user is not None and token not in user.api_token_hash
    assert "api_token_hash" not in json.loads(encode_json(user))  # model.hidden()
