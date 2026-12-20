"""``renderfarm:demo`` — create a scene + render without HTTP (handy for smoke runs)."""

from __future__ import annotations

from karu import services_of
from karu.console._args import flag_value
from karu.console.command import ConsoleContext
from renderfarm.services.render_service import RenderService


def _numbers(raw: str | None) -> list[int]:
    return [int(x) for x in raw.split(",") if x.strip()] if raw else []


class DemoCommand:
    name = "renderfarm:demo"
    description = "Create a demo scene and start a render of it."
    usage = "renderfarm:demo [--frames=12] [--connection=database|redis] [--poison=3,5] [--flaky=2]"

    async def handle(self, c: ConsoleContext) -> int:
        service = services_of(RenderService)
        frames = int(flag_value(c.args, "--frames", "12") or 12)
        scene = await service.store_scene(
            name=f"demo-{frames}f",
            filename="demo.scene",
            content=f"frames={frames}\n".encode(),
            frames=frames,
        )
        render = await service.start_render(
            scene,
            connection=flag_value(c.args, "--connection", "database") or "database",
            poison=_numbers(flag_value(c.args, "--poison")),
            flaky=_numbers(flag_value(c.args, "--flaky")),
        )
        c.info(f"render_id={render.id} scene_id={scene.id} frames={frames}")
        return 0
