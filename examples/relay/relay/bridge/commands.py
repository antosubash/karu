"""``relay:nodes`` console command: list live bridge nodes from the shared transport."""

from __future__ import annotations

import datetime as dt

from karu.console import ConsoleContext
from relay.bridge.bridge import Bridge

__all__ = ["NodesCommand"]


class NodesCommand:
    name = "relay:nodes"
    description = "List live Relay nodes (heartbeats within RELAY_PRESENCE_TTL)."
    usage = "relay:nodes [--json]"

    async def handle(self, c: ConsoleContext) -> int:
        bridge = c.app.services_of(Bridge)
        bridge.bind(c.app)
        nodes = await bridge.nodes()
        if "--json" in c.args:
            import json

            c.echo_raw(json.dumps(nodes) + "\n")
            return 0
        if not nodes:
            c.warning("No live nodes.")
            return 0
        rows = [
            (
                str(n.get("node")),
                str(n.get("pid")),
                str(n.get("connections")),
                str(n.get("channels")),
                str(n.get("published")),
                str(n.get("delivered")),
                dt.datetime.fromtimestamp(float(n["heartbeat"]), tz=dt.UTC).strftime("%H:%M:%S"),
            )
            for n in nodes
        ]
        c.table(
            ("Node", "PID", "Conns", "Channels", "Published", "Delivered", "Heartbeat"),
            rows,
            title=f"Relay nodes ({len(nodes)} live)",
        )
        return 0
