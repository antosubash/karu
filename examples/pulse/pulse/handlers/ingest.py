"""High-throughput metric ingest."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from karu import date, db, log, model
from karu import str as kstr
from karu.auth import user as auth_user
from karu.event import dispatch
from karu.lottery import Lottery
from karu.web import PayloadTooLargeError, Request, Response
from karu.web import json as json_response
from pulse.domain import EventsIngested
from pulse.models import ApiKey, EventSample
from pulse.rollups import minute_floor
from pulse.schemas import EventIn, IngestRequest
from pulse.settings import PulseSettings

__all__ = ["ingest", "prune_old_events", "sample_lottery"]

FUTURE_SKEW_MINUTES = 5


def sample_lottery(settings: PulseSettings) -> Lottery:
    """Raw-event sampling odds (``PULSE_SAMPLE_ODDS=1/20``); fixable in tests via ``fix()``."""
    return Lottery(settings.sample_chances, settings.sample_out_of)


async def prune_old_events() -> None:
    """Retention sweep triggered by a 1-in-N lottery draw after ingest responses."""
    from pulse.runtime import current_app

    settings = current_app().services_of(PulseSettings)
    cutoff = date.add_days(date.now(), -settings.retention_days)
    removed = await db.table("events").where("ts", "<", cutoff).delete()
    log.info("events.pruned", removed=removed)


def _row(key_id: int, ev: EventIn, now: datetime) -> dict[str, Any] | str:
    ts = ev.ts or now
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=now.tzinfo)
    if ts > date.add_minutes(now, FUTURE_SKEW_MINUTES):
        return "timestamp is in the future"
    uid = f"{key_id}:{ev.event_id}" if ev.event_id else f"{key_id}:{kstr.uuid7()}"
    tags = dict(ev.tags or {})
    if ev.unit:
        tags["unit"] = ev.unit
    return {
        "api_key_id": key_id,
        "event_uid": uid,
        "metric": ev.metric,
        "value": ev.value,
        "tags": db.JSON(tags) if tags else None,  # raw table writes need an explicit wrapper
        "ts": ts,
        "bucket": minute_floor(ts),
        "created_at": now,
    }


async def ingest(r: Request) -> Response:
    key = auth_user(ApiKey)
    if key is None or key.id is None:
        raise RuntimeError("ingest route mounted without API key auth")
    settings = r.app.services_of(PulseSettings)
    body = await r.validate(IngestRequest)
    if len(body.events) > settings.max_batch:
        raise PayloadTooLargeError(f"A batch may contain at most {settings.max_batch} events.")

    now = date.now()
    rows: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for index, ev in enumerate(body.events):
        built = _row(key.id, ev, now)
        if isinstance(built, str):
            rejected.append({"index": index, "reason": built})
        else:
            rows.append(built)

    inserted = 0
    if rows:
        # ON CONFLICT (event_uid) DO NOTHING: a client ``event_id`` makes retries idempotent.
        # ``rowcount`` is -1 for multi-row INSERT on Postgres, so count RETURNING rows instead.
        result = await db.table("events").upsert(rows, ["event_uid"], [], returning=["event_uid"])
        inserted = len(result.rows)
    duplicates = len(rows) - inserted

    if inserted:
        await dispatch(
            EventsIngested(
                api_key_id=key.id,
                accepted=inserted,
                duplicates=duplicates,
                metrics=tuple(sorted({row["metric"] for row in rows})),
            )
        )
        if sample_lottery(settings).choose():
            await model.create(
                EventSample,
                {
                    "api_key_id": key.id,
                    "metric": rows[0]["metric"],
                    "payload": body.model_dump(mode="json"),
                },
            )
        if Lottery(settings.prune_chances, settings.prune_out_of).choose():
            r.after_response(prune_old_events)

    log.info("ingest.accepted", accepted=inserted, duplicates=duplicates, rejected=len(rejected))
    return json_response(
        {"accepted": inserted, "duplicates": duplicates, "rejected": rejected}, status=202
    )
