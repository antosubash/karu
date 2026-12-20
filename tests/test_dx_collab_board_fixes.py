"""Regression tests for karu-collab-board DX & security fixes (BOARD-002..011)."""

from __future__ import annotations

import base64
import json
import time
from datetime import timedelta
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

import karu
from karu import Options, Routes, config, crypt, model, web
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
from karu.auth.social._security import verify_id_token
from karu.config import DatabaseConfig, HashingConfig, read_testing_env
from karu.cookie import Cookie
from karu.crypt import generate_key
from karu.db import open_db
from karu.hash import Hasher
from karu.middleware import SecurityHeaders
from karu.routing import Router
from karu.session import EncryptCookies, MemorySessionStore, StartSession
from karu.testing import HttpFake, TestClient
from karu.web import Request, Response
from karu.web import json as json_response
from karu.web import text as text_response


def _unsigned_jwt(claims: dict[str, Any]) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=").decode("ascii")
    body = base64.urlsafe_b64encode(json.dumps(claims).encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"{hdr}.{body}.sig"


class _FakeOAuth(OAuthProvider):
    name = "fake"
    authorize_url = "https://idp.example.test/auth"
    token_url = "https://idp.example.test/token"
    userinfo_url = "https://idp.example.test/userinfo"


# ---------------------------------------------------------------------------
# BOARD-002: OAuthProvider._client() honors active HttpFake
# ---------------------------------------------------------------------------


async def test_board002_oauth_uses_active_http_fake_and_explicit_transport_wins() -> None:
    cfg = OAuthConfig("cid", SecretStr("sec"), "https://app.example.test/cb")
    provider = _FakeOAuth(cfg)
    store = MemorySessionStore()

    def web_routes(router: Router) -> None:
        async def start(r: Request) -> Response:
            return provider.redirect(r)

        async def cb(r: Request) -> Response:
            user = await provider.user(r)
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

    def explicit_handler(req: httpx.Request) -> httpx.Response:
        explicit_hits.append(str(req.url))
        if req.url.path == "/token":
            return httpx.Response(200, json={"access_token": "tok-explicit"})
        return httpx.Response(200, json={"sub": "u-explicit"})

    explicit_provider = GoogleProvider(cfg, transport=httpx.MockTransport(explicit_handler))
    with HttpFake() as fake:
        fake.prevent_stray_requests()
        async with explicit_provider._client() as client:
            resp = await client.get("https://idp.example.test/token")
            assert resp.status_code == 200
        fake.assert_nothing_sent()
    assert explicit_hits == ["https://idp.example.test/token"]


# ---------------------------------------------------------------------------
# BOARD-003 & BOARD-004: OAuthError 400 contract + fail-closed id_token check
# ---------------------------------------------------------------------------


async def test_board003_oauth_error_keeps_400_contract_and_documents_it() -> None:
    assert OAuthError.status_code == 400
    assert OAuthError.__doc__ is not None
    assert "400" in OAuthError.__doc__
    assert "403" in OAuthError.__doc__


async def test_board004_verify_id_token_fails_closed_without_verifier() -> None:
    cfg = OAuthConfig("cid", SecretStr("sec"), "https://app.example.test/cb")
    now = time.time()
    token = _unsigned_jwt({"aud": "cid", "exp": now + 300, "nonce": "n1"})

    with pytest.raises(OAuthError, match="id_token_verifier"):
        await verify_id_token(token, cfg, "n1", now, OAuthError)

    claims = await verify_id_token(token, cfg, "n1", now, OAuthError, allow_unverified=True)
    assert claims["aud"] == "cid"

    with pytest.raises(OAuthError, match="nonce mismatch"):
        await verify_id_token(token, cfg, "wrong", now, OAuthError, allow_unverified=True)

    # Full OAuth callback fails closed by default when token response contains id_token.
    store = MemorySessionStore()
    nonce_box = {"nonce": ""}
    strict_provider = _FakeOAuth(cfg)
    opt_in_provider = _FakeOAuth(cfg, allow_unverified_id_token=True)

    def web_routes(router: Router) -> None:
        async def start(r: Request) -> Response:
            resp = strict_provider.redirect(r)
            nonce_box["nonce"] = parse_qs(urlsplit(resp.headers["location"]).query)["nonce"][0]
            return resp

        async def cb_strict(r: Request) -> Response:
            u = await strict_provider.user(r)
            return json_response({"id": u.id})

        async def cb_opt_in(r: Request) -> Response:
            u = await opt_in_provider.user(r)
            return json_response({"id": u.id})

        router.middleware(EncryptCookies(), StartSession(store)).group(
            lambda g: (
                g.get("/start", start),
                g.get("/cb-strict", cb_strict),
                g.get("/cb-opt-in", cb_opt_in),
            )
        )

    async with TestClient(
        Options(env=read_testing_env({"APP_KEY": generate_key()}), routes=Routes(web=web_routes)),
        base_url="https://localhost",
    ) as c:
        with c.fake_http() as fake:
            fake.fake(
                "https://idp.example.test/token",
                lambda _req: HttpFake.response(
                    json={
                        "access_token": "tok",
                        "id_token": _unsigned_jwt(
                            {
                                "aud": "cid",
                                "exp": time.time() + 300,
                                "nonce": nonce_box["nonce"],
                            }
                        ),
                    }
                ),
            )
            fake.fake(
                "https://idp.example.test/userinfo",
                HttpFake.response(json={"sub": "u-1"}),
            )

            s1 = await c.get("/start")
            st1 = parse_qs(urlsplit(s1.headers["location"]).query)["state"][0]
            denied = await c.get("/cb-strict", params={"code": "c1", "state": st1})
            denied.assert_status(400)
            assert "id_token_verifier" in denied.text

            s2 = await c.get("/start")
            st2 = parse_qs(urlsplit(s2.headers["location"]).query)["state"][0]
            allowed = await c.get("/cb-opt-in", params={"code": "c2", "state": st2})
            allowed.assert_ok().assert_json({"id": "u-1"})


# ---------------------------------------------------------------------------
# BOARD-005: SecurityHeaders optional CSP, Referrer-Policy, Permissions-Policy
# ---------------------------------------------------------------------------


async def test_board005_security_headers_defaults_and_optional_policies() -> None:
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
        assert "referrer-policy" not in r_def.headers
        assert "permissions-policy" not in r_def.headers

        r_hard = await c.get("/hardened")
        assert r_hard.headers["content-security-policy"] == "default-src 'self'"
        assert r_hard.headers["referrer-policy"] == "strict-origin-when-cross-origin"
        assert r_hard.headers["permissions-policy"] == "camera=()"

        r_custom = await c.get("/custom")
        assert r_custom.headers["referrer-policy"] == "no-referrer"
        assert r_custom.headers["content-security-policy"] == "default-src 'self'"


# ---------------------------------------------------------------------------
# BOARD-008: Public exports for current_unit, SecretStr, and HTTP errors
# ---------------------------------------------------------------------------


def test_board008_public_exports() -> None:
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


def test_board009_via_guard_validates_resolvers_at_init() -> None:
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


@model.dataclass(table="missing_remember_users")
class _MissingSetRemember:
    id: int = 1

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return "hash"

    def remember_token(self) -> str | None:
        return None


class _MissingAll:
    pass


async def test_board010_authenticatable_error_lists_missing_methods() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        hasher = Hasher(HashingConfig(time_cost=1, memory_cost=16384, parallelism=1))
        users = ModelUsers(_MissingSetRemember, db=db)
        guard = SessionGuard(users, hasher=hasher)

        async with TestClient(Options(env=read_testing_env({}), db=db)) as c, c.scope():
            fake_req = cast(Request, None)
            with pytest.raises(TypeError, match=r"must implement Authenticatable") as exc1:
                await guard.login(fake_req, _MissingSetRemember())
            assert "set_remember_token" in str(exc1.value)

            with pytest.raises(TypeError, match=r"must implement Authenticatable") as exc2:
                await guard.login(fake_req, cast(Any, _MissingAll()))
            msg = str(exc2.value)
            for method in ("auth_id", "auth_password", "remember_token", "set_remember_token"):
                assert method in msg

            with pytest.raises(TypeError, match="set_remember_token"):
                await users.update_remember_token(_MissingSetRemember(), "tok")
            with pytest.raises(TypeError, match="set_remember_token"):
                await users.update_password(_MissingSetRemember(), "pw-hash")
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# BOARD-011: TestClient.cookies read-only jar snapshot
# ---------------------------------------------------------------------------


async def test_board011_test_client_cookies_snapshot_and_expiry() -> None:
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
