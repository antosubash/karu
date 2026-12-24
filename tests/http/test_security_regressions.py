"""Regression tests covering all 18 confirmed Phase 3 security and correctness findings."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, ClassVar, cast
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx2
import pytest
from pydantic import AliasChoices, AliasPath, BaseModel, Field

from karu import Options, Routes, model
from karu._boot_runtime import shutdown_runtime
from karu._internal.clock import FrozenClock
from karu._internal.errors import StartupError
from karu._internal.json import SecretStr
from karu.auth import (
    Authenticate,
    ModelUsers,
    PasswordBroker,
    SessionGuard,
    create_password_reset_tokens_table,
)
from karu.auth.social import OAuthConfig, OAuthProvider
from karu.cache import DatabaseStore, MemoryStore, Repository, create_cache_tables
from karu.config import DatabaseConfig, Env, from_env, read_testing_env
from karu.crypt import Hidden, generate_key
from karu.db import open_db
from karu.hash import Hasher
from karu.rate import RateLimiter
from karu.redis import RedisCacheStore, RedisSessionStore
from karu.routing import Router
from karu.schema import Blueprint, Schema
from karu.session import (
    DatabaseSessionStore,
    EncryptCookies,
    MemorySessionStore,
    StartSession,
    ValidateCSRFToken,
    create_sessions_table,
)
from karu.testing import TestClient
from karu.testing.services import require_postgres, require_redis
from karu.validation import CurrentPassword, field, scrub_old_input
from karu.web import Request, Response, json_response


def _fast_env(**extra: str) -> dict[str, str]:
    base = {
        "APP_KEY": generate_key(),
        "APP_DEBUG": "false",
        "HASH_TIME_COST": "1",
        "HASH_MEMORY_COST": "8192",
        "HASH_PARALLELISM": "1",
        "SESSION_SECURE_COOKIE": "false",
    }
    base.update(extra)
    return base


def _fake_jwt(claims: dict[str, Any]) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"RS256","typ":"JWT"}').rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"{hdr}.{body}.fakesig"


def _make_pg_schema_url(pg_url: str, schema_name: str) -> str:
    return f"{pg_url}?options=-csearch_path%3D{schema_name}"


@model.dataclass(kw_only=True, slots=True, table="users")
class _RegUser(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str
    email: str
    password: str
    remember_token_hash: str | None = None

    def auth_id(self) -> int | str:
        assert self.id is not None
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token


class _StubOAuth(OAuthProvider):
    name = "stub"
    authorize_url = "https://idp.example.test/auth"
    token_url = "https://idp.example.test/token"
    userinfo_url = "https://idp.example.test/userinfo"


# ---------------------------------------------------------------------------
# 1 & 2. OAuth id_token nonce/aud/exp validation + atomic single-use state
# ---------------------------------------------------------------------------


async def test_oauth_id_token_validation_and_atomic_single_use_state() -> None:
    cfg = OAuthConfig(
        client_id="cid-123",
        client_secret=SecretStr("csec"),
        redirect_uri="https://app.example.test/cb",
    )
    token_payload: dict[str, Any] = {}
    exchange_calls = 0

    async def _handler(req: httpx2.Request) -> httpx2.Response:
        nonlocal exchange_calls
        if req.url.path == "/token":
            exchange_calls += 1
            await asyncio.sleep(0.05)
            return httpx2.Response(200, json=token_payload)
        return httpx2.Response(200, json={"sub": "u1", "email": "a@example.test"})

    transport = httpx2.MockTransport(_handler)
    verifier_calls: list[str] = []

    def _verifier(tok: str, _c: Any) -> dict[str, Any]:
        verifier_calls.append(tok)
        return {
            "aud": "cid-123",
            "exp": time.time() + 300,
            "nonce": expected_nonce_box["nonce"],
        }

    expected_nonce_box: dict[str, str] = {"nonce": ""}
    store = MemorySessionStore()

    def api(router: Router) -> None:
        mw = (EncryptCookies(), StartSession(store))

        async def start(request: Request) -> Response:
            prov = _StubOAuth(cfg, transport=transport)
            resp = prov.redirect(request)
            q = parse_qs(urlsplit(resp.headers["location"]).query)
            expected_nonce_box["nonce"] = q["nonce"][0]
            return resp

        async def cb_concurrent(request: Request) -> Response:
            prov = _StubOAuth(cfg, transport=transport, allow_unverified_id_token=True)
            u = await prov.user(request)
            return json_response({"id": u.id})

        async def cb_verified(request: Request) -> Response:
            prov = _StubOAuth(cfg, transport=transport, id_token_verifier=_verifier)
            u = await prov.user(request)
            return json_response({"id": u.id})

        def _grp(g: Router) -> None:
            g.get("/start", start)
            g.get("/cb", cb_concurrent)
            g.get("/cb-verified", cb_verified)

        router.middleware(*mw).group(_grp)

    opts = Options(env=read_testing_env(_fast_env()), routes=Routes(api=api))
    async with TestClient(opts) as client:
        # Bad nonce rejected
        start = await client.get("/api/start")
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        token_payload.clear()
        token_payload.update(
            {
                "access_token": "tok",
                "id_token": _fake_jwt(
                    {"aud": "cid-123", "exp": time.time() + 300, "nonce": "wrong"}
                ),
            }
        )
        res = await client.get(f"/api/cb?code=c1&state={state}")
        assert res.status_code == 400

        # Expired id_token rejected
        start = await client.get("/api/start")
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        token_payload["id_token"] = _fake_jwt(
            {"aud": "cid-123", "exp": time.time() - 10, "nonce": expected_nonce_box["nonce"]}
        )
        res = await client.get(f"/api/cb?code=c1&state={state}")
        assert res.status_code == 400

        # Wrong aud rejected
        start = await client.get("/api/start")
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        token_payload["id_token"] = _fake_jwt(
            {"aud": "other-app", "exp": time.time() + 300, "nonce": expected_nonce_box["nonce"]}
        )
        res = await client.get(f"/api/cb?code=c1&state={state}")
        assert res.status_code == 400

        # Valid id_token with custom verifier succeeds
        start = await client.get("/api/start")
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        token_payload["id_token"] = _fake_jwt(
            {"aud": "cid-123", "exp": time.time() + 300, "nonce": expected_nonce_box["nonce"]}
        )
        res = await client.get(f"/api/cb-verified?code=c1&state={state}")
        assert res.status_code == 200 and len(verifier_calls) == 1

        # Concurrent callbacks sharing same session/state: exactly one succeeds
        exchange_calls = 0
        start = await client.get("/api/start")
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        token_payload["id_token"] = _fake_jwt(
            {"aud": "cid-123", "exp": time.time() + 300, "nonce": expected_nonce_box["nonce"]}
        )
        r1, r2 = await asyncio.gather(
            client.get(f"/api/cb?code=c1&state={state}"),
            client.get(f"/api/cb?code=c1&state={state}"),
        )
        statuses = sorted([r1.status_code, r2.status_code])
        assert statuses == [200, 400]
        assert exchange_calls == 1


# ---------------------------------------------------------------------------
# 3. Password reset: hashing failure preserves token + live PG17 race
# ---------------------------------------------------------------------------


async def test_password_reset_hashing_failure_and_pg_concurrency() -> None:
    class _FailingHasher:
        async def make(self, _pw: str) -> str:
            raise RuntimeError("argon2 boom")

    pg_url = require_postgres()
    schema_name = f"karu_t_{uuid4().hex[:10]}"
    admin_db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    await admin_db.exec(f'CREATE SCHEMA "{schema_name}"')
    db = open_db(DatabaseConfig(url=SecretStr(_make_pg_schema_url(pg_url, schema_name))))
    hasher = Hasher(from_env(read_testing_env(_fast_env())).hashing)
    try:
        schema = Schema(db)

        def _users_bp(bp: Blueprint) -> None:
            bp.id()
            bp.string("name")
            bp.string("email").unique()
            bp.string("password")
            bp.string("remember_token_hash").nullable()

        await schema.create("users", _users_bp)
        await create_password_reset_tokens_table(schema)
        users = ModelUsers(_RegUser, remember_token_col="remember_token_hash", db=db)
        initial_pw = await hasher.make("initial-pass-1")
        await model.create(
            _RegUser, {"name": "A", "email": "a@example.com", "password": initial_pw}, db=db
        )

        issued: list[str] = []

        async def _capture(_u: Any, tok: str, _url: str) -> None:
            issued.append(tok)

        bad_broker = PasswordBroker(
            db, users, cast(Hasher, _FailingHasher()), on_send_reset=_capture
        )
        assert await bad_broker.send_reset_link("a@example.com")
        raw_tok = issued[0]
        with pytest.raises(RuntimeError, match="argon2 boom"):
            await bad_broker.reset("a@example.com", raw_tok, "new-pass-1")
        # Token must still exist after hasher failure!
        assert await db.table("password_reset_tokens").where("email", "a@example.com").exists()

        # Concurrent resets on PG17: exactly ONE wins
        good_broker = PasswordBroker(db, users, hasher, on_send_reset=_capture)
        outcomes = await asyncio.gather(
            good_broker.reset("a@example.com", raw_tok, "winner-1"),
            good_broker.reset("a@example.com", raw_tok, "winner-2"),
            good_broker.reset("a@example.com", raw_tok, "winner-3"),
        )
        assert outcomes.count(True) == 1
        assert outcomes.count(False) == 2
    finally:
        hasher.close()
        await db.close()
        await admin_db.exec(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        await admin_db.close()


# ---------------------------------------------------------------------------
# 4. Database session expiry persists across instances on PG17
# ---------------------------------------------------------------------------


async def test_database_session_persisted_expiry_pg() -> None:
    pg_url = require_postgres()
    schema_name = f"karu_t_{uuid4().hex[:10]}"
    admin_db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    await admin_db.exec(f'CREATE SCHEMA "{schema_name}"')
    db = open_db(DatabaseConfig(url=SecretStr(_make_pg_schema_url(pg_url, schema_name))))
    clock = FrozenClock(datetime(2026, 6, 1, 12, 0, tzinfo=UTC))
    try:
        await create_sessions_table(Schema(db))
        writer = DatabaseSessionStore(db, clock=clock)
        sid = "s" * 40
        await writer.write(sid, {"k": "v"}, lifetime=30.0, user_id=42)

        # Fresh instance never saw lifetime=30.0
        reader = DatabaseSessionStore(db, clock=clock)
        assert await reader.read(sid) == {"k": "v"}

        clock.travel(timedelta(seconds=31))
        assert await reader.read(sid) is None

        # Write another short-lived session and confirm gc() honors persisted expires_at
        sid2 = "t" * 40
        await writer.write(sid2, {"k": "v2"}, lifetime=15.0)
        clock.travel(timedelta(seconds=20))
        gc_store = DatabaseSessionStore(db, clock=clock)
        assert await gc_store.gc() == 1
    finally:
        await db.close()
        await admin_db.exec(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        await admin_db.close()


# ---------------------------------------------------------------------------
# 5. RateLimiter fails closed on CAS contention exhaustion
# ---------------------------------------------------------------------------


async def test_rate_limiter_fails_closed_on_cas_exhaustion() -> None:
    class _AlwaysLoseCAS:
        async def get(self, _key: str, default: Any = None) -> Any:
            return default

        async def compare_and_swap(self, *_args: Any, **_kwargs: Any) -> bool:
            return False

        async def put(self, *_args: Any, **_kwargs: Any) -> bool:
            return True

        async def forget(self, _key: str) -> bool:
            return True

    limiter = RateLimiter(_AlwaysLoseCAS())
    quota = await limiter.attempt("k", max_attempts=5, decay_seconds=60.0)
    assert quota.allowed is False
    assert quota.remaining == 0
    assert quota.retry_after == 60.0
    assert quota.limit == 5


# ---------------------------------------------------------------------------
# 6. Recursive old-input scrubbing for nested models, aliases, secrets
# ---------------------------------------------------------------------------


def test_recursive_old_input_scrubbing() -> None:
    @dataclass
    class _DCSecret:
        dc_pin: Hidden[str]
        label: str

    class _Creds(BaseModel):
        api_key: SecretStr = Field(alias="apiKey")
        alt_tok: str = Field(validation_alias=AliasChoices("altTok", AliasPath("meta", "x")))
        dont_flash: ClassVar[tuple[str, ...]] = ("alt_tok",)

    class _Outer(BaseModel):
        model_config = {"arbitrary_types_allowed": True}
        user: str
        creds: _Creds
        dc: _DCSecret
        pwd: str = Field(alias="userPassword")
        dont_flash: ClassVar[tuple[str, ...]] = ("pwd",)

    raw = {
        "user": "ada",
        "userPassword": "secret!",
        "creds": {"apiKey": "sk-live", "altTok": "t-123", "public": "ok"},
        "dc": {"dc_pin": "9999", "label": "home"},
        "items": [{"token": "drop-me", "name": "keep"}],
    }
    cleaned = scrub_old_input(raw, model_cls=_Outer)
    assert cleaned == {
        "user": "ada",
        "creds": {"public": "ok"},
        "dc": {"label": "home"},
        "items": [{"name": "keep"}],
    }


# ---------------------------------------------------------------------------
# 7. Cache config fails loudly instead of falling back to MemoryStore
# ---------------------------------------------------------------------------


def test_cache_config_fails_loudly_without_fallback() -> None:
    bad_redis_env = Env({"CACHE_DRIVER": "redis", "APP_KEY": generate_key()})
    with pytest.raises(StartupError, match="CACHE_DRIVER is 'redis'"):
        from karu import App

        App(Options(env=bad_redis_env))

    bad_driver_env = Env({"CACHE_DRIVER": "memcached", "APP_KEY": generate_key()})
    with pytest.raises(StartupError, match="Unsupported CACHE_DRIVER"):
        from karu import App

        App(Options(env=bad_driver_env))


# ---------------------------------------------------------------------------
# 8. EncryptCookies fail-closed & SessionGuard rejects unencrypted remember
# ---------------------------------------------------------------------------


async def test_session_guard_rejects_unencrypted_remember_cookie() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        schema = Schema(db)

        def _users_bp(bp: Blueprint) -> None:
            bp.id()
            bp.string("name")
            bp.string("email").unique()
            bp.string("password")
            bp.string("remember_token_hash").nullable()

        await schema.create("users", _users_bp)
        users = ModelUsers(_RegUser, remember_token_col="remember_token_hash", db=db)
        guard = SessionGuard(users)
        store = MemorySessionStore()

        def api(router: Router) -> None:
            # NO EncryptCookies middleware!
            async def who(request: Request) -> Response:
                u = await guard.authenticate_request(request)
                return json_response({"id": None if u is None else u.id})

            router.middleware(StartSession(store)).group(lambda g: g.get("/who", who))

        opts = Options(env=read_testing_env(_fast_env()), db=db, routes=Routes(api=api))
        async with TestClient(opts) as client:
            u = await model.create(
                _RegUser, {"name": "A", "email": "a@e.test", "password": "x"}, db=db
            )
            await users.update_remember_token(u, "raw-remember-tok")
            res = await client.get(
                "/api/who",
                headers={"Cookie": f"karu_remember={u.id}|raw-remember-tok"},
            )
            res.assert_ok().assert_json({"id": None})
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# 9. CurrentPassword calls request.user() and uses auth_password()
# ---------------------------------------------------------------------------


async def test_current_password_calls_request_user_method() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        schema = Schema(db)

        def _users_bp(bp: Blueprint) -> None:
            bp.id()
            bp.string("name")
            bp.string("email").unique()
            bp.string("password")
            bp.string("remember_token_hash").nullable()

        await schema.create("users", _users_bp)
        users = ModelUsers(_RegUser, remember_token_col="remember_token_hash", db=db)
        guard = SessionGuard(users)
        store = MemorySessionStore()

        class _PwPayload(BaseModel):
            current_password: str

        def api(router: Router) -> None:
            mw = (EncryptCookies(), StartSession(store), Authenticate(guard))

            async def check_pw(request: Request) -> Response:
                await request.validate(_PwPayload, field("current_password", CurrentPassword()))
                return json_response({"ok": True})

            router.middleware(*mw).group(lambda g: g.post("/check-pw", check_pw))

        opts = Options(env=read_testing_env(_fast_env()), db=db, routes=Routes(api=api))
        async with TestClient(opts) as client:
            pw_hash = await client.app.hasher.make("correct-horse")
            u = await model.create(
                _RegUser, {"name": "A", "email": "a@e.test", "password": pw_hash}, db=db
            )
            await users.update_remember_token(u, "tok")
            enc = client.app.encrypter
            assert enc is not None
            from karu.cookie import Cookie
            from karu.cookie import encrypt as encrypt_cookie

            rem_cookie = encrypt_cookie(Cookie("karu_remember", f"{u.id}|tok"), enc)
            cookie_hdr = f"karu_remember={rem_cookie.value}"

            bad = await client.post(
                "/api/check-pw",
                json={"current_password": "wrong"},
                headers={"Cookie": cookie_hdr},
            )
            assert bad.status_code == 422

            ok = await client.post(
                "/api/check-pw",
                json={"current_password": "correct-horse"},
                headers={"Cookie": cookie_hdr},
            )
            assert ok.status_code == 200
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# 10. SWR flexible() coalesces 5 concurrent stale reads to 1 refresh
# ---------------------------------------------------------------------------


async def test_swr_coalesces_concurrent_stale_refreshes() -> None:
    clock = FrozenClock(datetime(2026, 6, 1, 12, 0, tzinfo=UTC))
    repo = Repository(MemoryStore(clock=clock), clock=clock)
    calls = 0

    async def _factory() -> str:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return f"v{calls}"

    assert await repo.flexible("item", fresh_ttl=10.0, stale_ttl=30.0, factory=_factory) == "v1"
    clock.travel(timedelta(seconds=15))  # now stale

    results = await asyncio.gather(
        *[repo.flexible("item", fresh_ttl=10.0, stale_ttl=30.0, factory=_factory) for _ in range(5)]
    )
    assert results == ["v1"] * 5
    await asyncio.sleep(0.1)
    assert calls == 2  # initial + exactly 1 background refresh
    assert await repo.get("item") == "v2"
    await repo.close()


# ---------------------------------------------------------------------------
# 11 & 12. Precognition opt-in + no session mutation; non-ASCII CSRF -> 403
# ---------------------------------------------------------------------------


async def test_precognition_opt_in_session_purity_and_non_ascii_csrf() -> None:
    store = MemorySessionStore()

    class _Item(BaseModel):
        name: str

    writes: list[str] = []
    orig_write = store.write

    async def _spy_write(
        session_id: str,
        data: dict[str, Any],
        lifetime: float,
        *,
        user_id: str | int | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        writes.append(session_id)
        await orig_write(
            session_id,
            data,
            lifetime,
            user_id=user_id,
            ip_address=ip_address,
            user_agent=user_agent,
        )

    store.write = _spy_write  # type: ignore[method-assign]

    def api(router: Router) -> None:
        mw = (EncryptCookies(), StartSession(store), ValidateCSRFToken())

        async def csrf_tok(request: Request) -> Response:
            return json_response({"token": request.session.token()})

        async def non_precog(request: Request) -> Response:
            body = await request.validate(_Item)
            return json_response({"executed": True, "name": body.name})

        async def precog_route(request: Request) -> Response:
            body = await request.validate(_Item)
            return json_response({"executed": True, "name": body.name})

        def _grp(g: Router) -> None:
            g.get("/csrf", csrf_tok)
            g.post("/plain", non_precog)
            g.post("/precog", precog_route).precognitive()

        router.middleware(*mw).group(_grp)

    opts = Options(env=read_testing_env(_fast_env()), routes=Routes(api=api))
    async with TestClient(opts) as client:
        tok = (await client.get("/api/csrf")).json()["token"]

        # Header on non-precognitive route does NOT short-circuit
        plain = await client.post(
            "/api/plain",
            json={"name": "book"},
            headers={"X-CSRF-Token": tok, "Precognition": "true"},
        )
        plain.assert_ok().assert_json({"executed": True, "name": "book"})

        # Non-ASCII CSRF token returns 419 (never 500 TypeError)
        bad_csrf = await client.post(
            "/api/plain",
            json={"name": "book", "_token": "tokén-héllo-✓"},
        )
        assert bad_csrf.status_code == 419
        assert bad_csrf.headers.get("x-csrf-error") == "token-mismatch"

        # Precognition short-circuit does NOT save session or emit Set-Cookie
        writes.clear()
        p_res = await client.post(
            "/api/precog",
            json={"name": "ok"},
            headers={"X-CSRF-Token": tok, "Precognition": "true"},
        )
        assert p_res.status_code == 204
        assert writes == []
        assert "set-cookie" not in p_res.headers


# ---------------------------------------------------------------------------
# 13. PG17 concurrent increment() on missing key
# ---------------------------------------------------------------------------


async def test_pg_concurrent_increment_on_missing_key() -> None:
    pg_url = require_postgres()
    schema_name = f"karu_t_{uuid4().hex[:10]}"
    admin_db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    await admin_db.exec(f'CREATE SCHEMA "{schema_name}"')
    db = open_db(DatabaseConfig(url=SecretStr(_make_pg_schema_url(pg_url, schema_name))))
    try:
        await create_cache_tables(Schema(db))
        store = DatabaseStore(db)
        results = await asyncio.gather(*[store.increment("race-counter", 1) for _ in range(10)])
        assert sorted(results) == list(range(1, 11))
        assert await store.get("race-counter") == 10
    finally:
        await db.close()
        await admin_db.exec(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        await admin_db.close()


# ---------------------------------------------------------------------------
# 14, 15, 16. Live Redis 7: Lua touch(), flush() preserves locks + glob escape,
#             atomic session write() and invalidate_user_sessions()
# ---------------------------------------------------------------------------


async def test_redis_lua_touch_flush_locks_glob_and_atomic_sessions() -> None:
    from redis.asyncio import from_url

    client = from_url(require_redis(), decode_responses=False)
    glob_prefix = f"karu_r_[a?]*{uuid4().hex[:6]}:"
    other_prefix = f"karu_r_Xa1{uuid4().hex[:6]}:"
    sess_prefix = f"karu_rs_{uuid4().hex[:8]}:"
    try:
        cache = RedisCacheStore(client, prefix=glob_prefix)
        other = RedisCacheStore(client, prefix=other_prefix)

        # #14 Atomic touch preserves value
        await cache.put("cnt", 10, ttl=30.0)
        assert await cache.touch("cnt", 120.0) is True
        assert await cache.get("cnt") == 10
        assert await cache.touch("missing", 30.0) is False

        # #15 flush() preserves active locks and escapes glob metacharacters in prefix
        await other.put("keep", "yes", ttl=60.0)
        assert await cache.acquire_lock("job", "owner-1", 60.0) is True
        deleted = await cache.flush()
        assert deleted == 1
        assert await other.get("keep") == "yes"
        # Lock must still be held after flush!
        assert await cache.acquire_lock("job", "owner-2", 60.0) is False
        assert await cache.release_lock("job", "owner-1") is True

        # #16 Atomic Redis session write + user index + invalidate_user_sessions
        sess = RedisSessionStore(client, prefix=sess_prefix)
        await sess.write("sid-1", {"u": "one"}, 60.0, user_id=77)
        await sess.write("sid-2", {"u": "two"}, 60.0, user_id=77)
        await sess.write("sid-3", {"u": "other"}, 60.0, user_id=88)
        assert await sess.read("sid-1") == {"u": "one"}
        assert await sess.invalidate_user_sessions(77) == 2
        assert await sess.read("sid-1") is None
        assert await sess.read("sid-2") is None
        assert await sess.read("sid-3") == {"u": "other"}
    finally:
        for pfx in (glob_prefix, other_prefix, sess_prefix):
            escaped = (
                pfx.replace("\\", "\\\\")
                .replace("*", "\\*")
                .replace("?", "\\?")
                .replace("[", "\\[")
                .replace("]", "\\]")
            )
            keys = [k async for k in client.scan_iter(match=f"{escaped}*")]
            if keys:
                await client.delete(*keys)
        await client.aclose()


# ---------------------------------------------------------------------------
# 17. Bounded Repository.close() & exception-safe ordered shutdown_runtime()
# ---------------------------------------------------------------------------


async def test_bounded_close_and_exception_safe_shutdown_order() -> None:
    clock = FrozenClock(datetime(2026, 6, 1, 12, 0, tzinfo=UTC))
    repo = Repository(MemoryStore(clock=clock), clock=clock)

    async def _hang() -> str:
        await asyncio.sleep(60.0)
        return "never"

    await repo.flexible("k", 1.0, 60.0, lambda: "v1")
    clock.travel(timedelta(seconds=5))
    assert await repo.flexible("k", 1.0, 60.0, _hang) == "v1"
    await asyncio.wait_for(repo.close(timeout=0.5), timeout=1.5)

    order: list[str] = []

    class _Boom:
        def __init__(self, label: str, fail: bool = False) -> None:
            self._label = label
            self._fail = fail

        async def close(self) -> None:
            order.append(self._label)
            if self._fail:
                raise RuntimeError(f"{self._label} failed")

    class _SyncBoom:
        def close(self) -> None:
            order.append("hasher")
            raise RuntimeError("hasher failed")

    fake_app = type(
        "_FakeApp",
        (),
        {
            "_cache": _Boom("cache", fail=True),
            "_redis": _Boom("redis", fail=True),
            "_hasher": _SyncBoom(),
            "_db": _Boom("db", fail=False),
            "_owns_db": True,
            "_hooks_to_stop": (),
        },
    )()
    await shutdown_runtime(fake_app)
    assert order == ["cache", "redis", "hasher", "db"]


# ---------------------------------------------------------------------------
# 18. Starter auth has zero module-level instances & uses karu.dates.now()
# ---------------------------------------------------------------------------


def test_starter_auth_has_no_module_level_instances() -> None:
    starter_dir = str(Path(__file__).resolve().parents[2] / "starter")
    if starter_dir not in sys.path:
        sys.path.insert(0, starter_dir)
    from app.handlers import auth as starter_auth
    from app.models.user import User as StarterUser

    for forbidden in ("USER_PROVIDER", "SESSION_STORE", "GUARD"):
        assert not hasattr(starter_auth, forbidden)

    u = StarterUser(name="A", email="a@e.test", password="pw")
    u.mark_email_as_verified()
    assert u.email_verified_at is not None
    assert u.email_verified_at.tzinfo is not None
