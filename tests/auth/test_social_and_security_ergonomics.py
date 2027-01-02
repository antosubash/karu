"""Regression tests for karu-collab-board DX & security fixes (BOARD-002..011)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import karu
from karu import Options, Routes, config, crypt, orm, web
from karu._internal import errors as internal_errors
from karu._internal.json import SecretStr as InternalSecretStr
from karu._internal.scope import current_unit as internal_current_unit
from karu.auth import ModelUsers, SessionGuard, ViaGuard, via
from karu.auth.social import (
    GoogleProvider,
    OAuthConfig,
    OAuthError,
    OAuthProvider,
    SecretStr,
)
from karu.config import DatabaseConfig, HashingConfig, read_testing_env
from karu.cookie import Cookie
from karu.crypt import generate_key
from karu.db import open_db
from karu.hash import Hasher
from karu.middleware import SecurityHeaders
from karu.routing import Router
from karu.session import EncryptCookies, MemorySessionStore, StartSession
from karu.testing import HttpFake, TestClient
from karu.web import Request, Response, file, html, json_response
from karu.web import text as text_response


class _FakeOAuth(OAuthProvider):
    name = "fake"
    authorize_url = "https://idp.example.test/auth"
    token_url = "https://idp.example.test/token"
    userinfo_url = "https://idp.example.test/userinfo"


# ---------------------------------------------------------------------------
# BOARD-002: OAuthProvider._client() honors active HttpFake
# ---------------------------------------------------------------------------


async def test_oauth_uses_active_http_fake_and_explicit_transport_wins() -> None:
    cfg = OAuthConfig("cid", SecretStr("sec"), "https://app.example.test/cb")
    provider = _FakeOAuth(cfg)
    store = MemorySessionStore()

    def web_routes(router: Router) -> None:
        async def start(request: Request) -> Response:
            return provider.redirect(request)

        async def cb(request: Request) -> Response:
            user = await provider.user(request)
            return json_response({"id": user.id, "email": user.email})

        router.middleware(EncryptCookies(), StartSession(store)).group(
            lambda g: (g.get("/start", start), g.get("/cb", cb))
        )

    async with TestClient(
        Options(env=read_testing_env({"APP_KEY": generate_key()}), routes=Routes(web=web_routes)),
        base_url="https://localhost",
    ) as c:
        with c.fake_http() as fake:
            fake.prevent_stray_requests()
            fake.fake(
                "https://idp.example.test/token",
                HttpFake.response(json={"access_token": "tok-1"}),
            )
            fake.fake(
                "https://idp.example.test/userinfo",
                HttpFake.response(json={"sub": "u-42", "email": "ada@example.test"}),
            )
            start = await c.get("/start")
            start.assert_status(302)
            state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
            cb = await c.get("/cb", params={"code": "c1", "state": state})
            cb.assert_ok().assert_json({"id": "u-42", "email": "ada@example.test"})
            fake.assert_sent_count(2)

    # Explicit transport takes precedence over active HttpFake.
    explicit_hits: list[str] = []

    def explicit_handler(req: httpx2.Request) -> httpx2.Response:
        explicit_hits.append(str(req.url))
        if req.url.path == "/token":
            return httpx2.Response(200, json={"access_token": "tok-explicit"})
        return httpx2.Response(200, json={"sub": "u-explicit"})

    explicit_provider = GoogleProvider(cfg, transport=httpx2.MockTransport(explicit_handler))
    with HttpFake() as fake:
        fake.prevent_stray_requests()
        async with explicit_provider._client(cfg) as client:
            resp = await client.get("https://idp.example.test/token", auth=None)
            assert resp.status_code == 200
        fake.assert_nothing_sent()
    assert explicit_hits == ["https://idp.example.test/token"]


# ---------------------------------------------------------------------------
# BOARD-003 & BOARD-004: OAuthError 400 contract
# ---------------------------------------------------------------------------


async def test_oauth_error_keeps_400_contract_and_documents_it() -> None:
    assert OAuthError.status_code == 400
    assert OAuthError.__doc__ is not None
    assert "400" in OAuthError.__doc__
    assert "403" in OAuthError.__doc__


# ---------------------------------------------------------------------------
# BOARD-005: SecurityHeaders optional CSP, Referrer-Policy, Permissions-Policy
# ---------------------------------------------------------------------------


async def test_security_headers_defaults_and_optional_policies() -> None:
    def routes_default(router: Router) -> None:
        async def page(_r: Request) -> Response:
            return text_response("ok")

        router.middleware(SecurityHeaders()).get("/default", page)
        router.middleware(
            SecurityHeaders(
                content_security_policy="default-src 'self'",
                referrer_policy="strict-origin-when-cross-origin",
                permissions_policy="camera=()",
            )
        ).get("/hardened", page)

        async def custom(_r: Request) -> Response:
            return text_response("custom", headers={"Referrer-Policy": "no-referrer"})

        router.middleware(
            SecurityHeaders(
                content_security_policy="default-src 'self'",
                referrer_policy="strict-origin-when-cross-origin",
                permissions_policy="camera=()",
            )
        ).get("/custom", custom)

    async with TestClient(
        Options(env=read_testing_env({}), routes=Routes(web=routes_default))
    ) as c:
        r_def = await c.get("/default")
        assert r_def.headers["x-frame-options"] == "SAMEORIGIN"
        assert r_def.headers["x-content-type-options"] == "nosniff"
        assert "content-security-policy" not in r_def.headers
        assert r_def.headers["referrer-policy"] == "strict-origin-when-cross-origin"
        assert "permissions-policy" not in r_def.headers

        r_hard = await c.get("/hardened")
        assert r_hard.headers["content-security-policy"] == "default-src 'self'"
        assert r_hard.headers["referrer-policy"] == "strict-origin-when-cross-origin"
        assert r_hard.headers["permissions-policy"] == "camera=()"

        r_custom = await c.get("/custom")
        assert r_custom.headers["referrer-policy"] == "no-referrer"
        assert r_custom.headers["content-security-policy"] == "default-src 'self'"


async def test_default_policies_are_for_html_pages(tmp_path: Path) -> None:
    (tmp_path / "page.html").write_text("<p>ok</p>")
    answers = {
        "/page": lambda: html("<p>ok</p>"),
        "/file": lambda: file(tmp_path / "page.html"),
        "/own": lambda: html("<p>ok</p>", headers={"Content-Security-Policy": "sandbox"}),
        "/data": lambda: text_response("ok"),
    }

    async def answer(request: Request) -> Response:
        return answers[request.path]()

    def routes(router: Router) -> None:
        for path in answers:
            router.get(path, answer)

    async with TestClient(Options(env=read_testing_env({}), routes=Routes(web=routes))) as c:
        for path in ("/page", "/file"):
            sent = (await c.get(path)).headers
            assert sent["content-security-policy"] == "base-uri 'self'; object-src 'none'"
            assert sent["permissions-policy"] == "camera=(), geolocation=(), microphone=()"
        assert (await c.get("/own")).headers["content-security-policy"] == "sandbox"
        sent = (await c.get("/data")).headers
        assert not {"content-security-policy", "permissions-policy"} & set(sent)


# ---------------------------------------------------------------------------
# BOARD-008: Public exports for current_unit, SecretStr, and HTTP errors
# ---------------------------------------------------------------------------


def test_public_exports() -> None:
    assert karu.current_unit is internal_current_unit
    assert config.SecretStr is InternalSecretStr
    assert crypt.SecretStr is InternalSecretStr
    assert SecretStr is InternalSecretStr
    for name in (
        "HttpError",
        "BadRequestError",
        "UnauthorizedError",
        "ForbiddenError",
        "NotFoundError",
        "MethodNotAllowedError",
        "RequestTimeoutError",
        "PayloadTooLargeError",
        "ValidationError",
        "TooManyAttemptsError",
        "CSRFTokenMismatchError",
        "InvalidSignatureError",
        "ExpiredSignatureError",
    ):
        assert getattr(web, name) is getattr(internal_errors, name)


# ---------------------------------------------------------------------------
# BOARD-009: ViaGuard.__init__ fails fast on invalid resolver argument
# ---------------------------------------------------------------------------


def test_via_guard_validates_resolvers_at_init() -> None:
    async def resolver(_r: Request) -> dict[str, str] | None:
        return None

    with pytest.raises(TypeError, match=r"via\(fn\)\.or_session\(guard\).*via\(fn\)\.optional\(\)"):
        ViaGuard(cast(Any, resolver))

    for bad in ((), "not-a-seq", 123, ("not-callable",)):
        with pytest.raises(TypeError):
            ViaGuard(cast(Any, bad))

    guard = via(resolver).optional()
    assert isinstance(guard, ViaGuard)


# ---------------------------------------------------------------------------
# BOARD-010: Authenticatable error names missing protocol methods
# ---------------------------------------------------------------------------


class _Base(orm.Model, DeclarativeBase):
    pass


class _MissingSetRemember(_Base):
    __tablename__ = "missing_remember_users"

    id: Mapped[int] = mapped_column(primary_key=True, default=1)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return "hash"

    def remember_token(self) -> str | None:
        return None


class _ValidAuthUser(_Base):
    __tablename__ = "valid_auth_users"

    id: Mapped[int] = mapped_column(primary_key=True, default=1)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return "hash"

    def remember_token(self) -> str | None:
        return None

    def set_remember_token(self, token: str | None) -> None:
        del token


class _MissingAll:
    pass


async def test_authenticatable_error_lists_missing_methods() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        with pytest.raises(TypeError, match=r"must implement Authenticatable") as init_exc:
            ModelUsers(cast(Any, _MissingSetRemember), db=db)
        assert "set_remember_token" in str(init_exc.value)

        hasher = Hasher(HashingConfig(time_cost=1, memory_cost=16384, parallelism=1))
        users = ModelUsers(_ValidAuthUser, db=db)
        guard = SessionGuard(users, hasher=hasher)

        async with TestClient(Options(env=read_testing_env({}), db=db)) as c, c.scope():
            fake_req = cast(Request, None)
            with pytest.raises(TypeError, match=r"must implement Authenticatable") as exc1:
                await guard.login(fake_req, cast(Any, _MissingSetRemember()))
            assert "set_remember_token" in str(exc1.value)

            with pytest.raises(TypeError, match=r"must implement Authenticatable") as exc2:
                await guard.login(fake_req, cast(Any, _MissingAll()))
            msg = str(exc2.value)
            for method in ("auth_id", "auth_password", "remember_token", "set_remember_token"):
                assert method in msg

            with pytest.raises(TypeError, match="set_remember_token"):
                await users.update_remember_token(cast(Any, _MissingSetRemember()), "tok")
            with pytest.raises(TypeError, match="set_remember_token"):
                await users.update_password(cast(Any, _MissingSetRemember()), "pw-hash")
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# BOARD-011: TestClient.cookies read-only jar snapshot
# ---------------------------------------------------------------------------


async def test_client_cookies_snapshot_and_expiry() -> None:
    def web_routes(router: Router) -> None:
        async def set_cookies(_r: Request) -> Response:
            return (
                text_response("ok")
                .with_cookie(Cookie(name="pref", value="compact", path="/"))
                .with_cookie(Cookie(name="ephemeral", value="yes", max_age=60, path="/"))
            )

        router.get("/set", set_cookies)

    async with TestClient(
        Options(env=read_testing_env({"APP_KEY": generate_key()}), routes=Routes(web=web_routes)),
        base_url="https://localhost",
    ) as c:
        assert c.cookies == {}
        (await c.get("/set")).assert_ok()
        snap = c.cookies
        assert snap == {"pref": "compact", "ephemeral": "yes"}
        snap["pref"] = "mutated"
        assert c.cookies["pref"] == "compact"
        c.travel(timedelta(seconds=61))
        assert c.cookies == {"pref": "compact"}


async def test_social_manager_typed_driver_and_two_arg_options_factory() -> None:
    from karu.auth.social import OIDCProvider
    from karu.config import Config, Env

    seen_env: list[str] = []

    def build_providers(cfg: Config, env: Env) -> dict[str, OAuthProvider]:
        seen_env.append(env.string("OIDC_ISSUER", ""))
        return {
            "oidc": OIDCProvider(
                issuer=env.string("OIDC_ISSUER", "https://idp.example.test"),
                client_id="cid",
                client_secret="sec",
                redirect_uri=f"{cfg.app.url}/auth/oidc/callback",
            ),
            "google": GoogleProvider(
                OAuthConfig("gid", SecretStr("gsec"), f"{cfg.app.url}/auth/google/callback")
            ),
        }

    def web_routes(router: Router) -> None:
        async def oidc_login(request: Request) -> Response:
            provider = request.app.social.driver("oidc", OIDCProvider)
            return await provider.redirect(request)

        router.middleware(EncryptCookies(), StartSession(MemorySessionStore())).get(
            "/auth/oidc", oidc_login
        )

    opts = Options(
        env=read_testing_env(
            {
                "APP_KEY": generate_key(),
                "APP_URL": "https://app.example.test",
                "OIDC_ISSUER": "https://sso.example.test",
            }
        ),
        routes=Routes(web=web_routes),
        social_providers=build_providers,
    )
    async with TestClient(opts, base_url="https://app.example.test") as client:
        oidc = client.app.social.driver("oidc", OIDCProvider)
        assert isinstance(oidc, OIDCProvider)
        assert seen_env == ["https://sso.example.test"]

        with pytest.raises(TypeError, match="OIDCProvider"):
            client.app.social.driver("google", OIDCProvider)

        with client.fake_http() as fake:
            fake.fake(
                "https://sso.example.test/.well-known/openid-configuration",
                HttpFake.response(
                    json={
                        "issuer": "https://sso.example.test",
                        "authorization_endpoint": "https://sso.example.test/authorize",
                        "token_endpoint": "https://sso.example.test/token",
                        "jwks_uri": "https://sso.example.test/jwks",
                    }
                ),
            )
            resp = await client.get("/auth/oidc")
            resp.assert_status(302)
            assert resp.headers["location"].startswith("https://sso.example.test/authorize")

    # 1-arg Callable[[Config], ...] remains backward compatible
    one_arg_app = karu.App(
        Options(
            env=read_testing_env(
                {"APP_KEY": generate_key(), "APP_URL": "https://app.example.test"}
            ),
            social_providers=lambda cfg: {
                "google": GoogleProvider(OAuthConfig("gid", SecretStr("gsec"), f"{cfg.app.url}/cb"))
            },
        )
    )
    assert isinstance(one_arg_app.social.driver("google"), GoogleProvider)
