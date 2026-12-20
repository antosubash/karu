"""PublishThumbnail: copy the first frame + a summary to the *public* disk (second chain link)."""

from __future__ import annotations

from dataclasses import dataclass

from karu import date, db, require_app
from karu._internal.json import encode_json_str
from karu.queue import job
from renderfarm.services import events_log

JOB_NAME = "renderfarm.render.publish"


def thumb_key(render_id: int) -> str:
    return f"renders/{render_id}/thumb.txt"


def summary_key(render_id: int) -> str:
    return f"renders/{render_id}/summary.json"


@job(name=JOB_NAME, queue="assemble", tries=3, backoff=(0.2, 1.0), after_commit=False)
@dataclass(slots=True)
class PublishThumbnail:
    render_id: int

    async def handle(self) -> None:
        app = require_app("PublishThumbnail.handle")
        private, public = app.storage.disk("local"), app.storage.disk("public")
        first = await private.get(f"renders/{self.render_id}/frames/0001.txt")
        await public.put(thumb_key(self.render_id), first, content_type="text/plain")
        render = await db.table("renders").where("id", self.render_id).use_writer().first()
        summary = {
            "render_id": self.render_id,
            "status": render["status"] if render else None,
            "checksum": render["checksum"] if render else None,
            "published_at": date.now().isoformat(),
        }
        await public.put(
            summary_key(self.render_id),
            encode_json_str(summary).encode("utf-8"),
            content_type="application/json",
        )
        await events_log.record(self.render_id, "render.published")
