"""Built-in Google, GitHub, and Microsoft OAuth2 providers and per-App SocialManager."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

from karu.auth.social.oauth import (
    OAuthError,
    OAuthProvider,
    SocialUser,
    decode_provider_json,
)

__all__ = ["GitHubProvider", "GoogleProvider", "MicrosoftProvider", "SocialManager"]


class GoogleProvider(OAuthProvider):
    """Google OpenID Connect / OAuth2 provider."""

    name = "google"
    authorize_url = "https://accounts.google.com/o/oauth2/v2/auth"
    token_url = "https://oauth2.googleapis.com/token"  # noqa: S105
    userinfo_url = "https://openidconnect.googleapis.com/v1/userinfo"
    default_scopes = ("openid", "email", "profile")


class GitHubProvider(OAuthProvider):
    """GitHub OAuth2 provider."""

    name = "github"
    authorize_url = "https://github.com/login/oauth/authorize"
    token_url = "https://github.com/login/oauth/access_token"  # noqa: S105
    userinfo_url = "https://api.github.com/user"
    default_scopes = ("read:user", "user:email")
    emails_url = "https://api.github.com/user/emails"

    async def _fetch_userinfo(self, client: httpx.AsyncClient, access_token: str) -> dict[str, Any]:
        profile = await super()._fetch_userinfo(client, access_token)
        if not profile.get("email"):
            resp = await client.get(
                self.emails_url,
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            )
            if resp.status_code == 200:
                items = decode_provider_json(resp, "email")
                if isinstance(items, list):
                    primary_verified = next(
                        (
                            item
                            for item in items
                            if isinstance(item, Mapping)
                            and item.get("primary")
                            and item.get("verified") is True
                        ),
                        None,
                    )
                    if primary_verified and isinstance(primary_verified.get("email"), str):
                        profile["email"] = primary_verified["email"]
                        profile["email_verified"] = True
                    else:
                        profile["email_verified"] = False
        return profile

    def _parse_user(self, raw: dict[str, Any], token_data: Mapping[str, Any]) -> SocialUser:
        return SocialUser(
            id=str(raw.get("id") or ""),
            email=raw.get("email") if isinstance(raw.get("email"), str) else None,
            email_verified=(
                raw.get("email_verified") if isinstance(raw.get("email_verified"), bool) else None
            ),
            name=(
                raw.get("name") or raw.get("login")
                if isinstance(raw.get("name") or raw.get("login"), str)
                else None
            ),
            avatar=raw.get("avatar_url") if isinstance(raw.get("avatar_url"), str) else None,
            access_token=str(token_data.get("access_token", "")),
            refresh_token=(
                token_data.get("refresh_token")
                if isinstance(token_data.get("refresh_token"), str)
                else None
            ),
            expires_in=(
                int(token_data["expires_in"])
                if isinstance(token_data.get("expires_in"), int)
                else None
            ),
            raw=raw,
        )


class MicrosoftProvider(OAuthProvider):
    """Microsoft Entra ID (common tenant) OAuth2 provider."""

    name = "microsoft"
    authorize_url = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
    token_url = "https://login.microsoftonline.com/common/oauth2/v2.0/token"  # noqa: S105
    userinfo_url = "https://graph.microsoft.com/v1.0/me"
    default_scopes = ("openid", "email", "profile", "User.Read")

    def _parse_user(self, raw: dict[str, Any], token_data: Mapping[str, Any]) -> SocialUser:
        email = raw.get("mail") or raw.get("userPrincipalName")
        return SocialUser(
            id=str(raw.get("id") or raw.get("sub") or ""),
            email=email if isinstance(email, str) else None,
            name=raw.get("displayName") if isinstance(raw.get("displayName"), str) else None,
            avatar=None,
            access_token=str(token_data.get("access_token", "")),
            refresh_token=(
                token_data.get("refresh_token")
                if isinstance(token_data.get("refresh_token"), str)
                else None
            ),
            expires_in=(
                int(token_data["expires_in"])
                if isinstance(token_data.get("expires_in"), int)
                else None
            ),
            raw=raw,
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
            raise OAuthError("Unknown social OAuth provider: '{name}'.", values={"name": name})
        return provider
