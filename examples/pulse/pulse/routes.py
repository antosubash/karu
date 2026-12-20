"""API route table (everything lives under ``/api``; the stack is stateless JSON)."""

from __future__ import annotations

from karu.middleware import ValidateSignature
from karu.routing import Router
from karu.web import Request, Response
from karu.web import json as json_response
from pulse.handlers import admin, ingest, metrics, stream
from pulse.middleware import AdminAuth, KeyThrottle, RequestLogging, api_key_auth


async def ping(r: Request) -> Response:
    return json_response({"pong": True, "service": "pulse"})


def api(router: Router) -> None:
    router.get("/ping", ping).name("api.ping")

    # Shareable dashboard links: authorised purely by the URL signature + expiry.
    public = (RequestLogging(), ValidateSignature())
    router.middleware(*public).group(_public_routes)

    keyed = (RequestLogging(), api_key_auth, KeyThrottle())
    router.middleware(*keyed).group(_keyed_routes)

    router.prefix("/admin").middleware(RequestLogging(), AdminAuth()).group(_admin_routes)


def _public_routes(r: Router) -> None:
    r.get("/stream", stream.stream).name("api.stream.all")
    r.get("/stream/{metric}", stream.stream).name("api.stream.metric")


def _keyed_routes(r: Router) -> None:
    r.get("/me", admin.me).name("api.me")
    r.post("/ingest", ingest.ingest).name("api.ingest")
    r.get("/summary", metrics.summary).name("api.summary")
    r.get("/metrics", metrics.metrics).name("api.metrics")
    r.get("/rollups", metrics.rollups).name("api.rollups")
    r.get("/events", metrics.events).name("api.events")
    r.get("/events/export", metrics.export_events).name("api.events.export")
    r.post("/share", stream.share).name("api.share")
    r.get("/alerts", admin.alerts).name("api.alerts")
    r.get("/deliveries", admin.deliveries).name("api.deliveries")
    r.get("/rules", admin.list_rules).name("api.rules.index")
    r.post("/rules", admin.create_rule).name("api.rules.store")
    r.patch("/rules/{rule}", admin.patch_rule).name("api.rules.update")
    r.get("/webhooks", admin.list_webhooks).name("api.webhooks.index")
    r.post("/webhooks", admin.create_webhook).name("api.webhooks.store")


def _admin_routes(r: Router) -> None:
    r.get("/keys", admin.list_keys).name("api.admin.keys.index")
    r.post("/keys", admin.create_key).name("api.admin.keys.store")
    r.delete("/keys/{key}", admin.revoke_key).name("api.admin.keys.destroy")
    r.get("/stats", admin.stats).name("api.admin.stats")
