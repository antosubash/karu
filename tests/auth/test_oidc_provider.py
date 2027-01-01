"""Tests for generic OIDCProvider: Discovery 1.0, JWKS, claim mapping, and RP-initiated logout."""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from joserfc import jwt
from joserfc.jwk import ECKey, KeySet, OctKey, RSAKey

from karu import Options, Routes
from karu._internal.clock import FrozenClock
from karu._internal.json import SecretStr
from karu.auth.social import (
    OAuthConfig,
    OAuthError,
    OIDCDiscovery,
    OIDCProvider,
)
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.session import EncryptCookies, StartSession
from karu.testing import HttpFake, TestClient
from karu.web import Request, Response, json_response

ISSUER = "https://idp.example.test/realms/app"
DISCOVERY_URL = f"{ISSUER}/.well-known/openid-configuration"
AUTH_URL = f"{ISSUER}/protocol/openid-connect/auth"
TOKEN_URL = f"{ISSUER}/protocol/openid-connect/token"
USERINFO_URL = f"{ISSUER}/protocol/openid-connect/userinfo"
JWKS_URL = f"{ISSUER}/protocol/openid-connect/certs"
END_SESSION_URL = f"{ISSUER}/protocol/openid-connect/logout"
REDIRECT_URI = "https://app.example.test/auth/oidc/callback"

SIGNING_KEY = RSAKey.generate_key(2048, {"kid": "oidc-key-1"})
OTHER_KEY = RSAKey.generate_key(2048, {"kid": "oidc-key-1"})
EC_KEY = ECKey.generate_key("P-256", {"kid": "oidc-ec-1"})
SHARED_KEY = OctKey.generate_key(256)


def _jwks(*keys: RSAKey | ECKey) -> dict[str, Any]:
    return dict(KeySet(list(keys)).as_dict(private=False))


def _discovery(**overrides: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "issuer": ISSUER,
        "authorization_endpoint": AUTH_URL,
        "token_endpoint": TOKEN_URL,
        "userinfo_endpoint": USERINFO_URL,
        "jwks_uri": JWKS_URL,
        "end_session_endpoint": END_SESSION_URL,
    }
    doc.update(overrides)
    return {k: v for k, v in doc.items() if v is not None}


def _sign_id_token(
    login_nonce: str,
    /,
    *,
    key: Any = SIGNING_KEY,
    alg: str = "RS256",
    now: int | None = None,
    **claims_overrides: Any,
) -> str:
    ts = int(time.time()) if now is None else now
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "sub": "user-123",
        "aud": "my-client",
        "iat": ts,
        "exp": ts + 300,
        "nonce": login_nonce,
        "email": "ada@example.test",
        "email_verified": True,
        "name": "Ada Lovelace",
        **claims_overrides,
    }
    claims = {k: v for k, v in claims.items() if v is not ...}
    return jwt.encode({"alg": alg}, claims, key, algorithms=[alg])


def _make_client(provider: OIDCProvider, *, key: str = "oidc") -> TestClient:
    async def _start(request: Request) -> Response:
        drv = request.app.social.driver(key)
        assert isinstance(drv, OIDCProvider)
        return await drv.redirect(request)

    async def _callback(request: Request) -> Response:
        user = await request.app.social.driver(key).user(request)
        return json_response(
            {
                "id": user.id,
                "email": user.email,
                "email_verified": user.email_verified,
                "name": user.name,
                "avatar": user.avatar,
                "claims": dict(user.claims),
                "raw": user.raw,
            }
        )

    def _web(r: Any) -> None:
        r.middleware(EncryptCookies(), StartSession()).group(
            lambda g: (g.get("/start", _start), g.get("/callback", _callback))
        )

    return TestClient(
        Options(
            env=read_testing_env({"APP_KEY": generate_key()}),
            routes=Routes(web=_web),
            social_providers={key: provider},
        ),
        base_url="https://app.example.test",
    )


# ---------------------------------------------------------------------------
# End-to-end flow with client.fake_http()
# ---------------------------------------------------------------------------


async def test_oidc_end_to_end_login_with_fake_http() -> None:
    provider = OIDCProvider(
        issuer=ISSUER,
        client_id="my-client",
        client_secret=SecretStr("super-secret"),
        redirect_uri=REDIRECT_URI,
        name="keycloak",
    )
    nonces: list[str] = []

    async with _make_client(provider, key="keycloak") as client:
        with client.fake_http() as fake:
            fake.prevent_stray_requests()
            fake.fake(DISCOVERY_URL, HttpFake.response(json=_discovery()))
            fake.fake(JWKS_URL, HttpFake.response(json=_jwks(SIGNING_KEY)))
            fake.fake(
                TOKEN_URL,
                lambda _req: HttpFake.response(
                    json={
                        "access_token": "acc-1",
                        "token_type": "Bearer",
                        "expires_in": 3600,
                        "id_token": _sign_id_token(nonces[-1]),
                    }
                ),
            )
            fake.fake(
                USERINFO_URL,
                HttpFake.response(
                    json={
                        "sub": "user-123",
                        "email": "ada@example.test",
                        "email_verified": True,
                        "name": "Ada Byron",
                        "picture": "https://cdn.example.test/ada.png",
                    }
                ),
            )

            start = await client.get("/start")
            start.assert_status(302)
            location = start.headers["location"]
            assert location.startswith(f"{AUTH_URL}?")
            query = parse_qs(urlsplit(location).query)
            assert query["client_id"] == ["my-client"]
            assert query["redirect_uri"] == [REDIRECT_URI]
            assert query["scope"] == ["openid email profile"]
            assert query["code_challenge_method"] == ["S256"]
            nonces.append(query["nonce"][0])

            cb = await client.get(
                "/callback", params={"code": "code-1", "state": query["state"][0]}
            )
            cb.assert_ok()
            body = cb.json()
            assert body["id"] == "user-123"
            assert body["email"] == "ada@example.test"
            assert body["email_verified"] is True
            assert body["name"] == "Ada Byron"
            assert body["avatar"] == "https://cdn.example.test/ada.png"
            assert body["claims"]["iss"] == ISSUER
            assert body["claims"]["sub"] == "user-123"
            assert "super-secret" not in cb.text

            # Discovery + token + JWKS + userinfo = 4 outbound HTTP requests.
            fake.assert_sent_count(4)

            # Replay of the same callback fails with 400.
            replay = await client.get(
                "/callback", params={"code": "code-1", "state": query["state"][0]}
            )
            replay.assert_status(400)


async def test_oidc_works_without_userinfo_endpoint_and_with_fetch_userinfo_false() -> None:
    provider = OIDCProvider(
        issuer=ISSUER,
        client_id="my-client",
        client_secret="sec",
        redirect_uri=REDIRECT_URI,
    )
    nonces: list[str] = []

    async with _make_client(provider) as client:
        with client.fake_http() as fake:
            fake.prevent_stray_requests()
            fake.fake(DISCOVERY_URL, HttpFake.response(json=_discovery(userinfo_endpoint=None)))
            fake.fake(JWKS_URL, HttpFake.response(json=_jwks(EC_KEY)))
            fake.fake(
                TOKEN_URL,
                lambda _req: HttpFake.response(
                    json={
                        "access_token": "acc-ec",
                        "id_token": _sign_id_token(
                            nonces[-1],
                            key=EC_KEY,
                            alg="ES256",
                            picture="https://cdn.example.test/ec.png",
                        ),
                    }
                ),
            )

            start = await client.get("/start")
            query = parse_qs(urlsplit(start.headers["location"]).query)
            nonces.append(query["nonce"][0])

            cb = await client.get("/callback", params={"code": "c1", "state": query["state"][0]})
            cb.assert_ok()
            body = cb.json()
            assert body["id"] == "user-123"
            assert body["name"] == "Ada Lovelace"
            assert body["avatar"] == "https://cdn.example.test/ec.png"
            # No userinfo call was made.
            fake.assert_sent_count(3)

    # Also verify fetch_userinfo=False skips userinfo even when advertised.
    provider_no_ui = OIDCProvider(
        issuer=ISSUER,
        client_id="my-client",
        client_secret="sec",
        redirect_uri=REDIRECT_URI,
        fetch_userinfo=False,
    )
    nonces.clear()
    async with _make_client(provider_no_ui) as client:
        with client.fake_http() as fake:
            fake.prevent_stray_requests()
            fake.fake(DISCOVERY_URL, HttpFake.response(json=_discovery()))
            fake.fake(JWKS_URL, HttpFake.response(json=_jwks(SIGNING_KEY)))
            fake.fake(
                TOKEN_URL,
                lambda _req: HttpFake.response(
                    json={"access_token": "acc-2", "id_token": _sign_id_token(nonces[-1])}
                ),
            )
            start = await client.get("/start")
            query = parse_qs(urlsplit(start.headers["location"]).query)
            nonces.append(query["nonce"][0])
            cb = await client.get("/callback", params={"code": "c2", "state": query["state"][0]})
            cb.assert_ok()
            fake.assert_sent_count(3)


# ---------------------------------------------------------------------------
# Discovery caching, TTL refresh, concurrency, and per-instance isolation
# ---------------------------------------------------------------------------


async def test_discovery_caching_ttl_refresh_and_concurrency() -> None:
    clock = FrozenClock(datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC))
    fetches = 0
    current_jwks = JWKS_URL

    def _handler(_req: httpx2.Request) -> httpx2.Response:
        nonlocal fetches
        fetches += 1
        return httpx2.Response(200, json=_discovery(jwks_uri=current_jwks))

    provider = OIDCProvider(
        issuer=ISSUER,
        client_id="my-client",
        client_secret="sec",
        discovery_ttl=60.0,
        transport=httpx2.MockTransport(_handler),
        clock=clock,
    )

    # Concurrent calls coalesce into a single discovery fetch.
    docs = await asyncio.gather(*(provider.discover() for _ in range(5)))
    assert fetches == 1
    assert all(isinstance(d, OIDCDiscovery) and d.issuer == ISSUER for d in docs)

    # Still cached at t + 59s.
    clock.travel(timedelta(seconds=59))
    await provider.discover()
    assert fetches == 1

    # Expired at t + 60s -> refetches and picks up rotated jwks_uri.
    current_jwks = f"{ISSUER}/protocol/openid-connect/certs-v2"
    clock.travel(timedelta(seconds=1))
    refreshed = await provider.discover()
    assert fetches == 2
    assert refreshed.jwks_uri == current_jwks
    assert provider._keys is not None
    assert provider._keys.url == current_jwks

    # Explicit force=True bypasses cache.
    await provider.discover(force=True)
    assert fetches == 3


async def test_two_oidc_providers_have_isolated_discovery_caches() -> None:
    hits: dict[str, int] = {"a": 0, "b": 0}
    issuer_a = "https://a.example.test"
    issuer_b = "https://b.example.test"

    def _make_transport(label: str, iss: str) -> httpx2.MockTransport:
        def _handle(_req: httpx2.Request) -> httpx2.Response:
            hits[label] += 1
            return httpx2.Response(
                200,
                json={
                    "issuer": iss,
                    "authorization_endpoint": f"{iss}/auth",
                    "token_endpoint": f"{iss}/token",
                    "jwks_uri": f"{iss}/jwks",
                },
            )

        return httpx2.MockTransport(_handle)

    p_a = OIDCProvider(issuer_a, transport=_make_transport("a", issuer_a))
    p_b = OIDCProvider(issuer_b, transport=_make_transport("b", issuer_b))

    doc_a = await p_a.discover()
    doc_b = await p_b.discover()
    assert doc_a.issuer == issuer_a
    assert doc_b.issuer == issuer_b
    assert hits == {"a": 1, "b": 1}


async def test_trailing_slash_issuer_discovery_url() -> None:
    issuer_with_slash = "https://tenant.auth0.example.test/"
    seen_urls: list[str] = []

    def _handle(req: httpx2.Request) -> httpx2.Response:
        seen_urls.append(str(req.url))
        return httpx2.Response(
            200,
            json={
                "issuer": issuer_with_slash,
                "authorization_endpoint": "https://tenant.auth0.example.test/authorize",
                "token_endpoint": "https://tenant.auth0.example.test/oauth/token",
                "jwks_uri": "https://tenant.auth0.example.test/.well-known/jwks.json",
            },
        )

    provider = OIDCProvider(issuer_with_slash, transport=httpx2.MockTransport(_handle))
    assert (
        provider.discovery_url
        == "https://tenant.auth0.example.test/.well-known/openid-configuration"
    )
    doc = await provider.discover()
    assert doc.issuer == issuer_with_slash
    assert seen_urls == [provider.discovery_url]


# ---------------------------------------------------------------------------
# Discovery & ID token failure modes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("response", "expected_message"),
    [
        (httpx2.Response(503), "status 503"),
        (httpx2.Response(302, headers={"location": "https://evil.test"}), "status 302"),
        (httpx2.Response(200, text="<html>oops</html>"), "invalid JSON"),
        (httpx2.Response(200, json=["not-an-object"]), "non-object"),
        (httpx2.Response(200, json=_discovery(issuer="https://evil.test")), "issuer mismatch"),
        (httpx2.Response(200, json=_discovery(issuer=None)), "issuer mismatch"),
        (
            httpx2.Response(200, json=_discovery(authorization_endpoint=None)),
            "missing required 'authorization_endpoint'",
        ),
        (
            httpx2.Response(200, json=_discovery(token_endpoint="http://insecure.test/token")),
            "must use HTTPS",
        ),
        (
            httpx2.Response(200, json=_discovery(jwks_uri="")),
            "must be a non-empty URL",
        ),
        (
            httpx2.Response(
                200, json=_discovery(end_session_endpoint="http://insecure.test/logout")
            ),
            "must use HTTPS",
        ),
    ],
)
async def test_discovery_errors_raise_oauth_error(
    response: httpx2.Response, expected_message: str
) -> None:
    provider = OIDCProvider(
        issuer=ISSUER,
        client_id="my-client",
        client_secret="sec",
        redirect_uri=REDIRECT_URI,
        transport=httpx2.MockTransport(lambda _req: response),
    )
    with pytest.raises(OAuthError, match=expected_message):
        await provider.discover()


async def test_discovery_network_error_raises_oauth_error() -> None:
    def _fail(_req: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused by 10.0.0.9")

    provider = OIDCProvider(
        issuer=ISSUER,
        client_id="my-client",
        client_secret="sec",
        transport=httpx2.MockTransport(_fail),
    )
    with pytest.raises(OAuthError, match="Could not reach the OIDC provider") as exc_info:
        await provider.discover()
    assert "10.0.0.9" not in str(exc_info.value)


@pytest.mark.parametrize(
    ("token_builder", "expected_message"),
    [
        (lambda _n: {"access_token": "acc"}, "missing id_token"),
        (
            lambda n: {"access_token": "acc", "id_token": _sign_id_token(n, key=OTHER_KEY)},
            "bad_signature",
        ),
        (
            lambda n: {
                "access_token": "acc",
                "id_token": _sign_id_token(n, key=SHARED_KEY, alg="HS256"),
            },
            "unsupported_algorithm",
        ),
        (
            lambda n: {"access_token": "acc", "id_token": _sign_id_token(n, exp=1)},
            "expired_token",
        ),
        (
            lambda n: {
                "access_token": "acc",
                "id_token": _sign_id_token(n, iss="https://other.example.test"),
            },
            "invalid_claim",
        ),
        (
            lambda n: {"access_token": "acc", "id_token": _sign_id_token(n, aud="wrong-client")},
            "invalid_claim",
        ),
        (
            lambda n: {"access_token": "acc", "id_token": _sign_id_token(n, nonce=f"{n}-tampered")},
            "invalid_claim",
        ),
        (
            lambda n: {"access_token": "acc", "id_token": _sign_id_token(n, at_hash="bad")},
            "invalid_claim",
        ),
    ],
)
async def test_oidc_rejects_bad_id_tokens(token_builder: Any, expected_message: str) -> None:
    provider = OIDCProvider(
        issuer=ISSUER,
        client_id="my-client",
        client_secret="sec",
        redirect_uri=REDIRECT_URI,
        fetch_userinfo=False,
    )
    nonces: list[str] = []

    async with _make_client(provider) as client:
        with client.fake_http() as fake:
            fake.prevent_stray_requests()
            fake.fake(DISCOVERY_URL, HttpFake.response(json=_discovery()))
            fake.fake(JWKS_URL, HttpFake.response(json=_jwks(SIGNING_KEY)))
            fake.fake(TOKEN_URL, lambda _req: HttpFake.response(json=token_builder(nonces[-1])))

            start = await client.get("/start")
            query = parse_qs(urlsplit(start.headers["location"]).query)
            nonces.append(query["nonce"][0])
            cb = await client.get("/callback", params={"code": "c1", "state": query["state"][0]})
            cb.assert_status(400)
            assert expected_message in cb.text


async def test_oidc_rejects_userinfo_sub_mismatch() -> None:
    provider = OIDCProvider(
        issuer=ISSUER,
        client_id="my-client",
        client_secret="sec",
        redirect_uri=REDIRECT_URI,
    )
    nonces: list[str] = []

    async with _make_client(provider) as client:
        with client.fake_http() as fake:
            fake.prevent_stray_requests()
            fake.fake(DISCOVERY_URL, HttpFake.response(json=_discovery()))
            fake.fake(JWKS_URL, HttpFake.response(json=_jwks(SIGNING_KEY)))
            fake.fake(
                TOKEN_URL,
                lambda _req: HttpFake.response(
                    json={"access_token": "acc", "id_token": _sign_id_token(nonces[-1])}
                ),
            )
            fake.fake(USERINFO_URL, HttpFake.response(json={"sub": "someone-else"}))

            start = await client.get("/start")
            query = parse_qs(urlsplit(start.headers["location"]).query)
            nonces.append(query["nonce"][0])
            cb = await client.get("/callback", params={"code": "c1", "state": query["state"][0]})
            cb.assert_status(400)
            assert "different user" in cb.text


async def test_oidc_rejects_userinfo_missing_sub() -> None:
    provider = OIDCProvider(
        issuer=ISSUER,
        client_id="my-client",
        client_secret="sec",
        redirect_uri=REDIRECT_URI,
    )
    nonces: list[str] = []

    async with _make_client(provider) as client:
        with client.fake_http() as fake:
            fake.prevent_stray_requests()
            fake.fake(DISCOVERY_URL, HttpFake.response(json=_discovery()))
            fake.fake(JWKS_URL, HttpFake.response(json=_jwks(SIGNING_KEY)))
            fake.fake(
                TOKEN_URL,
                lambda _req: HttpFake.response(
                    json={"access_token": "acc", "id_token": _sign_id_token(nonces[-1])}
                ),
            )
            fake.fake(USERINFO_URL, HttpFake.response(json={"email": "ada@example.test"}))

            start = await client.get("/start")
            query = parse_qs(urlsplit(start.headers["location"]).query)
            nonces.append(query["nonce"][0])
            cb = await client.get("/callback", params={"code": "c1", "state": query["state"][0]})
            cb.assert_status(400)
            assert "different user" in cb.text


@pytest.mark.parametrize(
    ("claim_map", "id_claims", "userinfo"),
    [
        (
            None,
            {"email": "verified@example.test", "email_verified": True},
            {"sub": "user-123", "email": "unverified@example.test"},
        ),
        (
            {"email": "mail", "email_verified": "mail_verified"},
            {"mail": "verified@example.test", "mail_verified": True},
            {"sub": "user-123", "mail": "unverified@example.test"},
        ),
        (
            {"email": "contact.email", "email_verified": "contact.verified"},
            {"contact": {"email": "verified@example.test", "verified": True}},
            {"sub": "user-123", "contact": {"email": "unverified@example.test"}},
        ),
    ],
)
async def test_oidc_drops_stale_email_verified_when_userinfo_overrides_email(
    claim_map: dict[str, str] | None,
    id_claims: dict[str, Any],
    userinfo: dict[str, Any],
) -> None:
    provider = OIDCProvider(
        issuer=ISSUER,
        client_id="my-client",
        client_secret="sec",
        redirect_uri=REDIRECT_URI,
        claim_map=claim_map,
    )
    nonces: list[str] = []

    async with _make_client(provider) as client:
        with client.fake_http() as fake:
            fake.prevent_stray_requests()
            fake.fake(DISCOVERY_URL, HttpFake.response(json=_discovery()))
            fake.fake(JWKS_URL, HttpFake.response(json=_jwks(SIGNING_KEY)))
            fake.fake(
                TOKEN_URL,
                lambda _req: HttpFake.response(
                    json={
                        "access_token": "acc",
                        "id_token": _sign_id_token(nonces[-1], **id_claims),
                    }
                ),
            )
            fake.fake(USERINFO_URL, HttpFake.response(json=userinfo))

            start = await client.get("/start")
            query = parse_qs(urlsplit(start.headers["location"]).query)
            nonces.append(query["nonce"][0])
            cb = await client.get("/callback", params={"code": "c1", "state": query["state"][0]})
            cb.assert_ok()
            body = cb.json()
            assert body["email"] == "unverified@example.test"
            assert body["email_verified"] is None


# ---------------------------------------------------------------------------
# Configurable claim mapping (flat, namespaced URL, and nested dot-paths)
# ---------------------------------------------------------------------------


async def test_oidc_claim_mapping_standard_and_custom_groups_roles() -> None:
    provider = OIDCProvider(
        issuer=ISSUER,
        client_id="my-client",
        client_secret="sec",
        redirect_uri=REDIRECT_URI,
        claim_map={
            "id": "uid",
            "email": "mail",
            "email_verified": "mail_verified",
            "name": "preferred_username",
            "picture": "avatar_uri",
            "roles": "realm_access.roles",
            "groups": "https://app.example.test/groups",
        },
        fetch_userinfo=False,
    )
    nonces: list[str] = []

    async with _make_client(provider) as client:
        with client.fake_http() as fake:
            fake.prevent_stray_requests()
            fake.fake(DISCOVERY_URL, HttpFake.response(json=_discovery()))
            fake.fake(JWKS_URL, HttpFake.response(json=_jwks(SIGNING_KEY)))
            fake.fake(
                TOKEN_URL,
                lambda _req: HttpFake.response(
                    json={
                        "access_token": "acc",
                        "id_token": _sign_id_token(
                            nonces[-1],
                            uid="kc-99",
                            mail="grace@example.test",
                            mail_verified=True,
                            preferred_username="ghopper",
                            avatar_uri="https://cdn.example.test/grace.png",
                            realm_access={"roles": ["admin", "editor"]},
                            **{"https://app.example.test/groups": ["engineering", "ops"]},
                        ),
                    }
                ),
            )

            start = await client.get("/start")
            query = parse_qs(urlsplit(start.headers["location"]).query)
            nonces.append(query["nonce"][0])
            cb = await client.get("/callback", params={"code": "c1", "state": query["state"][0]})
            cb.assert_ok()
            body = cb.json()
            assert body["id"] == "kc-99"
            assert body["email"] == "grace@example.test"
            assert body["email_verified"] is True
            assert body["name"] == "ghopper"
            assert body["avatar"] == "https://cdn.example.test/grace.png"
            assert body["raw"]["roles"] == ["admin", "editor"]
            assert body["raw"]["groups"] == ["engineering", "ops"]


# ---------------------------------------------------------------------------
# RP-initiated logout
# ---------------------------------------------------------------------------


async def test_oidc_logout_url() -> None:
    provider = OIDCProvider(
        issuer=ISSUER,
        client_id="my-client",
        client_secret="sec",
        redirect_uri=REDIRECT_URI,
    )
    with HttpFake() as fake:
        fake.prevent_stray_requests()
        fake.fake(
            DISCOVERY_URL,
            HttpFake.response(json=_discovery(end_session_endpoint=f"{END_SESSION_URL}?realm=app")),
        )
        url = await provider.logout_url(
            id_token_hint="id-tok-1",
            post_logout_redirect_uri="https://app.example.test/signed-out",
            state="logout-state-1",
        )
        parsed = urlsplit(url)
        assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == END_SESSION_URL
        qs = parse_qs(parsed.query)
        assert qs == {
            "realm": ["app"],
            "id_token_hint": ["id-tok-1"],
            "client_id": ["my-client"],
            "post_logout_redirect_uri": ["https://app.example.test/signed-out"],
            "state": ["logout-state-1"],
        }

        with pytest.raises(ValueError, match="HTTPS"):
            await provider.logout_url(post_logout_redirect_uri="http://app.example.test/out")


async def test_oidc_logout_url_without_end_session_endpoint_raises() -> None:
    provider = OIDCProvider(
        issuer=ISSUER,
        client_id="my-client",
        client_secret="sec",
        transport=httpx2.MockTransport(
            lambda _req: httpx2.Response(200, json=_discovery(end_session_endpoint=None))
        ),
    )
    with pytest.raises(OAuthError, match="end_session_endpoint"):
        await provider.logout_url()


# ---------------------------------------------------------------------------
# Constructor validation & optional extra check
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"issuer": ""},
        {"issuer": "http://idp.example.test"},
        {"issuer": "https://idp.example.test?foo=bar"},
        {"issuer": "https://idp.example.test#frag"},
        {"issuer": ISSUER, "name": ""},
        {"issuer": ISSUER, "discovery_ttl": 0},
        {"issuer": ISSUER, "discovery_ttl": -10},
        {"issuer": ISSUER, "discovery_ttl": float("nan")},
        {"issuer": ISSUER, "discovery_ttl": True},
        {"issuer": ISSUER, "client_id": "cid"},
        {"issuer": ISSUER, "client_secret": "sec"},
        {
            "issuer": ISSUER,
            "client_id": "cid",
            "client_secret": "sec",
            "config": OAuthConfig("cid", SecretStr("sec"), REDIRECT_URI),
        },
        {"issuer": ISSUER, "claim_map": {"": "sub"}},
        {"issuer": ISSUER, "claim_map": {"email": ""}},
        {"issuer": ISSUER, "claim_map": {"id": "a", "sub": "b"}},
        {"issuer": ISSUER, "claim_map": {"avatar": "a", "picture": "b"}},
    ],
)
def test_oidc_init_rejects_invalid_arguments(kwargs: Mapping[str, Any]) -> None:
    with pytest.raises(ValueError):
        OIDCProvider(**kwargs)


@pytest.mark.parametrize("bad_scopes", ["openid email", b"openid"])
def test_oidc_rejects_bare_string_scopes(bad_scopes: Any) -> None:
    with pytest.raises(TypeError, match="not a bare string"):
        OIDCProvider(ISSUER, "cid", "sec", scopes=bad_scopes)


def test_oidc_allow_http_for_testing_and_config_object() -> None:
    provider = OIDCProvider(
        issuer="http://localhost:8080/realms/dev",
        config=OAuthConfig("cid", SecretStr("sec"), "http://localhost:8000/cb"),
        allow_http_for_testing=True,
    )
    assert provider.issuer == "http://localhost:8080/realms/dev"
    assert (
        provider.discovery_url
        == "http://localhost:8080/realms/dev/.well-known/openid-configuration"
    )


def test_oidc_missing_social_extra_raises_clear_import_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr("karu.auth.social._authlib", raising=False)
    monkeypatch.setitem(sys.modules, "karu.auth.social._authlib", None)
    with pytest.raises(ImportError, match=r"karu\[social\]"):
        OIDCProvider(ISSUER, "cid", "sec")
