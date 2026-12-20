"""Signed links, signed route download (HTTP Range) and storage helpers."""

from __future__ import annotations

from datetime import timedelta

from karu import model
from karu.storage import disk_download
from karu.web import Request, Response, abort
from karu.web import json as json_response
from renderfarm.jobs.assemble import output_key
from renderfarm.jobs.publish import summary_key, thumb_key
from renderfarm.models import Render
from renderfarm.models.render import STATUS_DONE

LINK_TTL = timedelta(minutes=10)


async def links(r: Request) -> Response:
    render = await model.query(Render).where("id", r.path_int("render")).first()
    if render is None:
        return abort(404, "Render not found.")
    if render.status != STATUS_DONE:
        return abort(409, "Render is not finished yet.")
    app = r.app
    private = app.storage.disk("local")
    key = output_key(int(render.id or 0))
    return json_response(
        {
            "render_id": render.id,
            "storage_signed_url": private.temporary_url(key, LINK_TTL, filename="render.txt").url,
            "route_signed_url": app.urls.temporary_signed_route(
                "renders.download", LINK_TTL, render=render.id
            ),
            "thumbnail_url": app.storage.disk("public").url(thumb_key(int(render.id or 0))),
            "summary_url": app.storage.disk("public").url(summary_key(int(render.id or 0))),
        }
    )


async def download(r: Request) -> Response:
    """Behind ``ValidateSignature``; streams with Range / ETag support."""
    render = await model.query(Render).where("id", r.path_int("render")).first()
    if render is None or render.output_path is None:
        return abort(404, "No output for this render.")
    return await disk_download(
        r.app.storage.disk("local"), render.output_path, f"render-{render.id}.txt", request=r
    )
