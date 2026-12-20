"""Admin + management APIs: keys, rules, webhooks, alert history and runtime stats."""

from __future__ import annotations

from typing import Any

from karu import log, model
from karu.auth import user as auth_user
from karu.web import NotFoundError, Request, Response, abort, created, no_content
from karu.web import json as json_response
from pulse.keys import cache_key, issue_key
from pulse.models import Alert, AlertRule, ApiKey, Delivery, WebhookEndpoint
from pulse.runtime import current_app
from pulse.schemas import KeyCreate, RuleCreate, RulePatch, WebhookCreate
from pulse.telemetry import RoutingStats

__all__ = [
    "alerts",
    "create_key",
    "create_rule",
    "create_webhook",
    "deliveries",
    "list_keys",
    "list_rules",
    "list_webhooks",
    "me",
    "patch_rule",
    "revoke_key",
    "stats",
]


async def create_key(r: Request) -> Response:
    body = await r.validate(KeyCreate)
    row, plain = await issue_key(body.name, body.rate_limit)
    # Read-after-write inside the same request: sticky writes pin this read to the primary.
    fresh = await model.find(ApiKey, row.id)
    log.info("key.issued", key_id=row.id, name=body.name)
    return created({"data": fresh, "key": plain})


async def list_keys(r: Request) -> Response:
    return json_response({"data": await model.query(ApiKey).order_by("id", "asc").get()})


async def revoke_key(r: Request) -> Response:
    key = await model.find(ApiKey, r.path_int("key"))
    if key is None:
        raise NotFoundError("API key not found.")
    await model.update(key, {"active": False})
    await current_app().cache.forget(cache_key(key.key_hash))
    return no_content()


async def create_rule(r: Request) -> Response:
    body = await r.validate(RuleCreate)
    rule = await model.create(AlertRule, body.model_dump())
    return created({"data": rule})


async def list_rules(r: Request) -> Response:
    return json_response({"data": await model.query(AlertRule).order_by("id", "asc").get()})


async def patch_rule(r: Request) -> Response:
    rule = await model.find(AlertRule, r.path_int("rule"))
    if rule is None:
        raise NotFoundError("Rule not found.")
    body = await r.validate(RulePatch)
    changes: dict[str, Any] = {}
    for field in ("name", "threshold", "active"):
        wrapped = getattr(body, field)
        if wrapped.is_set:  # ``Sometimes``: omitted keys stay untouched
            changes[field] = wrapped.value
    if not changes:
        return abort(422, "Nothing to update.")
    return json_response({"data": await model.update(rule, changes)})


async def create_webhook(r: Request) -> Response:
    body = await r.validate(WebhookCreate)
    endpoint = await model.create(
        WebhookEndpoint, {"name": body.name, "url": str(body.url), "secret": body.secret}
    )
    return created({"data": endpoint})


async def list_webhooks(r: Request) -> Response:
    return json_response({"data": await model.query(WebhookEndpoint).order_by("id", "asc").get()})


async def alerts(r: Request) -> Response:
    page = await model.query(Alert).cursor_paginate(
        direction="desc", cursor=r.query_params.get("cursor") or None, per_page=50
    )
    return json_response(page.to_dict())


async def deliveries(r: Request) -> Response:
    query = model.query(Delivery).order_by("id", "desc").limit(200)
    if status := r.query_params.get("status"):
        query = query.where("status", status)
    return json_response({"data": await query.get()})


async def stats(r: Request) -> Response:
    """Replica routing counters (query listener) + shared-cache usage counters."""
    cache = current_app().cache
    routing = r.app.services_of(RoutingStats)
    return json_response(
        {
            "routing": routing.snapshot(),
            "usage_total": int(await cache.get("usage:total:events", 0)),
            "replicas": len(r.app.db.read_engines),
        }
    )


async def me(r: Request) -> Response:
    key = auth_user(ApiKey)
    if key is None:
        raise NotFoundError("No key bound.")
    return json_response({"id": key.id, "name": key.name, "rate_limit": key.rate_limit})
