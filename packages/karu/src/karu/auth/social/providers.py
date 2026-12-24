"""Built-in Google, GitHub, and Microsoft OAuth2 providers and per-App SocialManager."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from karu.auth.social.oauth import (
    OAuthError,
    OAuthProvider,
    SocialUser,
    decode_provider_json,
)

if TYPE_CHECKING:
    from karu.auth.social._authlib import AsyncOAuth2Client

__all__ = ["GitHubProvider", "GoogleProvider", "MicrosoftProvider", "SocialManager"]


class GoogleProvider(OAuthProvider):
    """Google OpenID Connect / OAuth2 provider."""

    name = "google"
    authorize_url = "https://accounts.google.com/o/oauth2/v2/auth"
    token_url = "https://oauth2.googleapis.com/token"  # noqa: S105
    userinfo_url = "https://openidconnect.googleapis.com/v1/userinfo"
    jwks_url = "https://www.googleapis.com/oauth2/v3/certs"
    issuers = ("https://accounts.google.com", "accounts.google.com")
    default_scopes = ("openid", "email", "profile")


class GitHubProvider(OAuthProvider):
    """GitHub OAuth2 provider."""

    name = "github"
    authorize_url = "https://github.com/login/oauth/authorize"
    token_url = "https://github.com/login/oauth/access_token"  # noqa: S105
    userinfo_url = "https://api.github.com/user"
    default_scopes = ("read:user", "user:email")
    emails_url = "https://api.github.com/user/emails"

    async def _fetch_userinfo(self, client: AsyncOAuth2Client) -> dict[str, Any]:
        profile = await super()._fetch_userinfo(client)
        resp = await client.get(self.emails_url, headers={"Accept": "application/json"})
        if resp.status_code != 200:
            return profile
        items = decode_provider_json(resp, "email")
        if not isinstance(items, list):
            return profile
        verified = [
            item
            for item in items
            if isinstance(item, Mapping)
            and item.get("verified") is True
            and isinstance(item.get("email"), str)
        ]
        if not profile.get("email"):
            profile["email"] = next((i["email"] for i in verified if i.get("primary")), None)
        profile["email_verified"] = any(i["email"] == profile["email"] for i in verified)
        return profile

    def _parse_user(self, raw: dict[str, Any], token_data: Mapping[str, Any]) -> SocialUser:
        verified = raw.get("email_verified")
        return self._build_user(
            raw,
            token_data,
            id=raw.get("id"),
            email=raw.get("email"),
            email_verified=verified if isinstance(verified, bool) else None,
            name=raw.get("name") or raw.get("login"),
            avatar=raw.get("avatar_url"),
        )


class MicrosoftProvider(OAuthProvider):
    """Microsoft Entra ID (common tenant) OAuth2 provider.

    Any organization's accounts can log in. ``SocialUser.claims["tid"]`` names the tenant.
    """

    name = "microsoft"
    authorize_url = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
    token_url = "https://login.microsoftonline.com/common/oauth2/v2.0/token"  # noqa: S105
    userinfo_url = "https://graph.microsoft.com/v1.0/me"
    jwks_url = "https://login.microsoftonline.com/common/discovery/v2.0/keys"
    issuers = ("https://login.microsoftonline.com/{tenantid}/v2.0",)
    default_scopes = ("openid", "email", "profile", "User.Read")

    def _parse_user(self, raw: dict[str, Any], token_data: Mapping[str, Any]) -> SocialUser:
        return self._build_user(
            raw,
            token_data,
            id=raw.get("id") or raw.get("sub"),
            email=raw.get("mail") or raw.get("userPrincipalName"),
            email_verified=False,  # A tenant's administrator can enter any address here.
            name=raw.get("displayName"),
        )


class SocialManager:
    """Per-App registry of OAuth2 providers (zero global mutable state)."""

    def __init__(self, providers: Mapping[str, OAuthProvider] | None = None) -> None:
        self._providers: dict[str, OAuthProvider] = {}
        if providers:
            for name, provider in providers.items():
                self.register(name, provider)

    def register(self, name: str, provider: OAuthProvider) -> None:
        if not name:
            raise ValueError("Social provider name must be non-empty.")
        self._providers[name] = provider

    def names(self) -> tuple[str, ...]:
        return tuple(self._providers)

    def driver(self, name: str) -> OAuthProvider:
        provider = self._providers.get(name)
        if provider is None:
            raise OAuthError(f"Unknown social OAuth provider: {name!r}.")
        return provider
