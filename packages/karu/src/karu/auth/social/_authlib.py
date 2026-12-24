"""The parts of a social login that Authlib and joserfc do; import only with ``karu[social]``."""

from __future__ import annotations

import contextlib
from collections.abc import Mapping, Sequence
from typing import Any

import httpx2
from authlib.integrations.httpx_client import AsyncOAuth2Client, OAuthError
from authlib.oauth2 import OAuth2Client
from authlib.oidc.core import CodeIDToken
from joserfc import jwt
from joserfc.errors import (
    BadSignatureError,
    InvalidKeyCurveError,
    InvalidKeyIdError,
    InvalidKeyTypeError,
    JoseError,
)
from joserfc.jwk import JWKRegistry, Key, KeySet
from joserfc.jws import JWSRegistry

__all__ = [
    "AsyncOAuth2Client",
    "JoseError",
    "OAuthError",
    "SigningKeys",
    "authorization_url",
    "check_claims",
]

# Signed with the provider's private key only. HS256 would accept its public key as a secret.
_ALGORITHMS = ["RS256", "ES256"]
_CLOCK_SKEW = 120
_WRONG_KEY = (BadSignatureError, InvalidKeyCurveError, InvalidKeyIdError, InvalidKeyTypeError)
_KEYS_MAX_AGE = 3600


def authorization_url(
    url: str,
    *,
    client_id: str,
    redirect_uri: str,
    scopes: Sequence[str],
    state: str,
    nonce: str,
    code_verifier: str | None,
) -> str:
    """Return the address on the provider's site where the person logs in."""
    client = OAuth2Client(
        None,
        client_id=client_id,
        redirect_uri=redirect_uri,
        scope=" ".join(scopes) or None,
        code_challenge_method="S256" if code_verifier else None,
    )
    return client.create_authorization_url(
        url, state=state, code_verifier=code_verifier, nonce=nonce
    )[0]


class SigningKeys:
    """The keys a provider signs id_tokens with, kept for an hour or until one doesn't fit."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._keys: KeySet | None = None
        self._fetched_at = 0.0

    async def decode(self, client: httpx2.AsyncClient, id_token: str, now: float) -> jwt.Token:
        """Return the token if one of the provider's keys signed it."""
        # The age limit drops a key that the provider has withdrawn.
        if self._keys is not None and now - self._fetched_at < _KEYS_MAX_AGE:
            try:
                return self._decode(id_token, self._keys)
            except _WRONG_KEY:
                pass  # Providers replace their keys every few weeks, not all under a new id.
        self._keys, self._fetched_at = await self._fetch(client), now
        return self._decode(id_token, self._keys)

    @staticmethod
    def _decode(id_token: str, keys: KeySet) -> jwt.Token:
        registry = JWSRegistry(algorithms=_ALGORITHMS, strict_check_header=False)
        return jwt.decode(id_token, keys, registry=registry)

    async def _fetch(self, client: httpx2.AsyncClient) -> KeySet:
        # These are public, so the person's access token stays out of the request.
        resp = await client.get(self._url, auth=None)
        resp.raise_for_status()
        # Leave out keys that can't have signed the token or that joserfc can't read: one of them
        # would fail the whole set, or be picked instead of the right key.
        usable: list[Key] = []
        for key in resp.json()["keys"]:
            with contextlib.suppress(JoseError, KeyError, TypeError, ValueError):
                if key["kty"] == "RSA" or (key["kty"] == "EC" and key["crv"] == "P-256"):
                    usable.append(JWKRegistry.import_key(key))
        if not usable:
            raise ValueError("The provider has no usable signing key.")
        return KeySet(usable)


def check_claims(
    token: jwt.Token,
    *,
    issuers: Sequence[str],
    client_id: str,
    nonce: str,
    access_token: str,
    now: float,
) -> dict[str, Any]:
    """Return the claims if the provider made the token for this app and this login."""

    def _known_issuer(claims: Mapping[str, Any], issuer: Any) -> bool:
        tenant = str(claims.get("tid", ""))
        return issuer in [known.replace("{tenantid}", tenant) for known in issuers]

    claims = CodeIDToken(
        token.claims,
        token.header,
        {"iss": {"validate": _known_issuer}},
        {"client_id": client_id, "nonce": nonce, "access_token": access_token},
    )
    claims.validate(now=int(now), leeway=_CLOCK_SKEW)
    return dict(claims)
