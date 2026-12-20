"""Scene upload (multipart + file/image validation) and CRUD."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from karu import model, services_of
from karu.validation import FileRule, ImageRule, field, validate_request
from karu.web import Request, Response, abort, created, no_content
from karu.web import json as json_response
from renderfarm.handlers._present import scene_dict
from renderfarm.models import Scene
from renderfarm.services.render_service import RenderService

MAX_SCENE_BYTES = 64 * 1024
MAX_PREVIEW_BYTES = 512 * 1024


class SceneForm(BaseModel):
    """Multipart form: ``name``, ``frames``, ``scene`` (text file), optional ``preview`` image."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str = Field(min_length=1, max_length=160)
    frames: int = Field(default=10, ge=1, le=500)
    scene: Any
    preview: Any = None


async def store(r: Request) -> Response:
    form = await validate_request(
        r,
        SceneForm,
        field("scene", FileRule(max_bytes=MAX_SCENE_BYTES, extensions=("scene", "txt", "json"))),
        field("preview", ImageRule(max_bytes=MAX_PREVIEW_BYTES)),
    )
    content = await form.scene.read()
    preview = None
    if form.preview is not None and getattr(form.preview, "filename", ""):
        preview = (form.preview.filename, await form.preview.read())
    scene = await services_of(RenderService).store_scene(
        name=form.name,
        filename=form.scene.filename or "scene.scene",
        content=content,
        frames=form.frames,
        preview=preview,
    )
    return created(scene_dict(scene), location=f"/api/scenes/{scene.id}")


async def index(r: Request) -> Response:
    page = int(r.query_params.get("page", "1") or 1)
    paginator = await model.query(Scene).order_by("id", "desc").paginate(page=page, per_page=20)
    body = paginator.to_dict()
    body["items"] = [scene_dict(s) for s in paginator.items]
    return json_response(body)


async def show(r: Request) -> Response:
    scene = await model.query(Scene).where("id", r.path_int("scene")).first()
    if scene is None:
        return abort(404, "Scene not found.")
    await model.load(scene, "renders")
    payload = scene_dict(scene)
    payload["render_ids"] = [x.id for x in scene.renders]
    return json_response(payload)


async def destroy(r: Request) -> Response:
    scene = await model.query(Scene).where("id", r.path_int("scene")).first()
    if scene is None:
        return abort(404, "Scene not found.")
    await model.delete(scene)  # soft delete
    return no_content()
