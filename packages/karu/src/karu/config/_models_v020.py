"""v0.2.0 typed configuration dataclasses and env loaders."""

from __future__ import annotations

from dataclasses import dataclass, field

from karu._internal.json import SecretStr
from karu.config.env import Env

__all__ = [
    "FeaturesConfig",
    "SMSConfig",
    "SearchConfig",
    "SlackConfig",
    "WorkflowConfig",
    "features_from_env",
    "search_from_env",
    "slack_from_env",
    "sms_from_env",
    "tracing_headers_from_env",
    "workflow_from_env",
]


@dataclass(frozen=True, slots=True)
class FeaturesConfig:
    """Configuration for the feature flags store backend."""

    store: str = "memory"


@dataclass(frozen=True, slots=True)
class SMSConfig:
    """Configuration for outbound SMS delivery drivers."""

    driver: str = "log"
    from_number: str = ""
    twilio_account_sid: str = ""
    twilio_auth_token: SecretStr = field(default_factory=lambda: SecretStr(""))
    vonage_api_key: str = ""
    vonage_api_secret: SecretStr = field(default_factory=lambda: SecretStr(""))


@dataclass(frozen=True, slots=True)
class SlackConfig:
    """Configuration for outbound Slack delivery drivers and webhook verification."""

    driver: str = "log"
    webhook_url: SecretStr = field(default_factory=lambda: SecretStr(""))
    bot_token: SecretStr = field(default_factory=lambda: SecretStr(""))
    default_channel: str = ""
    signing_secret: SecretStr = field(default_factory=lambda: SecretStr(""))


@dataclass(frozen=True, slots=True)
class SearchConfig:
    """Configuration for search engines and optional queued model indexing."""

    driver: str = "null"
    queue: str = ""
    meilisearch_host: str = ""
    meilisearch_key: SecretStr = field(default_factory=lambda: SecretStr(""))
    typesense_host: str = ""
    typesense_key: SecretStr = field(default_factory=lambda: SecretStr(""))
    turbopuffer_api_key: SecretStr = field(default_factory=lambda: SecretStr(""))
    turbopuffer_region: str = "gcp-us-central1"


@dataclass(frozen=True, slots=True)
class WorkflowConfig:
    """Configuration for durable workflow persistence and default queue."""

    store: str = "database"
    queue: str = ""


def features_from_env(env: Env, base: FeaturesConfig) -> FeaturesConfig:
    """Load FeaturesConfig from FEATURE_STORE."""
    return FeaturesConfig(
        store=env.string("FEATURE_STORE", base.store),
    )


def sms_from_env(env: Env, base: SMSConfig) -> SMSConfig:
    """Load SMSConfig from SMS_*, TWILIO_*, and VONAGE_* env vars."""
    return SMSConfig(
        driver=env.string("SMS_DRIVER", base.driver),
        from_number=env.string("SMS_FROM", base.from_number),
        twilio_account_sid=env.string("TWILIO_ACCOUNT_SID", base.twilio_account_sid),
        twilio_auth_token=env.secret("TWILIO_AUTH_TOKEN", ""),
        vonage_api_key=env.string("VONAGE_API_KEY", base.vonage_api_key),
        vonage_api_secret=env.secret("VONAGE_API_SECRET", ""),
    )


def slack_from_env(env: Env, base: SlackConfig) -> SlackConfig:
    """Load SlackConfig from SLACK_* env vars."""
    return SlackConfig(
        driver=env.string("SLACK_DRIVER", base.driver),
        webhook_url=env.secret("SLACK_WEBHOOK_URL", ""),
        bot_token=env.secret("SLACK_BOT_TOKEN", ""),
        default_channel=env.string("SLACK_DEFAULT_CHANNEL", base.default_channel),
        signing_secret=env.secret("SLACK_SIGNING_SECRET", ""),
    )


def search_from_env(env: Env, base: SearchConfig) -> SearchConfig:
    """Load SearchConfig from SEARCH_*, MEILISEARCH_*, TYPESENSE_*, and TURBOPUFFER_* env vars."""
    return SearchConfig(
        driver=env.string("SEARCH_DRIVER", base.driver),
        queue=env.string("SEARCH_QUEUE", base.queue),
        meilisearch_host=env.string("MEILISEARCH_HOST", base.meilisearch_host),
        meilisearch_key=env.secret("MEILISEARCH_KEY", ""),
        typesense_host=env.string("TYPESENSE_HOST", base.typesense_host),
        typesense_key=env.secret("TYPESENSE_KEY", ""),
        turbopuffer_api_key=env.secret("TURBOPUFFER_API_KEY", ""),
        turbopuffer_region=env.string("TURBOPUFFER_REGION", base.turbopuffer_region),
    )


def workflow_from_env(env: Env, base: WorkflowConfig) -> WorkflowConfig:
    """Load WorkflowConfig from WORKFLOW_STORE and WORKFLOW_QUEUE."""
    return WorkflowConfig(
        store=env.string("WORKFLOW_STORE", base.store),
        queue=env.string("WORKFLOW_QUEUE", base.queue),
    )


def tracing_headers_from_env(env: Env) -> dict[str, str]:
    """Parse TRACING_HEADERS (comma-separated ``key=value`` pairs) into a dict."""
    raw = env.string("TRACING_HEADERS", "").strip()
    if not raw:
        return {}
    headers: dict[str, str] = {}
    for idx, entry in enumerate(raw.split(","), start=1):
        part = entry.strip()
        if not part:
            continue
        if "=" not in part:
            env.report(f"Invalid TRACING_HEADERS entry #{idx}: expected 'key=value'.")
            continue
        key, value = part.split("=", 1)
        clean_key = key.strip()
        if not clean_key:
            env.report(f"Invalid TRACING_HEADERS entry #{idx}: header name cannot be empty.")
            continue
        headers[clean_key] = value.strip()
    return headers
