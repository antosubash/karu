"""Model factories (tests and seeders)."""

from __future__ import annotations

from typing import Any

from karu.factory import Factory
from pulse.keys import hash_key
from pulse.models import AlertRule, ApiKey, WebhookEndpoint

__all__ = ["AlertRuleFactory", "ApiKeyFactory", "WebhookEndpointFactory"]


class ApiKeyFactory(Factory[ApiKey]):
    model = ApiKey

    def definition(self, fake: Any) -> dict[str, Any]:
        return {
            "name": fake.company(),
            "key_hash": hash_key(fake.uuid4()),
            "key_prefix": "pk_fake",
            "rate_limit": 600,
            "active": True,
        }


class AlertRuleFactory(Factory[AlertRule]):
    model = AlertRule

    def definition(self, fake: Any) -> dict[str, Any]:
        return {
            "name": fake.sentence(nb_words=3).rstrip("."),
            "metric": "cpu.load",
            "agg": "avg",
            "op": "gt",
            "threshold": 90.0,
            "active": True,
        }


class WebhookEndpointFactory(Factory[WebhookEndpoint]):
    model = WebhookEndpoint

    def definition(self, fake: Any) -> dict[str, Any]:
        return {
            "name": fake.word(),
            "url": "http://127.0.0.1:9/hook",
            "secret": "s3cret-" + fake.pystr(min_chars=10, max_chars=10),
            "active": True,
        }
