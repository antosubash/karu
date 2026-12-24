"""Social login failures: every one is a 400, consumes the pending login, and leaks nothing."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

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


def _transport(token: Reply, profile: Reply, emails: Reply) -> httpx2.MockTransport:
    def _handle(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            reply = token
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

    transport = _transport(_token if id_token else token, profile, emails)
    provider = provider_cls(CONFIG, transport=transport, **options)

    async def _start(request: Request) -> Response:
        return provider.redirect(request)

    async def _callback(request: Request) -> Response:
        user = await provider.user(request)
        return json_response(
            {"id": user.id, "email": user.email, "email_verified": user.email_verified}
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
        ({"token": httpx2.Response(401, json={"error": "invalid_client"})}, "status 401"),
        ({"token": httpx2.Response(302, headers={"location": "https://evil.test"})}, "status 302"),
        (
            {"token": httpx2.Response(200, text="<html>maintenance</html>")},
            "token endpoint returned",
        ),
        ({"token": httpx2.Response(200, json=["tok"])}, "non-object payload"),
        ({"token": {"error": "bad_verification_code"}}, "missing access_token"),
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
    assert result.json() == {"id": "p-1", "email": expected[0], "email_verified": expected[1]}


async def test_github_email_page_that_is_not_json() -> None:
    result = await _login(GitHubProvider, emails=httpx2.Response(200, text="<html>"))
    assert result.status_code == 400


# --- id_token checks ---


def _jwt(claims: Any) -> str:
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"e30.{body}.c2ln"


def _claims(login_nonce: str, **changes: Any) -> dict[str, Any]:
    claims = {"aud": "client-1", "exp": 4102444800, "nonce": login_nonce, **changes}
    return {k: v for k, v in claims.items() if v is not ...}


@pytest.mark.parametrize("aud", ["client-1", ["other", "client-1"]])
async def test_valid_id_token(aud: Any) -> None:
    result = await _login(
        id_token=lambda nonce: _jwt(_claims(nonce, aud=aud)), allow_unverified_id_token=True
    )
    assert result.status_code == 200


@pytest.mark.parametrize(
    ("build", "message"),
    [
        (lambda _: 5, "invalid id_token"),
        (lambda _: "only.two", "Malformed"),
        (lambda _: "e30.!!!.c2ln", "Failed to decode"),
        (lambda _: _jwt([1]), "must be a JSON object"),
        (lambda n: _jwt(_claims(n, exp=1)), "expired"),
        (lambda n: _jwt(_claims(n, exp=True)), "expired"),
        (lambda n: _jwt(_claims(n, exp=...)), "expired"),
        (lambda n: _jwt(_claims(n, aud="other")), "audience mismatch"),
        (lambda n: _jwt(_claims(n, aud=["other", 7])), "audience mismatch"),
        (lambda n: _jwt(_claims(n, nonce=...)), "missing nonce"),
        (lambda n: _jwt(_claims(n, nonce=f"{n}x")), "nonce mismatch"),
    ],
)
async def test_bad_id_tokens(build: Callable[[str], Any], message: str) -> None:
    result = await _login(id_token=build, allow_unverified_id_token=True)
    assert result.status_code == 400
    assert message in result.text


async def test_id_token_verifier() -> None:
    def _broken(_token: str, _cfg: Any) -> Mapping[str, Any]:
        raise RuntimeError("key server is down at 10.0.0.5")

    def _refusing(_token: str, _cfg: Any) -> Mapping[str, Any]:
        raise OAuthError("Not our tenant.")

    async def _decoding(token: str, _cfg: Any) -> Mapping[str, Any]:
        return json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))

    def _build(nonce: str) -> str:
        return _jwt(_claims(nonce))

    ok = await _login(id_token=_build, id_token_verifier=_decoding)
    assert ok.status_code == 200
    for verifier, message in (
        (_broken, "signature verification failed"),
        (_refusing, "Not our tenant."),
        (lambda _t, _c: ["claims"], "non-mapping claims"),
        (None, "requires an id_token_verifier"),
    ):
        result = await _login(id_token=_build, id_token_verifier=verifier)
        assert result.status_code == 400
        assert message in result.text
        assert "10.0.0.5" not in result.text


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


def test_manager_and_missing_config() -> None:
    manager = SocialManager({"google": GoogleProvider()})
    assert manager.names() == ("google",)
    with pytest.raises(OAuthError, match="Unknown social OAuth provider"):
        manager.driver("myspace")
    with pytest.raises(ValueError, match="non-empty"):
        manager.register("", GoogleProvider())
    with pytest.raises(OAuthError, match="no default OAuthConfig"):
        manager.driver("google").redirect(None)  # ty: ignore[invalid-argument-type]
