"""Inbound webhooks: signed URL (``ValidateSignature``) *and* per-integration body HMAC.

Two independent checks: the temporary signed route proves the URL was issued by this
cluster (APP_KEY) and is not expired; ``X-Relay-Signature`` (HMAC-SHA256 over
``timestamp.body`` with the integration's encrypted-at-rest secret) proves the sender
knows the secret, and the timestamp window blocks replays of old bodies.
"""

from __future__ import annotations

import hmac

from pydantic import BaseModel, Field

from karu import date, model
from karu._internal.json import decode_json
from karu.web import Request, Response, abort, json
from relay.chat import post_message
from relay.jobs import sign_payload
from relay.models import Integration, Room

__all__ = ["REPLAY_WINDOW_SECONDS", "inbound_webhook"]

REPLAY_WINDOW_SECONDS = 300


class InboundEvent(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


async def inbound_webhook(r: Request) -> Response:
    integ = await model.find(Integration, r.path_int("integration"))
    if integ is None:
        return abort(404, "unknown integration")
    raw = await r.body()
    ts = r.headers.get("x-relay-timestamp", "")
    sig = r.headers.get("x-relay-signature", "")
    if not ts.isdigit() or abs(date.now().timestamp() - int(ts)) > REPLAY_WINDOW_SECONDS:
        return abort(401, "stale or missing timestamp")
    expected = sign_payload(integ.secret.value, ts, raw)
    if not hmac.compare_digest(sig, expected):
        return abort(401, "bad signature")
    try:
        event = InboundEvent.model_validate(decode_json(raw))
    except ValueError:
        return abort(422, "invalid payload")
    room = await model.find_or_fail(Room, integ.room_id)
    msg = await post_message(room, event.text, integration=integ)
    return json({"ok": True, "id": msg.id, "seq": msg.seq})
