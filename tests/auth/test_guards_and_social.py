"""Comprehensive Phase 3 Slice 3-3 tests for karu.auth, social OAuth2, App wiring, and CLI."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx2
import pytest
import redis.asyncio as aioredis

from karu import App, Options, Routes, model
from karu._internal.clock import FrozenClock
from karu._internal.errors import (
    ForbiddenError,
    NotFoundError,
    TooManyAttemptsError,
    UnauthorizedError,
)
from karu._internal.json import SecretStr
from karu.auth import (
    Ability,
    Attempting,
    Authenticatable,
    Authenticate,
    GuestAbility,
    LoggedIn,
    LoggedOut,
    LoginFailed,
    LoginThrottled,
    ModelUsers,
    MustVerifyEmail,
    PasswordBroker,
    PasswordReset,
    RedirectIfAuthenticated,
    RequireVerifiedEmail,
    SessionGuard,
    Verified,
    allow,
    allows,
    apply_pending_auth_cookies,
    authorize,
    create_password_reset_tokens_table,
    denies,
    deny_as_not_found,
    hash_email,
    hash_remember_token,
    hash_reset_token,
    hash_throttle_key,
    redirect_intended,
    signed_verification_url,
    verify_email_request,
    via,
    via_remember,
    with_user,
)
from karu.auth import user as auth_user
from karu.auth.social import (
    PENDING_LOGIN_SESSION_KEY,
    GitHubProvider,
    GoogleProvider,
    MicrosoftProvider,
    OAuthConfig,
    OAuthError,
    validate_oauth_url,
)
from karu.cache import MemoryStore
from karu.config import read_testing_env
from karu.config.models import DatabaseConfig, HashingConfig
from karu.console import default_commands
from karu.crypt import generate_key
from karu.db import open_db
from karu.hash import Hasher
from karu.rate import RateLimiter
from karu.redis import RedisSessionStore
from karu.routing import Router
from karu.schema import Schema
from karu.session import (
    DatabaseSessionStore,
    EncryptCookies,
    MemorySessionStore,
    Session,
    StartSession,
    create_sessions_table,
)
from karu.testing import TestClient
from karu.testing.services import require_postgres, require_redis
from karu.web import Request, Response, json_response, no_content


@model.dataclass(kw_only=True, slots=True, table="auth_users")
class AuthUser(model.Model):
    id: Annotated[int | None, model.pk()] = None
    name: str
    email: str
    password: Annotated[str, model.hidden()]
    remember_token_hash: Annotated[str | None, model.hidden()] = None
    email_verified_at: datetime | None = None

    def auth_id(self) -> int | str:
        assert self.id is not None
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token

    def auth_email(self) -> str:
        return self.email

    def has_verified_email(self) -> bool:
        return self.email_verified_at is not None

    def mark_email_as_verified(self) -> None:
        self.email_verified_at = datetime.now(UTC)


async def _create_auth_tables(db: Any) -> None:
    schema = Schema(db)
    await schema.create(
        "auth_users",
        lambda t: (
            t.id(),
            t.string("name", 100),
            t.string("email", 255).unique(),
            t.string("password", 255),
            t.string("remember_token_hash", 64).nullable(),
            t.timestamp_tz("email_verified_at").nullable(),
        ),
    )
    await create_sessions_table(schema)
    await create_password_reset_tokens_table(schema)


def _fast_hash_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    base = {
        "APP_KEY": generate_key(),
        "SESSION_SECURE_COOKIE": "false",
        "HASH_TIME_COST": "1",
        "HASH_MEMORY_COST": "16384",
        "HASH_PARALLELISM": "1",
    }
    if extra:
        base.update(extra)
    return base


async def test_session_rotation_remember_me_and_via_remember() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    await _create_auth_tables(db)
    store = DatabaseSessionStore(db)
    users = ModelUsers(AuthUser, remember_token_col="remember_token_hash", db=db)
    guard = SessionGuard(users, session_store=store)
    events: list[Any] = []

    def api(router: Router) -> None:
        mw = (EncryptCookies(), StartSession(store))

        async def login_handler(request: Request) -> Response:
            old_sid = request.session.id
            payload = await request.json()
            u = await guard.attempt(
                request,
                payload["email"],
                payload["password"],
                remember=bool(payload.get("remember")),
            )
            if u is None:
                raise UnauthorizedError()
            return apply_pending_auth_cookies(
                json_response({"old_sid": old_sid, "new_sid": request.session.id, "id": u.id})
            )

        async def me_handler(request: Request) -> Response:
            current = request.user(AuthUser)
            assert current is not None
            return json_response({"id": current.id, "via_remember": via_remember()})

        async def logout_handler(request: Request) -> Response:
            await guard.logout(request)
            return apply_pending_auth_cookies(no_content())

        def _api_group(g: Router) -> None:
            g.post("/login", login_handler)
            g.middleware(Authenticate(guard)).group(
                lambda pg: (pg.get("/me", me_handler), pg.post("/logout", logout_handler))
            )

        router.middleware(*mw).group(_api_group)

    opts = Options(
        env=read_testing_env(_fast_hash_env()),
        db=db,
        routes=Routes(api=api),
        listeners=[(ev, events.append) for ev in (Attempting, LoggedIn, LoggedOut, LoginFailed)],
    )
    try:
        async with TestClient(opts) as client:
            pw_hash = await client.app.hasher.make("secret-pass-123")
            u = await model.create(
                AuthUser,
                {"name": "Ada", "email": "ada@example.com", "password": pw_hash},
                db=db,
            )
            assert isinstance(u, Authenticatable)
            assert isinstance(u, MustVerifyEmail)

            res = await client.post(
                "/api/login",
                json={"email": "ada@example.com", "password": "secret-pass-123", "remember": True},
            )
            res.assert_ok()
            body = res.json()
            assert body["old_sid"] != body["new_sid"]
            assert body["id"] == u.id
            assert any(isinstance(e, Attempting) for e in events)
            assert any(isinstance(e, LoggedIn) and e.remember for e in events)

            reloaded = await model.find(AuthUser, u.id, db=db)
            assert reloaded is not None and reloaded.remember_token_hash is not None
            assert len(reloaded.remember_token_hash) == 64

            # Session login -> via_remember is False.
            me = await client.get("/api/me")
            me.assert_ok().assert_json({"id": u.id, "via_remember": False})

            # Clear session cookie only, keep encrypted remember cookie -> via_remember is True!
            assert client._http is not None
            client._http.cookies.delete("karu_session")
            rem_me = await client.get("/api/me")
            rem_me.assert_ok().assert_json({"id": u.id, "via_remember": True})

            # Logout clears remember hash in DB.
            out = await client.post("/api/logout")
            out.assert_status(204)
            after = await model.find(AuthUser, u.id, db=db)
            assert after is not None and after.remember_token_hash is None
            assert any(isinstance(e, LoggedOut) for e in events)
    finally:
        await db.close()


async def test_remember_token_uses_sha256_not_raw() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    await _create_auth_tables(db)
    users = ModelUsers(AuthUser, remember_token_col="remember_token_hash", db=db)
    u = await model.create(
        AuthUser, {"name": "Grace", "email": "grace@example.com", "password": "hash"}, db=db
    )
    raw = secrets.token_urlsafe(32)
    await users.update_remember_token(u, raw)
    assert u.remember_token_hash == hash_remember_token(raw)
    assert u.remember_token_hash == hashlib.sha256(raw.encode()).hexdigest()
    assert await users.find_by_remember_token(u.auth_id(), raw) is not None
    assert await users.find_by_remember_token(u.auth_id(), "wrong-token") is None
    await db.close()


async def test_attempt_throttled_ipv6_64_and_dummy_check_order() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    await _create_auth_tables(db)
    users = ModelUsers(AuthUser, remember_token_col="remember_token_hash", db=db)
    clock = FrozenClock(datetime(2026, 6, 1, tzinfo=UTC))
    limiter = RateLimiter(MemoryStore(clock=clock), clock=clock)
    events: list[Any] = []

    class SpyHasher(Hasher):
        def __init__(self) -> None:
            super().__init__(
                HashingConfig(driver="argon2id", time_cost=1, memory_cost=16384, parallelism=1)
            )
            self.dummy_calls = 0

        async def dummy_check(self) -> None:
            self.dummy_calls += 1

    spy = SpyHasher()
    guard = SessionGuard(users, hasher=spy, rate_limiter=limiter)

    # Verify SHA-256 throttle key format.
    k1 = hash_throttle_key("User@Example.COM ", "2001:db8:abcd:1::/64")
    k2 = hash_throttle_key("user@example.com", "2001:db8:abcd:1::/64")
    assert k1 == k2 and k1.startswith("login:") and len(k1) == 6 + 64

    def api(router: Router) -> None:
        async def login_handler(request: Request) -> Response:
            u = await guard.attempt_throttled(
                request, "ghost@example.com", "bad", max_attempts=2, decay_seconds=60.0
            )
            return json_response({"ok": u is not None}, status=401 if u is None else 200)

        router.post("/login", login_handler)

    opts = Options(
        env=read_testing_env({"TRUSTED_PROXIES": "*"}),
        db=db,
        routes=Routes(api=api),
        listeners=[(LoginThrottled, events.append)],
    )
    async with TestClient(opts) as client:
        # Two different hosts in the same IPv6 /64 share the throttle bucket.
        r1 = await client.post("/api/login", headers={"X-Forwarded-For": "2001:db8:abcd:1::1"})
        r1.assert_status(401)
        r2 = await client.post("/api/login", headers={"X-Forwarded-For": "2001:db8:abcd:1::9999"})
        r2.assert_status(401)
        assert spy.dummy_calls == 2

        # Third request from same /64 is throttled BEFORE dummy_check runs!
        r3 = await client.post("/api/login", headers={"X-Forwarded-For": "2001:db8:abcd:1::cafe"})
        r3.assert_status(429)
        assert spy.dummy_calls == 2
        assert len(events) == 1 and isinstance(events[0], LoginThrottled)

        # Confirm direct exception raised too.
        from typing import cast as _cast

        with pytest.raises(TooManyAttemptsError):
            async with client.app.scope():
                fake_req = _cast(
                    Request,
                    type(
                        "_Req",
                        (),
                        {"ip_network": "2001:db8:abcd:1::/64", "app": client.app, "session": None},
                    )(),
                )
                await guard.attempt_throttled(
                    fake_req,
                    "ghost@example.com",
                    "bad",
                    max_attempts=2,
                    decay_seconds=60.0,
                )

    spy.close()
    await db.close()


async def test_logout_other_devices_postgres_and_redis() -> None:
    pg_test_url = require_postgres()
    redis_test_url = require_redis()
    schema_name = f"karu_t_{uuid4().hex[:10]}"
    admin_db = open_db(DatabaseConfig(url=SecretStr(pg_test_url)))
    await admin_db.exec(f'CREATE SCHEMA "{schema_name}"')

    pg_url = f"{pg_test_url}?options=-csearch_path%3D{schema_name}"
    db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    redis_prefix = f"karu_test_auth:{uuid4().hex[:10]}:"
    rclient = aioredis.from_url(redis_test_url)
    try:
        await _create_auth_tables(db)
        hasher = Hasher(HashingConfig(time_cost=1, memory_cost=16384, parallelism=1))
        pw_hash = await hasher.make("correct-horse")
        u = await model.create(
            AuthUser, {"name": "Linus", "email": "linus@example.com", "password": pw_hash}, db=db
        )
        users = ModelUsers(AuthUser, remember_token_col="remember_token_hash", db=db)

        for store in (
            DatabaseSessionStore(db),
            RedisSessionStore(rclient, prefix=redis_prefix),
        ):
            guard = SessionGuard(users, hasher=hasher, session_store=store)
            other_a = Session()
            other_b = Session()
            current = Session()
            await store.write(other_a.id, {"_user_id": u.id}, 3600, user_id=u.id)
            await store.write(other_b.id, {"_user_id": u.id}, 3600, user_id=u.id)
            await store.write(current.id, {"_user_id": u.id}, 3600, user_id=u.id)

            app = App(Options(env=read_testing_env(), db=db))
            async with app.scope():
                with with_user(u):
                    fake_req: Any = type("_Req", (), {"session": current, "app": app})()
                    with pytest.raises(UnauthorizedError):
                        await guard.logout_other_devices(fake_req, "wrong-pw")
                    removed = await guard.logout_other_devices(fake_req, "correct-horse")
                    assert removed == 3
            assert await store.read(other_a.id) is None
            assert await store.read(other_b.id) is None
            assert await store.read(current.id) is not None
            await app.close()
        hasher.close()
    finally:
        await db.close()
        keys = [k async for k in rclient.scan_iter(match=f"{redis_prefix}*")]
        if keys:
            await rclient.delete(*keys)
        await rclient.aclose()
        await admin_db.exec(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        await admin_db.close()


async def test_via_or_session_optional_and_redirect_intended() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    await _create_auth_tables(db)
    store = MemorySessionStore()
    users = ModelUsers(AuthUser, remember_token_col="remember_token_hash", db=db)
    guard = SessionGuard(users, session_store=store)
    token_user = await model.create(
        AuthUser, {"name": "Tok", "email": "tok@example.com", "password": "x"}, db=db
    )

    def api_key(request: Request) -> Any:
        return token_user if request.bearer_token() == "secret-tok" else None

    def web(router: Router) -> None:
        mw = (EncryptCookies(), StartSession(store))

        async def who(request: Request) -> Response:
            u = request.user(AuthUser)
            return json_response({"user": u.email if u else None})

        async def intended(request: Request) -> Response:
            return redirect_intended(request, fallback="/home")

        async def set_intended(request: Request) -> Response:
            request.session.put("url.intended", request.query_params.get("u", ""))
            return json_response({"ok": True})

        async def guest_only(request: Request) -> Response:
            del request
            return json_response({"guest": True})

        def _web_group(g: Router) -> None:
            g.middleware(via(api_key).or_session(guard).optional()).group(
                lambda x: x.get("/opt", who)
            )
            g.middleware(via(api_key).or_session(guard)).group(lambda x: x.get("/req", who))
            g.post("/set-intended", set_intended)
            g.get("/go-intended", intended)
            g.middleware(RedirectIfAuthenticated(guard, redirect_to="/dash")).group(
                lambda x: x.get("/guest", guest_only)
            )

        router.middleware(*mw).group(_web_group)

    try:
        async with TestClient(
            Options(env=read_testing_env(_fast_hash_env()), db=db, routes=Routes(web=web))
        ) as client:
            (await client.get("/opt")).assert_ok().assert_json({"user": None})
            (await client.get("/req")).assert_status(401)
            (
                await client.get("/req", headers={"Authorization": "Bearer secret-tok"})
            ).assert_ok().assert_json({"user": "tok@example.com"})

            # Open redirect targets rejected -> fallback /home.
            for evil in ("https://evil.example/phish", "//evil.example/x", "/\\evil.example"):
                await client.post("/set-intended", params={"u": evil})
                res = await client.get("/go-intended")
                res.assert_status(303)
                assert res.headers["location"] == "/home"

            # Safe relative path allowed.
            await client.post("/set-intended", params={"u": "/settings/profile?tab=1"})
            ok = await client.get("/go-intended")
            ok.assert_status(303)
            assert ok.headers["location"] == "/settings/profile?tab=1"
    finally:
        await db.close()


async def test_password_reset_and_sha256_email_verification() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    await _create_auth_tables(db)
    users = ModelUsers(AuthUser, remember_token_col="remember_token_hash", db=db)
    hasher = Hasher(HashingConfig(time_cost=1, memory_cost=16384, parallelism=1))
    pw_hash = await hasher.make("old-password")
    u = await model.create(
        AuthUser, {"name": "Eve", "email": "eve@example.com", "password": pw_hash}, db=db
    )
    sent: list[tuple[Any, str, str]] = []
    auth_events: list[Any] = []

    def web(router: Router) -> None:
        async def verify_route(request: Request) -> Response:
            changed = await verify_email_request(request, u)
            return json_response({"verified": changed})

        async def verified_only(request: Request) -> Response:
            del request
            return json_response({"ok": True})

        router.get("/verify/{id}/{hash}", verify_route).name("verification.verify")
        router.middleware(RequireVerifiedEmail()).group(
            lambda x: x.get("/verified-only", verified_only)
        )

    opts = Options(
        env=read_testing_env(_fast_hash_env()),
        db=db,
        routes=Routes(web=web),
        listeners=[(PasswordReset, auth_events.append), (Verified, auth_events.append)],
    )
    try:
        async with TestClient(opts) as client:
            broker = PasswordBroker(
                db,
                users,
                hasher,
                expires_seconds=60.0,
                on_send_reset=lambda usr, tok, url: sent.append((usr, tok, url)),
                clock=client._clock,
                events=client.app.events,
            )
            assert await broker.send_reset_link("missing@example.com") is False
            assert await broker.send_reset_link("eve@example.com", lambda t: f"/reset/{t}") is True
            _, raw_tok, _ = sent[0]
            row = await db.table("password_reset_tokens").where("email", "eve@example.com").first()
            assert row is not None and row["token"] == hash_reset_token(raw_tok)
            assert len(row["token"]) == 64

            # Wrong token fails; valid token works once; replay fails.
            assert await broker.reset("eve@example.com", "wrong", "new-pass") is False
            assert await broker.reset("eve@example.com", raw_tok, "new-pass-123") is True
            assert await broker.reset("eve@example.com", raw_tok, "another-pass") is False
            assert any(isinstance(e, PasswordReset) for e in auth_events)
            updated = await users.find_by_email("eve@example.com")
            assert updated is not None and await hasher.check(
                "new-pass-123", updated.auth_password()
            )

            # Expired token rejected.
            assert await broker.send_reset_link("eve@example.com") is True
            _, expired_tok, _ = sent[1]
            client.travel(timedelta(seconds=61))
            assert await broker.reset("eve@example.com", expired_tok, "late-pass") is False

            # SHA-256 email verification URL (zero SHA-1!).
            verify_url = signed_verification_url(client.app, u, "verification.verify", expires=300)
            parsed = urlsplit(verify_url)
            digest = parsed.path.rsplit("/", 1)[-1]
            assert digest == hash_email(u.auth_email()) and len(digest) == 64

            res = await client.get(verify_url)
            res.assert_ok().assert_json({"verified": True})
            assert u.has_verified_email()
            assert any(isinstance(e, Verified) for e in auth_events)

            # Tampered signature fails.
            (await client.get(verify_url + "tamper")).assert_status(403)
            # RequireVerifiedEmail rejects unverified user.
            from typing import cast as _cast

            async def _next_ok(_r: Request) -> Response:
                return json_response({"ok": True})

            unverified = AuthUser(id=99, name="U", email="u@example.com", password="x")
            async with client.app.scope():
                with with_user(unverified), pytest.raises(ForbiddenError):
                    fake_r = _cast(Request, type("_R", (), {"expects_json": lambda self: True})())
                    await RequireVerifiedEmail().handle(fake_r, _next_ok)
    finally:
        hasher.close()
        await db.close()


async def test_fail_closed_policies_and_guest_ability() -> None:
    admin = AuthUser(id=1, name="Admin", email="a@example.com", password="x")
    other = AuthUser(id=2, name="Other", email="o@example.com", password="x")

    returns_none = Ability(lambda u: None, user_type=AuthUser)
    with pytest.raises(TypeError, match="Decision \\| bool"):
        await authorize(returns_none, user=admin)

    returns_str = Ability(lambda u: "yes", user_type=AuthUser)
    with pytest.raises(TypeError, match="Decision \\| bool"):
        await allows(returns_str, user=admin)

    owner_only = Ability(
        lambda u, owner_id: allow() if u.id == owner_id else deny_as_not_found("hidden"),
        user_type=AuthUser,
    )
    await authorize(owner_only, 1, user=admin)
    assert await denies(owner_only, 1, user=other)
    with pytest.raises(NotFoundError, match="hidden"):
        await authorize(owner_only, 1, user=other)
    with pytest.raises(ForbiddenError):
        await authorize(owner_only, 1, user=None)

    public_view = GuestAbility(lambda u: u is None or isinstance(u, AuthUser), user_type=AuthUser)
    assert public_view.allow_guest is True
    assert await allows(public_view, user=None)
    assert await allows(public_view, user=admin)


async def test_oauth2_pending_login_pkce_https_and_providers() -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        validate_oauth_url("http://insecure.example.com/auth")
    assert validate_oauth_url("http://127.0.0.1/auth", allow_http_for_testing=True)

    seen_requests: list[httpx2.Request] = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        seen_requests.append(req)
        url = str(req.url)
        if "oauth2.googleapis.com/token" in url:
            return httpx2.Response(200, json={"access_token": "g-tok", "expires_in": 3600})
        if "openidconnect.googleapis.com/v1/userinfo" in url:
            return httpx2.Response(200, json={"sub": "g-1", "email": "g@example.com", "name": "G"})
        if "github.com/login/oauth/access_token" in url:
            return httpx2.Response(200, json={"access_token": "gh-tok"})
        if "api.github.com/user/emails" in url:
            return httpx2.Response(
                200, json=[{"email": "gh@example.com", "primary": True, "verified": True}]
            )
        if "api.github.com/user" in url:
            return httpx2.Response(200, json={"id": 42, "login": "octo", "avatar_url": "https://a"})
        if "login.microsoftonline.com" in url:
            return httpx2.Response(200, json={"access_token": "ms-tok"})
        if "graph.microsoft.com" in url:
            return httpx2.Response(
                200, json={"id": "ms-1", "mail": "ms@example.com", "displayName": "MS"}
            )
        return httpx2.Response(404)

    transport = httpx2.MockTransport(handler)
    store = MemorySessionStore()
    google = GoogleProvider(transport=transport)
    github = GitHubProvider(transport=transport)
    microsoft = MicrosoftProvider(transport=transport)

    cfg_g = OAuthConfig("cid-g", SecretStr("sec-g"), "https://app.example.com/cb/google")
    cfg_gh = OAuthConfig("cid-gh", SecretStr("sec-gh"), "https://app.example.com/cb/github")
    cfg_ms = OAuthConfig("cid-ms", SecretStr("sec-ms"), "https://app.example.com/cb/microsoft")

    def _wrap_start(provider: Any, cfg: OAuthConfig) -> Any:
        async def _start(request: Request) -> Response:
            return provider.redirect_with(request, cfg)

        return _start

    def _wrap_cb(provider: Any, cfg: OAuthConfig) -> Any:
        async def _cb(request: Request) -> Response:
            u = await provider.user_with(request, cfg)
            return json_response({"id": u.id, "email": u.email, "name": u.name})

        return _cb

    async def _peek(request: Request) -> Response:
        return json_response({"present": request.session.has(PENDING_LOGIN_SESSION_KEY)})

    def web(router: Router) -> None:
        router.middleware(EncryptCookies(), StartSession(store)).group(
            lambda g: (
                g.get("/g/start", _wrap_start(google, cfg_g)),
                g.get("/g/cb", _wrap_cb(google, cfg_g)),
                g.get(
                    "/g/cb-wrong-client",
                    _wrap_cb(
                        google, OAuthConfig("other", SecretStr("s"), "https://app.example.com/cb")
                    ),
                ),
                g.get("/gh/start", _wrap_start(github, cfg_gh)),
                g.get("/gh/cb", _wrap_cb(github, cfg_gh)),
                g.get("/ms/start", _wrap_start(microsoft, cfg_ms)),
                g.get("/ms/cb", _wrap_cb(microsoft, cfg_ms)),
                g.get("/peek-pending", _peek),
            )
        )

    async with TestClient(
        Options(env=read_testing_env(_fast_hash_env()), routes=Routes(web=web))
    ) as client:
        # Google flow with dynamic config + PKCE + single-use state.
        start = await client.get("/g/start")
        start.assert_status(302)
        qs = parse_qs(urlsplit(start.headers["location"]).query)
        state = qs["state"][0]
        assert qs["code_challenge_method"] == ["S256"]

        # Wrong client_id fails and consumes pendingLogin (single-use!).
        bad_client = await client.get("/g/cb-wrong-client", params={"code": "c1", "state": state})
        bad_client.assert_status(400)
        (await client.get("/peek-pending")).assert_json({"present": False})

        # Replay fails.
        replay = await client.get("/g/cb", params={"code": "c1", "state": state})
        replay.assert_status(400)

        # Full Google success.
        start = await client.get("/g/start")
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        ok_g = await client.get("/g/cb", params={"code": "c2", "state": state})
        ok_g.assert_ok().assert_json({"id": "g-1", "email": "g@example.com", "name": "G"})

        # Expired pendingLogin fails.
        start = await client.get("/g/start")
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        with pytest.raises(OAuthError):
            client.travel(timedelta(seconds=601))
            async with client.app.scope():
                sess = Session()
                sess.put(
                    PENDING_LOGIN_SESSION_KEY,
                    {"provider": "google", "client_id": "cid-g", "state": state, "expires_at": 1.0},
                )
                req: Any = type(
                    "_R", (), {"session": sess, "query_params": {"state": state, "code": "c"}}
                )()
                await GoogleProvider(transport=transport, clock=client._clock).user_with(req, cfg_g)

        # GitHub & Microsoft flows.
        start_gh = await client.get("/gh/start")
        st_gh = parse_qs(urlsplit(start_gh.headers["location"]).query)["state"][0]
        (await client.get("/gh/cb", params={"code": "c3", "state": st_gh})).assert_ok().assert_json(
            {"id": "42", "email": "gh@example.com", "name": "octo"}
        )

        start_ms = await client.get("/ms/start")
        st_ms = parse_qs(urlsplit(start_ms.headers["location"]).query)["state"][0]
        (await client.get("/ms/cb", params={"code": "c4", "state": st_ms})).assert_ok().assert_json(
            {"id": "ms-1", "email": "ms@example.com", "name": "MS"}
        )
        assert any(
            "code_verifier=" in req.content.decode()
            for req in seen_requests
            if req.method == "POST"
        )


async def test_app_shutdown_and_cache_cli_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[str] = []

    app = App(Options(env=read_testing_env({"REDIS_URL": "redis://127.0.0.1:6379/0"})))
    await app.cache.put("greeting", "hello", ttl=60)
    cmd_names = {c.name for c in default_commands()}
    assert {"cache:clear", "cache:prune"}.issubset(cmd_names)

    async with TestClient(app) as client:
        res_prune = await client.command().run("cache:prune")
        assert res_prune.exit_code == 0
        res_clear = await client.command().run("cache:clear")
        assert res_clear.exit_code == 0
        assert await app.cache.get("greeting") is None

    async def _close_cache(*_: Any, **__: Any) -> None:
        closed.append("cache")

    async def _close_redis() -> None:
        closed.append("redis")

    monkeypatch.setattr(app.cache, "close", _close_cache)
    monkeypatch.setattr(app.redis, "close", _close_redis)
    monkeypatch.setattr(app.hasher, "close", lambda: closed.append("hasher"))
    await app.close()
    assert closed == ["cache", "redis", "hasher"]
    assert auth_user() is None
