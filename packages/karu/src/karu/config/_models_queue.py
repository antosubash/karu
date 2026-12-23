"""Queue configuration dataclass and its env loader (QUEUE_*)."""

from __future__ import annotations

from dataclasses import dataclass, field

from karu._internal.json import SecretStr
from karu.config.env import Env

__all__ = ["QueueConfig", "queue_from_env"]


@dataclass(frozen=True, slots=True)
class QueueConfig:
    driver: str = "sync"
    default_queue: str = "default"
    retry_after: float = 90.0
    timeout: float = 60.0
    prefix: str = "karu_q:"
    sqs_queue_url: str = ""
    sqs_queue_prefix: str = ""
    sqs_endpoint: str = ""
    sqs_region: str = "us-east-1"
    sqs_access_key_id: str = ""
    sqs_secret_access_key: SecretStr = field(default_factory=lambda: SecretStr(""))
    sqs_session_token: SecretStr = field(default_factory=lambda: SecretStr(""))
    sqs_wait_time_seconds: int = 0
    sqs_visibility_timeout: int = 30


def _secret_with_fallback(env: Env, primary: str, fallback: str) -> SecretStr:
    if env.string(primary, "").strip():
        return env.secret(primary, "")
    return env.secret(fallback, "")


def queue_from_env(env: Env, base: QueueConfig) -> QueueConfig:
    """Read QUEUE_* and SQS_* / AWS_* queue settings (validated at App boot)."""
    return QueueConfig(
        driver=env.string("QUEUE_DRIVER", base.driver),
        default_queue=env.string("QUEUE_DEFAULT", base.default_queue),
        retry_after=env.duration("QUEUE_RETRY_AFTER", base.retry_after),
        timeout=env.duration("QUEUE_TIMEOUT", base.timeout),
        prefix=env.string("QUEUE_PREFIX", base.prefix),
        sqs_queue_url=env.string("SQS_QUEUE_URL", base.sqs_queue_url),
        sqs_queue_prefix=env.string("SQS_QUEUE_PREFIX", base.sqs_queue_prefix),
        sqs_endpoint=env.string("SQS_ENDPOINT", env.string("AWS_SQS_ENDPOINT", base.sqs_endpoint)),
        sqs_region=env.string(
            "SQS_REGION",
            env.string("AWS_SQS_REGION", env.string("AWS_REGION", base.sqs_region)),
        ),
        sqs_access_key_id=env.string(
            "SQS_ACCESS_KEY_ID",
            env.string("AWS_ACCESS_KEY_ID", base.sqs_access_key_id),
        ),
        sqs_secret_access_key=_secret_with_fallback(
            env, "SQS_SECRET_ACCESS_KEY", "AWS_SECRET_ACCESS_KEY"
        ),
        sqs_session_token=_secret_with_fallback(env, "SQS_SESSION_TOKEN", "AWS_SESSION_TOKEN"),
        sqs_wait_time_seconds=env.int_("SQS_WAIT_TIME_SECONDS", base.sqs_wait_time_seconds),
        sqs_visibility_timeout=env.int_("SQS_VISIBILITY_TIMEOUT", base.sqs_visibility_timeout),
    )
