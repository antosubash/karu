"""Register / login / token auth, hashing, throttling and Precognition."""

from __future__ import annotations

from datetime import timedelta

from auction_testkit import signup
from karu.testing import TestClient


async def test_register_hashes_password_and_returns_token(client: TestClient) -> None:
    acct = await signup(client, "Ada Lovelace")
    me = await client.get("/api/auth/me", headers=acct.headers)
    me.assert_ok()
    assert me.json()["user"]["email"] == "ada.lovelace@example.com"
    assert "password" not in me.json()["user"]  # model.hidden()
    row = await client.app.db.table("users").where("id", acct.id).first()
    assert row is not None
    assert row["password"].startswith("$argon2id$")


async def test_duplicate_email_and_weak_password_rejected(client: TestClient) -> None:
    await signup(client, "Ada Lovelace")
    dup = await client.post_json(
        "/api/auth/register",
        {"name": "Ada 2", "email": "ada.lovelace@example.com", "password": "long-enough-1"},
    )
    dup.assert_validation_errors(["email"])  # Unique(User, "email")
    short = await client.post_json(
        "/api/auth/register", {"name": "Bo", "email": "bo@example.com", "password": "short"}
    )
    short.assert_validation_errors(["password"])
    bad_email = await client.post_json(
        "/api/auth/register", {"name": "Bo", "email": "nope", "password": "long-enough-1"}
    )
    bad_email.assert_validation_errors(["email"])


async def test_precognition_validates_without_side_effects(client: TestClient) -> None:
    await signup(client, "Ada Lovelace")
    ok = await client.with_precognition().post(
        "/api/auth/register",
        json={"name": "New Person", "email": "new@example.com", "password": "long-enough-1"},
    )
    ok.assert_successful_precognition()
    assert await client.app.db.table("users").where("email", "new@example.com").count() == 0
    only_email = await client.with_precognition("email").post(
        "/api/auth/register",
        json={"name": "x", "email": "ada.lovelace@example.com", "password": "1"},
    )
    only_email.assert_validation_errors(["email"])
    assert "password" not in only_email.json()["errors"]


async def test_login_success_failure_and_throttle(client: TestClient) -> None:
    acct = await signup(client, "Ada Lovelace")
    good = await client.post_json(
        "/api/auth/login", {"email": acct.email, "password": acct.password}
    )
    good.assert_ok()
    assert good.json()["token"]
    for _ in range(4):
        bad = await client.post_json("/api/auth/login", {"email": acct.email, "password": "wrong"})
        bad.assert_unauthorized()
    # the throttle key is (email, ip network); a success cleared the counter, so 5 failures fit
    throttled = await client.post_json(
        "/api/auth/login", {"email": acct.email, "password": "wrong"}
    )
    throttled.assert_unauthorized()
    blocked = await client.post_json(
        "/api/auth/login", {"email": acct.email, "password": acct.password}
    )
    blocked.assert_status(429)
    assert int(blocked.headers["retry-after"]) >= 1
    # another account is unaffected
    other = await signup(client, "Grace Hopper")
    (
        await client.post_json(
            "/api/auth/login", {"email": other.email, "password": other.password}
        )
    ).assert_ok()
    # after the window the account can log in again (controllable clock)
    client.travel(timedelta(seconds=61))
    (
        await client.post_json("/api/auth/login", {"email": acct.email, "password": acct.password})
    ).assert_ok()


async def test_unknown_user_login_is_indistinguishable(client: TestClient) -> None:
    res = await client.post_json(
        "/api/auth/login", {"email": "ghost@example.com", "password": "whatever-1"}
    )
    res.assert_unauthorized()


async def test_token_auth_rejects_missing_tampered_and_expired(client: TestClient) -> None:
    acct = await signup(client, "Ada Lovelace")
    (await client.get("/api/auth/me")).assert_unauthorized()
    bad = {"Authorization": f"Bearer {acct.token[:-3]}abc"}
    (await client.get("/api/auth/me", headers=bad)).assert_unauthorized()
    (await client.get("/api/auth/me", headers=acct.headers)).assert_ok()
    client.travel(timedelta(hours=2))  # token_ttl is one hour
    (await client.get("/api/auth/me", headers=acct.headers)).assert_unauthorized()
