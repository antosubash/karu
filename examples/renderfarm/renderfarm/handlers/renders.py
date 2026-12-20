"""Render lifecycle endpoints: start, list, inspect, frames, event timeline."""

from __future__ import annotations

from typing import Any, cast

from pydantic import BaseModel, Field

from karu import log, model, on_finish, services_of, task
from karu.validation import Exists, In, field, validate_request
from karu.web import Request, Response, abort
from karu.web import json as json_response
from renderfarm.handlers._present import frame_dict, render_dict
from renderfarm.models import Frame, Render, RenderEvent, Scene
from renderfarm.services import events_log, progress
from renderfarm.services.render_service import CONNECTIONS, RenderService


class RenderForm(BaseModel):
    scene_id: int
    connection: str = "database"
    poison: list[int] = Field(default_factory=list)
    flaky: list[int] = Field(default_factory=list)


async def store(r: Request) -> Response:
    form = await validate_request(
        r,
        RenderForm,
        field("scene_id", Exists("scenes", "id")),
        field("connection", In(CONNECTIONS)),
    )
    scene = await model.find_or_fail(Scene, form.scene_id)
    render = await services_of(RenderService).start_render(
        scene, connection=form.connection, poison=form.poison, flaky=form.flaky
    )
    render_id = int(render.id or 0)

    async def audit() -> None:  # runs after the 202 has been written
        await events_log.record(render_id, "render.accepted", r.request_id)

    async def warm_stats() -> None:  # tracked app background task
        await r.app.cache.increment("renderfarm:stats:started")

    r.after_response(audit)
    r.background(warm_stats)
    on_finish(lambda: log.info("render.request_finished", render_id=render_id))
    return json_response(
        {**render_dict(render), "events": f"/api/renders/{render_id}/events"}, status=202
    )


async def index(r: Request) -> Response:
    status = r.query_params.get("status")
    query = model.query(Render).where_eq_if("status", status).order_by("id", "desc")
    page = await query.paginate(page=int(r.query_params.get("page", "1") or 1), per_page=20)
    body = page.to_dict()
    body["items"] = [render_dict(x) for x in page.items]
    return json_response(body)


async def show(r: Request) -> Response:
    render_id = r.path_int("render")

    # structured concurrency: snapshot + timeline fetched in parallel
    async def load_snapshot() -> dict[str, Any] | None:
        return await progress.snapshot(render_id)

    async def load_events() -> list[RenderEvent]:
        return await model.query(RenderEvent).where("render_id", render_id).order_by("id").get()

    # ty infers ``T | Awaitable[T]`` for task.both() results (FINDINGS.md): cast the tuple.
    snap, events = cast(
        "tuple[dict[str, Any] | None, list[RenderEvent]]",
        await task.both(load_snapshot, load_events),
    )
    if snap is None:
        return abort(404, "Render not found.")
    return json_response(
        {
            **snap,
            "timeline": [{"kind": e.kind, "pid": e.source_pid, "detail": e.detail} for e in events],
        }
    )


async def frames(r: Request) -> Response:
    render_id = r.path_int("render")
    if not await model.query(Render).where("id", render_id).exists():
        return abort(404, "Render not found.")
    rows = await model.query(Frame).where("render_id", render_id).order_by("number").get()
    return json_response({"render_id": render_id, "frames": [frame_dict(f) for f in rows]})
