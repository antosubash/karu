"""Social login failures: every one is a 400, consumes the pending login, and leaks nothing."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from joserfc import jwt
from joserfc.errors import BadSignatureError, JoseError
from joserfc.jwk import ECKey, KeySet, OctKey, RSAKey

from karu import Options, Routes
from karu._internal.json import SecretStr
from karu.auth.social import (
    GitHubProvider,
    GoogleProvider,
    MicrosoftProvider,
    OAuthConfig,
    OAuthError,
    OAuthProvider,
    SocialManager,
)
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.session import EncryptCookies, StartSession
from karu.testing import TestClient
from karu.testing.web import TestResponse
from karu.web import Request, Response, json_response

CONFIG = OAuthConfig("client-1", SecretStr("top-secret"), "https://app.example.com/callback")
TOKEN = {"access_token": "tok"}
PROFILE = {"sub": "g-1", "id": "p-1"}
NO_EMAILS = httpx2.Response(404)

type Reply = Callable[[], httpx2.Response] | httpx2.Response | dict[str, Any]


SIGNING_KEY = RSAKey.generate_key(2048, {"kid": "key-1"})
OTHER_KEY = RSAKey.generate_key(2048, {"kid": "key-1"})
SHARED_KEY = OctKey.generate_key(256)
NEW_KEY = RSAKey.generate_key(2048, {"kid": "key-2"})


def _published(*keys: RSAKey | ECKey) -> dict[str, Any]:
    return dict(KeySet(list(keys)).as_dict(private=False))


def _transport(token: Reply, profile: Reply, emails: Reply, keys: Reply) -> httpx2.MockTransport:
    def _handle(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            reply = token
        elif request.url.path.endswith(("/certs", "/keys")):
            assert "authorization" not in request.headers
            reply = keys
        else:
            reply = emails if request.url.path.endswith("/emails") else profile
        if isinstance(reply, httpx2.Response):
            return reply
        return httpx2.Response(200, json=reply) if isinstance(reply, dict) else reply()

    return httpx2.MockTransport(_handle)


async def _login(
    provider_cls: type[OAuthProvider] = GoogleProvider,
    *,
    token: Reply = TOKEN,
    profile: Reply = PROFILE,
    emails: Reply = NO_EMAILS,
    keys: Reply | None = None,
    callback: Mapping[str, str] | None = None,
    id_token: Callable[[str], Any] | None = None,
    **options: Any,
) -> TestResponse:
    """Log in through real start and callback routes, then prove the login can't be replayed.

    ``id_token`` builds the token response's id_token from the nonce of the login.
    """
    nonces: list[str] = []

    def _token() -> httpx2.Response:
        return httpx2.Response(200, json={**TOKEN, "id_token": (id_token or str)(nonces[-1])})

    keys = _published(SIGNING_KEY) if keys is None else keys
    transport = _transport(_token if id_token else token, profile, emails, keys)
    provider = provider_cls(CONFIG, transport=transport, **options)

    async def _start(request: Request) -> Response:
        return provider.redirect(request)

    async def _callback(request: Request) -> Response:
        user = await provider.user(request)
        return json_response(
            {
                "id": user.id,
                "email": user.email,
                "email_verified": user.email_verified,
                "tenant": user.claims.get("tid"),
            }
        )

    def _web(r: Any) -> None:
        group = r.middleware(EncryptCookies(), StartSession())
        group.group(lambda g: (g.get("/start", _start), g.get("/callback", _callback)))

    env = read_testing_env({"APP_KEY": generate_key()})
    async with TestClient(Options(env=env, routes=Routes(web=_web))) as client:
        location = (await client.get("/start")).headers["location"]
        query = parse_qs(urlsplit(location).query)
        nonces.append(query["nonce"][0])
        params = {"code": "abc", "state": query["state"][0], **(callback or {})}
        result = await client.get("/callback", params=params)
        assert "top-secret" not in result.text
        assert (await client.get("/callback", params=params)).status_code == 400
        return result


def _refuse_connection() -> httpx2.Response:
    raise httpx2.ConnectError("connection refused by 10.0.0.5")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"callback": {"state": "forged"}}, "Invalid OAuth state"),
        ({"callback": {"state": ""}}, "Invalid OAuth state"),
        ({"callback": {"code": ""}}, "Missing OAuth authorization code"),
        ({"callback": {"code": "", "error": "access_denied"}}, "refused the login: access_denied"),
        ({"callback": {"error": "<script>"}}, "refused the login: unknown error"),
        (
            {"token": httpx2.Response(401, json={"error": "invalid_client"})},
            "failed: invalid_client",
        ),
        ({"token": httpx2.Response(401, text="no")}, "status 401"),
        ({"token": httpx2.Response(503, json=TOKEN)}, "status 503"),
        ({"token": {"error": "<script>"}}, "failed: unknown error"),
        ({"token": {**TOKEN, "expires_in": "soon"}}, "returned an invalid token"),
        ({"token": {**TOKEN, "token_type": "mac"}}, "can't use the access token"),
        ({"token": httpx2.Response(302, headers={"location": "https://evil.test"})}, "status 302"),
        (
            {"token": httpx2.Response(200, text="<html>maintenance</html>")},
            "token endpoint returned",
        ),
        ({"token": httpx2.Response(200, json=["tok"])}, "returned an invalid token"),
        ({"token": {"error": "bad_verification_code"}}, "failed: bad_verification_code"),
        ({"token": {"access_token": None}}, "missing access_token"),
        ({"token": _refuse_connection}, "Could not reach the OAuth provider"),
        ({"profile": httpx2.Response(503)}, "userinfo request failed with status 503"),
        ({"profile": httpx2.Response(200, text="oops")}, "userinfo endpoint returned invalid JSON"),
        ({"profile": httpx2.Response(200, json=[1])}, "userinfo endpoint returned a non-object"),
        ({"profile": {"email": "someone@example.com"}}, "no user id"),
        ({"profile": _refuse_connection}, "Could not reach the OAuth provider"),
    ],
)
async def test_failed_logins(change: dict[str, Any], message: str) -> None:
    result = await _login(**change)
    assert result.status_code == 400
    assert message in result.text
    assert "10.0.0.5" not in result.text


@pytest.mark.parametrize("provider", [GitHubProvider, MicrosoftProvider])
async def test_every_provider_needs_a_user_id(provider: type[OAuthProvider]) -> None:
    result = await _login(provider, profile={"id": None, "email": "a@example.com"})
    assert result.status_code == 400
    assert "no user id" in result.text


@pytest.mark.parametrize(
    ("emails", "expected"),
    [
        (
            httpx2.Response(200, json=[{"email": "a@b.test", "primary": True, "verified": True}]),
            ("a@b.test", True),
        ),
        (
            httpx2.Response(200, json=[{"email": "a@b.test", "primary": True, "verified": False}]),
            (None, False),
        ),
        (httpx2.Response(403), (None, None)),
        (httpx2.Response(200, json={"message": "odd"}), (None, None)),
    ],
)
async def test_github_uses_only_a_verified_primary_email(
    emails: httpx2.Response, expected: tuple[str | None, bool | None]
) -> None:
    result = await _login(GitHubProvider, emails=emails)
    assert result.json() == {
        "id": "p-1",
        "email": expected[0],
        "email_verified": expected[1],
        "tenant": None,
    }


@pytest.mark.parametrize("verified", [True, False])
async def test_github_public_email_is_checked_against_the_verified_ones(verified: bool) -> None:
    result = await _login(
        GitHubProvider,
        profile={"id": 1, "email": "public@b.test"},
        emails=httpx2.Response(
            200,
            json=[
                {"email": "a@b.test", "primary": True, "verified": True},
                {"email": "public@b.test", "primary": False, "verified": verified},
            ],
        ),
    )
    assert result.json() == {
        "id": "1",
        "email": "public@b.test",
        "email_verified": verified,
        "tenant": None,
    }


async def test_github_email_page_that_is_not_json() -> None:
    result = await _login(GitHubProvider, emails=httpx2.Response(200, text="<html>"))
    assert result.status_code == 400


# --- id_token checks ---


def _signed(login: str, /, *, key: Any = SIGNING_KEY, alg: str = "RS256", **changes: Any) -> str:
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "sub": "g-1",
        "aud": "client-1",
        "iat": now,
        "exp": now + 300,
        "nonce": login,
        **changes,
    }
    claims = {name: value for name, value in claims.items() if value is not ...}
    return jwt.encode({"alg": alg, "kid": "key-1"}, claims, key, algorithms=[alg])


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"iss": "accounts.google.com"},
        {"aud": ["client-1"]},
        {"aud": ["other", "client-1"], "azp": "client-1"},
    ],
)
async def test_default_provider_accepts_a_signed_id_token(changes: dict[str, Any]) -> None:
    result = await _login(id_token=lambda nonce: _signed(nonce, **changes))
    assert result.status_code == 200, result.text


async def test_microsoft_issuer_names_the_tenant_of_the_token() -> None:
    def _login_from(issuer: str) -> Any:
        return _login(
            MicrosoftProvider,
            profile={"id": "p-1", "mail": "ada@example.com"},
            id_token=lambda nonce: _signed(
                nonce, tid="t-1", iss=f"https://login.microsoftonline.com/{issuer}/v2.0"
            ),
        )

    # An administrator can give an account any address, so the email is never verified.
    assert (await _login_from("t-1")).json() == {
        "id": "p-1",
        "email": "ada@example.com",
        "email_verified": False,
        "tenant": "t-1",
    }
    for issuer in ("t-2", "{tenantid}"):
        result = await _login_from(issuer)
        assert result.status_code == 400
        assert "invalid_claim" in result.text


@pytest.mark.parametrize(
    ("build", "message"),
    [
        (lambda _: 5, "decode_error"),
        (lambda _: "only.two", "id_token"),
        (lambda _: "e30.!!!.c2ln", "id_token"),
        (lambda n: _signed(n, key=OTHER_KEY), "bad_signature"),
        (lambda n: _signed(n, key=SHARED_KEY, alg="HS256"), "unsupported_algorithm"),
        (lambda n: _signed(n, exp=1), "expired_token"),
        (lambda n: _signed(n, exp=...), "missing_claim"),
        (lambda n: _signed(n, aud="other"), "invalid_claim"),
        (lambda n: _signed(n, aud=["other", "client-1"]), "missing_claim"),
        (lambda n: _signed(n, iss="https://evil.test"), "invalid_claim"),
        (lambda n: _signed(n, iss=...), "missing_claim"),
        (lambda n: _signed(n, nonce=...), "missing_claim"),
        (lambda n: _signed(n, nonce=f"{n}x"), "invalid_claim"),
        (lambda n: _signed(n, at_hash="wrong"), "invalid_claim"),
        (lambda n: _signed(n, sub="g-2"), "a different user"),
    ],
)
async def test_bad_id_tokens(build: Callable[[str], Any], message: str) -> None:
    result = await _login(id_token=build)
    assert result.status_code == 400
    assert message in result.text


@pytest.mark.parametrize(
    ("keys", "message"),
    [
        (httpx2.Response(503), "signing keys request failed with status 503"),
        (httpx2.Response(200, text="<html>"), "could not be read"),
        (httpx2.Response(200, json=[1]), "could not be read"),
        ({"keys": []}, "could not be read"),
        (_refuse_connection, "Could not reach the OAuth provider"),
    ],
)
async def test_unusable_signing_keys(keys: Reply, message: str) -> None:
    result = await _login(id_token=_signed, keys=keys)
    assert result.status_code == 400
    assert message in result.text
    assert "10.0.0.5" not in result.text


async def test_signing_keys_are_kept_until_the_provider_replaces_them() -> None:
    from karu.auth.social._authlib import SigningKeys

    published = [_published(SIGNING_KEY)]
    fetches: list[str] = []

    def _handle(request: httpx2.Request) -> httpx2.Response:
        fetches.append(str(request.url))
        return httpx2.Response(200, json=published[-1])

    keys = SigningKeys("https://idp.example.test/keys")
    new = jwt.encode({"alg": "RS256", "kid": "key-2"}, {"sub": "2"}, NEW_KEY)
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_handle)) as client:
        for _ in range(2):
            await keys.decode(client, _signed("n"), 0)
        assert len(fetches) == 1
        published.append(_published(SIGNING_KEY, NEW_KEY))
        assert (await keys.decode(client, new, 0)).claims == {"sub": "2"}
        await keys.decode(client, new, 0)
        assert len(fetches) == 2
        published.append(_published(SIGNING_KEY))
        with pytest.raises(BadSignatureError):  # withdrawn, so refused within the hour
            await keys.decode(client, new, 3600)


async def test_any_of_several_keys_without_ids_may_have_signed_the_token() -> None:
    from karu.auth.social._authlib import SigningKeys

    old, new = (RSAKey.generate_key(2048) for _ in range(2))
    other = ECKey.generate_key("P-256")
    encryption = RSAKey.generate_key(2048, {"use": "enc"})
    reply = httpx2.Response(200, json=_published(encryption, old, new, other))
    keys = SigningKeys("https://idp.example.test/keys")
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(lambda _: reply)) as client:
        for key, alg in ((old, "RS256"), (new, "RS256"), (other, "ES256")):
            token = jwt.encode({"alg": alg}, {"sub": "1"}, key)
            assert (await keys.decode(client, token, 0)).claims == {"sub": "1"}
        with pytest.raises(JoseError):
            forged = jwt.encode({"alg": "RS256"}, {"sub": "1"}, OTHER_KEY)
            await keys.decode(client, forged, 0)


async def test_unusable_keys_beside_the_signing_key_are_skipped() -> None:
    published = _published(ECKey.generate_key("P-384", {"kid": "key-1"}), SIGNING_KEY)
    published["keys"] += [
        {"kty": "EC", "crv": "BP-256", "kid": "x", "x": "AA", "y": "AA"},
        {"kty": "EC", "crv": "P-256", "kid": "y", "x": "AA", "y": "AA"},
        {"kty": "RSA", "kid": "z"},
        {"kid": "no-type"},
        "no-key",
    ]
    assert (await _login(id_token=_signed, keys=published)).status_code == 200


async def test_id_token_from_a_provider_without_signing_keys() -> None:
    class _Plain(GoogleProvider):
        jwks_url = ""
        issuers = ()

    result = await _login(_Plain, id_token=_signed)
    assert result.status_code == 400
    assert "set its jwks_url and issuers" in result.text


# --- Setup mistakes ---


async def test_redirect_and_callback_need_a_session() -> None:
    provider = GoogleProvider(CONFIG)

    async def _start(request: Request) -> Response:
        return provider.redirect(request)

    async def _callback(request: Request) -> Response:
        await provider.user(request)
        raise AssertionError("unreachable")

    routes = Routes(api=lambda r: (r.get("/start", _start), r.get("/callback", _callback)))
    async with TestClient(Options(env=read_testing_env(), routes=routes)) as client:
        for path in ("/api/start", "/api/callback?code=a&state=b"):
            result = await client.get(path)
            assert result.status_code == 400
            assert "requires an active session" in result.text


def test_signing_keys_need_an_issuer() -> None:
    class _NoIssuer(GoogleProvider):
        issuers = ()

    with pytest.raises(ValueError, match="both jwks_url and issuers"):
        _NoIssuer()


def test_missing_extra_is_named_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr("karu.auth.social._authlib", raising=False)
    monkeypatch.setitem(sys.modules, "karu.auth.social._authlib", None)
    with pytest.raises(ImportError, match=r"karu\[social\]"):
        GoogleProvider(CONFIG)


def test_manager_and_missing_config() -> None:
    manager = SocialManager({"google": GoogleProvider()})
    assert manager.names() == ("google",)
    with pytest.raises(OAuthError, match="Unknown social OAuth provider"):
        manager.driver("myspace")
    with pytest.raises(ValueError, match="non-empty"):
        manager.register("", GoogleProvider())
    with pytest.raises(OAuthError, match="no default OAuthConfig"):
        manager.driver("google").redirect(None)  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    ("new", "alg"),
    [(RSAKey.generate_key(2048), "RS256"), (ECKey.generate_key("P-256"), "ES256")],
)
async def test_a_new_key_without_an_id_is_fetched(new: Any, alg: str) -> None:
    from karu.auth.social._authlib import SigningKeys

    old = RSAKey.generate_key(2048)
    published = [_published(old)]
    transport = httpx2.MockTransport(lambda _: httpx2.Response(200, json=published[-1]))
    keys = SigningKeys("https://idp.example.test/keys")
    async with httpx2.AsyncClient(transport=transport) as client:
        await keys.decode(client, jwt.encode({"alg": "RS256"}, {"sub": "1"}, old), 0)
        published.append(_published(new))
        token = await keys.decode(client, jwt.encode({"alg": alg}, {"sub": "2"}, new), 0)
    assert token.claims == {"sub": "2"}


async def test_a_null_token_type_means_bearer() -> None:
    result = await _login(token={**TOKEN, "token_type": None})
    assert result.status_code == 200


def test_checked_claims_are_a_plain_dict() -> None:
    from karu.auth.social._authlib import check_claims

    token = jwt.decode(_signed("n"), SIGNING_KEY)
    claims = check_claims(
        token,
        issuers=GoogleProvider.issuers,
        client_id="client-1",
        nonce="n",
        access_token="tok",
        now=time.time(),
    )
    assert type(claims) is dict


@pytest.mark.parametrize("emails", [_refuse_connection, httpx2.Response(200, text="<html>")])
async def test_github_login_with_a_public_email_survives_a_failed_email_page(emails: Reply) -> None:
    result = await _login(
        GitHubProvider, profile={"id": 1, "email": "public@b.test"}, emails=emails
    )
    assert result.json()["email"] == "public@b.test"
    assert result.json()["email_verified"] is None
