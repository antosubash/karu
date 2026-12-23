"""Slack OAuth v2 authorization URL builder and token exchange helper."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from karu._internal.json import SecretStr
from karu._internal.outbound import outbound_http_client, unwrap_secret, validate_https_url
from karu.httpclient.client import Client
from karu.httpclient.errors import HttpClientError, HttpConnectionError
from karu.slack.types import SlackError

__all__ = [
    "SlackOAuthInstall",
    "authorize_url",
    "install",
]

_DEFAULT_AUTHORIZE_URL = "https://slack.com/oauth/v2/authorize"
_DEFAULT_ACCESS_URL = "https://slack.com/api/oauth.v2.access"


@dataclass(frozen=True, slots=True)
class SlackOAuthInstall:
    """Result of exchanging a Slack OAuth v2 authorization code for a bot token."""

    access_token: SecretStr
    team_id: str
    team_name: str
    bot_user_id: str
    scope: str
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)


def _normalize_scopes(scopes: Sequence[str], *, label: str) -> str:
    if isinstance(scopes, (str, bytes, bytearray)):
        raise TypeError(
            f"{label} must be a sequence of scope strings, not {type(scopes).__name__}."
        )
    cleaned = [s.strip() for s in scopes if isinstance(s, str) and s.strip()]
    if not cleaned:
        raise ValueError(f"{label} must contain at least one non-empty scope.")
    return ",".join(cleaned)


def authorize_url(
    client_id: str,
    *,
    scopes: Sequence[str],
    redirect_uri: str,
    state: str,
    user_scopes: Sequence[str] | None = None,
    base_url: str = _DEFAULT_AUTHORIZE_URL,
) -> str:
    """Build a Slack OAuth v2 authorization URL with URL-encoded query parameters."""
    cid = client_id.strip()
    if not cid:
        raise ValueError("authorize_url() requires a non-empty client_id.")
    ruri = redirect_uri.strip()
    if not ruri:
        raise ValueError("authorize_url() requires a non-empty redirect_uri.")
    st = state.strip()
    if not st:
        raise ValueError("authorize_url() requires a non-empty state.")

    endpoint = validate_https_url(base_url, label="slack.authorize_url")
    params: dict[str, str] = {
        "client_id": cid,
        "scope": _normalize_scopes(scopes, label="scopes"),
        "redirect_uri": ruri,
        "state": st,
    }
    if user_scopes is not None:
        if isinstance(user_scopes, (str, bytes, bytearray)):
            raise TypeError(
                "user_scopes must be a sequence of scope strings, "
                f"not {type(user_scopes).__name__}."
            )
        if len(user_scopes) > 0:
            params["user_scope"] = _normalize_scopes(user_scopes, label="user_scopes")
    return f"{endpoint}?{urlencode(params)}"


async def install(
    client_id: str,
    client_secret: str | SecretStr,
    code: str,
    *,
    redirect_uri: str | None = None,
    http_client: Client | None = None,
    endpoint_url: str = _DEFAULT_ACCESS_URL,
    timeout: float = 15.0,
    allow_http_for_testing: bool = False,
) -> SlackOAuthInstall:
    """Exchange a Slack OAuth v2 ``code`` at ``oauth.v2.access`` for a bot token."""
    cid = client_id.strip()
    secret = unwrap_secret(client_secret).strip()
    auth_code = code.strip()
    if not cid:
        raise ValueError("install() requires a non-empty client_id.")
    if not secret:
        raise ValueError("install() requires a non-empty client_secret.")
    if not auth_code:
        raise ValueError("install() requires a non-empty code.")

    endpoint = validate_https_url(
        endpoint_url, label="slack.install", allow_http=allow_http_for_testing
    )
    form_data: dict[str, str] = {
        "client_id": cid,
        "client_secret": secret,
        "code": auth_code,
    }
    if redirect_uri is not None and redirect_uri.strip():
        form_data["redirect_uri"] = redirect_uri.strip()

    async with outbound_http_client(http_client, timeout=timeout) as base_client:
        try:
            response = await base_client.as_form().accept_json().post(endpoint, data=form_data)
        except (HttpClientError, HttpConnectionError) as exc:
            raise SlackError(f"Slack OAuth install request failed: {exc}") from exc

    if response.status < 200 or response.status >= 300:
        raise SlackError(f"Slack OAuth install failed with HTTP {response.status}.")

    try:
        raw_data = response.json() if response.body.strip() else {}
    except ValueError as exc:
        raise SlackError("Slack OAuth install returned invalid JSON.") from exc
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
    if data.get("ok") is not True:
        err = str(data.get("error") or "unknown_error")
        raise SlackError(f"Slack OAuth install returned error: {err}")

    token = str(data.get("access_token") or "").strip()
    if not token:
        raise SlackError("Slack OAuth install response is missing access_token.")

    raw_team = data.get("team")
    team: Mapping[str, Any] = raw_team if isinstance(raw_team, Mapping) else {}
    return SlackOAuthInstall(
        access_token=SecretStr(token),
        team_id=str(team.get("id") or ""),
        team_name=str(team.get("name") or ""),
        bot_user_id=str(data.get("bot_user_id") or ""),
        scope=str(data.get("scope") or ""),
        raw=data,
    )
