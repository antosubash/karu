"""Queued jobs: signed webhook delivery with retry/backoff and per-attempt bookkeeping."""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any

from karu import date, log, model
from karu.httpclient import HttpConnectionError
from karu.queue import JobFailed, job
from pulse.alerts import load_rule
from pulse.models import Alert, Delivery, WebhookEndpoint
from pulse.runtime import current_app
from pulse.settings import PulseSettings

__all__ = ["DeliverWebhook", "WebhookRejectedError", "mark_delivery_failed", "sign_body"]


class WebhookRejectedError(RuntimeError):
    """Raised on a non-2xx webhook response so the queue retries with backoff."""


def sign_body(secret: str, body: bytes) -> str:
    """HMAC-SHA256 signature in the ``sha256=<hex>`` format subscribers verify."""
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


@job(queue="webhooks", tries=4, backoff=(0.5, 1.0, 2.0), timeout=20.0)
@dataclass(slots=True)
class DeliverWebhook:
    """POST one alert to one subscriber; non-2xx or transport errors are retried."""

    delivery_id: int

    async def handle(self) -> None:
        app = current_app()
        settings = app.services_of(PulseSettings)
        delivery = await model.find(Delivery, self.delivery_id)
        if delivery is None or delivery.status == "delivered":
            return
        endpoint = await model.find(WebhookEndpoint, delivery.endpoint_id)
        alert = await model.find(Alert, delivery.alert_id)
        if endpoint is None or alert is None or not endpoint.active:
            await model.update(delivery, {"status": "failed", "last_error": "endpoint gone"})
            return
        rule = await load_rule(alert.rule_id)
        attempt = delivery.attempts + 1
        log.with_(delivery_id=delivery.id, attempt=attempt, endpoint=endpoint.name)
        payload: dict[str, Any] = {
            "alert_id": alert.id,
            "rule": rule.name if rule else None,
            "metric": rule.metric if rule else None,
            "value": alert.value,
            "fired_at": alert.fired_at.isoformat(),
        }
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "X-Pulse-Signature": sign_body(endpoint.secret, body),
            "X-Pulse-Delivery": str(delivery.id),
            "X-Pulse-Attempt": str(attempt),
        }
        client = app.http.timeout(settings.webhook_timeout).connect_timeout(1.0)
        try:
            resp = await client.post(endpoint.url, content=body, headers=headers)
        except HttpConnectionError as exc:
            await model.update(delivery, {"attempts": attempt, "last_error": str(exc)[:290]})
            log.warning("webhook.transport_error", error=str(exc))
            raise
        if resp.failed:
            await model.update(
                delivery,
                {
                    "attempts": attempt,
                    "last_status": resp.status,
                    "last_error": f"HTTP {resp.status}",
                },
            )
            log.warning("webhook.rejected", status=resp.status)
            raise WebhookRejectedError(f"webhook answered HTTP {resp.status}")
        await model.update(
            delivery,
            {
                "status": "delivered",
                "attempts": attempt,
                "last_status": resp.status,
                "last_error": None,
                "delivered_at": date.now(),
            },
        )
        log.info("webhook.delivered", status=resp.status)


async def mark_delivery_failed(event: JobFailed) -> None:
    """Listener for the framework's ``JobFailed`` event: flag exhausted deliveries."""
    envelope = event.envelope
    if not envelope.job_name.endswith("DeliverWebhook"):
        return
    delivery_id = envelope.payload.get("delivery_id")
    if not isinstance(delivery_id, int):
        return
    delivery = await model.find(Delivery, delivery_id)
    if delivery is not None and delivery.status != "delivered":
        await model.update(delivery, {"status": "failed"})
        log.warning("webhook.exhausted", delivery_id=delivery_id)
