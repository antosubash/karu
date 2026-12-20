"""Scene storage and render orchestration (split → batch of frame jobs)."""

from __future__ import annotations

from collections.abc import Sequence

from karu import db, model, require_app
from karu import str as kstr
from renderfarm.jobs.render_frame import RenderFrame
from renderfarm.models import Render, Scene
from renderfarm.models.render import STATUS_RUNNING
from renderfarm.services import batch_hooks, events_log

CONNECTIONS = ("database", "redis", "memory")  # memory: single-process dev/tests


class RenderService:
    """Registered as an app service (``karu.services_of(RenderService)``)."""

    async def store_scene(
        self,
        *,
        name: str,
        filename: str,
        content: bytes,
        frames: int,
        preview: tuple[str, bytes] | None = None,
    ) -> Scene:
        app = require_app("RenderService.store_scene")
        key = f"scenes/{kstr.ulid()}-{kstr.slug(filename.rsplit('.', 1)[0]) or 'scene'}.scene"
        await app.storage.disk("local").put(key, content, content_type="text/plain")
        preview_key: str | None = None
        if preview is not None:
            preview_name, preview_bytes = preview
            suffix = preview_name.rsplit(".", 1)[-1].lower() if "." in preview_name else "png"
            preview_key = f"scenes/previews/{kstr.ulid()}.{suffix}"
            await app.storage.disk("public").put(preview_key, preview_bytes)
        return await model.create(
            Scene,
            {
                "name": name,
                "path": key,
                "size": len(content),
                "frames": frames,
                "preview_path": preview_key,
            },
        )

    async def start_render(
        self,
        scene: Scene,
        *,
        connection: str = "database",
        poison: Sequence[int] = (),
        flaky: Sequence[int] = (),
    ) -> Render:
        if connection not in CONNECTIONS:
            raise ValueError(f"connection must be one of {CONNECTIONS}")
        app = require_app("RenderService.start_render")
        total = int(scene.frames)
        async with db.transaction():
            render = await model.create(
                Render,
                {
                    "scene_id": scene.id,
                    "status": STATUS_RUNNING,
                    "total_frames": total,
                    "connection": connection,
                },
            )
            await db.table("frames").insert_many(
                [
                    {
                        "render_id": render.id,
                        "number": n,
                        "status": "pending",
                        "runs": 0,
                        "poison": n in poison,
                        "flaky": n in flaky,
                    }
                    for n in range(1, total + 1)
                ]
            )
        batch = await app.queue.dispatch_batch(
            [RenderFrame(render_id=int(render.id or 0), number=n) for n in range(1, total + 1)],
            name=f"render-{render.id}",
            allow_failures=True,
            connection=connection,
            then_fn=batch_hooks.on_then,
            catch_fn=batch_hooks.on_catch,
            finally_fn=batch_hooks.on_finally,
            after_commit=False,
        )
        await db.table("renders").where("id", render.id).update({"batch_id": batch.id})
        await events_log.record(render.id, "render.dispatched", f"{total} frames on {connection}")
        return await model.find_or_fail(Render, int(render.id or 0))
