"""``renderfarm:stats`` — table of renders with per-status frame counts."""

from __future__ import annotations

from karu import model
from karu.console.command import ConsoleContext
from renderfarm.models import Render
from renderfarm.services import frames


class StatsCommand:
    name = "renderfarm:stats"
    description = "Show the latest renders and their frame progress."
    usage = "renderfarm:stats [--limit=10]"

    async def handle(self, c: ConsoleContext) -> int:
        from karu.console._args import flag_value

        limit = int(flag_value(c.args, "--limit", "10") or 10)
        rows = await model.query(Render).order_by("id", "desc").limit(limit).get()
        table = []
        for render in rows:
            counts = await frames.status_counts(int(render.id or 0))
            table.append(
                (
                    str(render.id),
                    render.status,
                    render.connection,
                    f"{counts.get('done', 0)}/{render.total_frames}",
                    str(counts.get("failed", 0)),
                    (render.checksum or "-")[:12],
                )
            )
        c.table(("ID", "Status", "Conn", "Done", "Failed", "Checksum"), table, title="Renders")
        return 0
