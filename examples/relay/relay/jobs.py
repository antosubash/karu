"""Queued jobs: signed outbound webhook delivery (Redis queue + ``karu.httpclient``)."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from typing import Any

from karu import date, model, require_app
from karu._internal.json import encode_json
from karu.queue import job
from relay.models import Webhook

__all__ = ["DeliverWebhook", "WebhookDeliveryError", "sign_payload"]


class WebhookDeliveryError(RuntimeError):
    """Raised on non-2xx so the worker retries with backoff (then ``failed_jobs``)."""


def sign_payload(secret: str, timestamp: str, body: bytes) -> str:
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


@job(queue="webhooks", tries=5, backoff=(1.0, 2.0, 5.0), timeout=15.0, after_commit=False)
@dataclass
class DeliverWebhook:
    webhook_id: int
    event: str
    payload: dict[str, Any] = field(default_factory=dict)

    async def handle(self) -> None:
        app = require_app("relay.DeliverWebhook")
        hook = await model.find(Webhook, self.webhook_id)
        if hook is None or not hook.active:
            return
        body = encode_json({"event": self.event, "data": self.payload})
        ts = str(int(date.now().timestamp()))
        resp = await app.http.timeout(5.0).post(
            hook.url,
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Relay-Event": self.event,
                "X-Relay-Timestamp": ts,
                "X-Relay-Signature": sign_payload(hook.secret.value, ts, body),
            },
        )
        if not resp.successful:
            raise WebhookDeliveryError(f"webhook {hook.id} -> HTTP {resp.status}")
