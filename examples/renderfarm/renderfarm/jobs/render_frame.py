"""RenderFrame: one frame of a render, executed by any ``queue:work`` process."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any

from karu import log, process, require_app
from karu.process import Pipe, Result
from karu.queue import RateLimited, job
from renderfarm.models.frame import FRAME_DONE
from renderfarm.pixels import frame_text, sha256_hex
from renderfarm.services import finalize, frames
from renderfarm.settings import APP_ROOT, Settings

JOB_NAME = "renderfarm.frame.render"

# A (very generous) shared cap so the RateLimited middleware sits on the hot path; the tight
# limit that tests assert on lives on the diagnostics probe job.
FRAME_RATE = RateLimited(lambda _job, _env: "frames", max_attempts=100_000, decay_seconds=60.0)


class PoisonedFrameError(RuntimeError):
    """Raised for frames flagged ``poison``: they never succeed until the flag is cleared."""


class FlakyFrameError(RuntimeError):
    """Raised on the first run of frames flagged ``flaky`` (retry/backoff demo)."""


def frame_key(render_id: int, number: int) -> str:
    return f"renders/{render_id}/frames/{number:04d}.txt"


async def pipe_render(render_id: int, number: int, millis: int) -> Result:
    """``python -m renderfarm.pixels … | sha256sum`` through ``karu.process.pipe``."""

    def build(p: Pipe) -> None:
        p.command(
            [sys.executable, "-m", "renderfarm.pixels", str(render_id), str(number), str(millis)],
            proc=process.path(APP_ROOT).timeout(20.0),
        )
        p.command(["sha256sum"], proc=process.timeout(10.0))

    return await process.pipe(build)


@job(
    name=JOB_NAME,
    queue="frames",
    tries=3,
    backoff=(0.2, 0.5),
    timeout=30.0,
    middleware=(FRAME_RATE,),
    after_commit=False,
)
@dataclass(slots=True)
class RenderFrame:
    render_id: int
    number: int

    async def handle(self) -> None:
        app = require_app("RenderFrame.handle")
        settings = app.services_of(Settings)
        frame = await frames.begin(self.render_id, self.number)
        if frame is None:
            raise LookupError(f"frame {self.render_id}/{self.number} does not exist")
        if frame["status"] == FRAME_DONE and frame.get("path"):  # redelivery after a crash
            await finalize.try_finalize(self.render_id)
            return
        try:
            path, checksum = await self._render(app, settings, frame)
        except Exception as exc:
            await frames.retrying(int(frame["id"]), f"{type(exc).__name__}: {exc}")
            raise
        await frames.done(int(frame["id"]), path=path, checksum=checksum)
        log.info("frame.rendered", render_id=self.render_id, number=self.number)
        await finalize.try_finalize(self.render_id)

    async def _render(self, app: Any, settings: Settings, frame: dict[str, Any]) -> tuple[str, str]:
        if frame["poison"]:
            raise PoisonedFrameError(f"frame {self.number} is poisoned")
        if frame["flaky"] and int(frame["runs"]) <= 1:
            raise FlakyFrameError(f"frame {self.number} flaked on its first attempt")
        result = await pipe_render(self.render_id, self.number, settings.frame_ms)
        result.ensure_successful()
        checksum = result.stdout.split()[0]
        text = frame_text(self.render_id, self.number)
        if sha256_hex(text) != checksum:
            raise RuntimeError("child-process checksum does not match in-process pixels")
        key = frame_key(self.render_id, self.number)
        await app.storage.disk("local").put(key, text.encode("utf-8"), content_type="text/plain")
        return key, checksum
