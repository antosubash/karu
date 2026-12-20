"""AssembleRender: stitch finished frames into the render output (unique + non-overlapping)."""

from __future__ import annotations

from dataclasses import dataclass

from karu import date, db, log, model, process, require_app, task
from karu import event as events
from karu.queue import WithoutOverlapping, job
from karu.storage import LocalDisk
from renderfarm.events import RenderCompleted
from renderfarm.models import Frame
from renderfarm.models.frame import FRAME_DONE
from renderfarm.models.render import STATUS_DONE
from renderfarm.pixels import sha256_hex
from renderfarm.services import events_log

JOB_NAME = "renderfarm.render.assemble"

_NO_OVERLAP = WithoutOverlapping(
    lambda job_, _env: f"assemble:{job_.render_id}", expires_after=120.0, release_delay=0.3
)


def output_key(render_id: int) -> str:
    return f"renders/{render_id}/output.txt"


@job(
    name=JOB_NAME,
    queue="assemble",
    tries=2,
    backoff=(0.5,),
    timeout=60.0,
    unique=True,
    unique_for=120.0,
    middleware=(_NO_OVERLAP,),
    after_commit=False,
)
@dataclass(slots=True)
class AssembleRender:
    render_id: int

    def unique_id(self) -> str:
        return f"assemble:{self.render_id}"

    async def handle(self) -> None:
        app = require_app("AssembleRender.handle")
        disk = app.storage.disk("local")
        rows = await (
            model.query(Frame)
            .where("render_id", self.render_id)
            .where("status", FRAME_DONE)
            .order_by("number")
            .get()
        )
        total = await db.table("renders").where("id", self.render_id).value("total_frames")
        if len(rows) != int(total or 0) or not rows:
            raise RuntimeError(f"render {self.render_id}: {len(rows)}/{total} frames ready")

        async def read(frame: Frame) -> str:
            return (await disk.get(str(frame.path))).decode("utf-8")

        # task.map: bounded structured concurrency; results keep frame order.
        parts = await task.map(rows, read, concurrency=8)
        if isinstance(disk, LocalDisk):
            await self._verify_with_pool(disk, rows)
        output = "".join(parts)
        key = output_key(self.render_id)
        await disk.put(key, output.encode("utf-8"), content_type="text/plain")
        checksum = sha256_hex(output)
        await (
            db.table("renders")
            .where("id", self.render_id)
            .update(
                {
                    "status": STATUS_DONE,
                    "output_path": key,
                    "checksum": checksum,
                    "finished_at": date.now(),
                }
            )
        )
        await events_log.record(self.render_id, "render.assembled", checksum)
        log.info("render.assembled", render_id=self.render_id, frames=len(rows))
        await events.dispatch(
            RenderCompleted(render_id=self.render_id, checksum=checksum, frames=len(rows))
        )

    async def _verify_with_pool(self, disk: LocalDisk, rows: list[Frame]) -> None:
        """``process.pool``: hash every frame file concurrently in child processes."""
        specs = {str(f.number): ["sha256sum", str(disk.path(str(f.path)))] for f in rows}
        results = await process.pool(specs)  # type: ignore[arg-type]
        results.ensure_successful()
        for frame in rows:
            digest = results[str(frame.number)].stdout.split()[0]
            if digest != frame.checksum:
                raise RuntimeError(f"frame {frame.number} on disk does not match its checksum")
