"""OAuth2 social authentication providers and per-App SocialManager."""

from karu._internal.json import SecretStr
from karu.auth.social.oauth import (
    PENDING_LOGIN_SESSION_KEY,
    OAuthConfig,
    OAuthError,
    OAuthProvider,
    SocialUser,
    validate_oauth_url,
)
from karu.auth.social.providers import (
    GitHubProvider,
    GoogleProvider,
    MicrosoftProvider,
    OIDCDiscovery,
    OIDCProvider,
    SocialManager,
)

__all__ = [
    "PENDING_LOGIN_SESSION_KEY",
    "GitHubProvider",
    "GoogleProvider",
    "MicrosoftProvider",
    "OAuthConfig",
    "OAuthError",
    "OAuthProvider",
    "OIDCDiscovery",
    "OIDCProvider",
    "SecretStr",
    "SocialManager",
    "SocialUser",
    "validate_oauth_url",
]
