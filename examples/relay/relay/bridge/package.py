"""``BridgePackage``: wires the multi-node bridge into an App through public extension points.

Extension points used (and what was missing - see FINDINGS.md):

* ``karu.builder(r, Bridge)`` - one shared, registration-time instance per App that other
  packages can also grab to register channel authorizers; auto-registered as a service.
* ``r.problems`` - settings errors are appended so ``App()`` raises one ``StartupError``.
* ``r.ticks(Tick(...))`` - supervisor loop (heartbeat, reaper, listener restart). There is
  no ``on_startup`` hook, so the listener is also started lazily on first use.
* ``r.on_shutdown(bridge.close)`` - graceful presence leave + node deregistration.
* ``r.commands(...)`` / ``r.api(...)`` - ``relay:nodes`` and ``GET /api/bridge/nodes``.
"""

from __future__ import annotations

from karu import Registrar, builder
from karu.routing import Router
from karu.task import Tick
from karu.web import Request, Response, json
from relay.bridge.bridge import Bridge
from relay.bridge.commands import NodesCommand
from relay.settings import parse_settings

__all__ = ["BridgePackage"]


class BridgePackage:
    def register(self, r: Registrar) -> None:
        settings, problems = parse_settings(r.env, r.config)
        r.problems.extend(problems)
        bridge = builder(r, Bridge)
        bridge.configure(settings)
        interval = settings.heartbeat if settings.heartbeat > 0 else 1.0
        r.ticks(Tick("relay.bridge.supervisor", interval, bridge.supervise))
        r.on_shutdown(bridge.close)
        r.commands(NodesCommand())

        async def nodes(_r: Request) -> Response:
            return json({"node": bridge.node_id, "nodes": await bridge.nodes()})

        async def stats(_r: Request) -> Response:
            await bridge.ensure_started()
            info = bridge.node_info()
            lat = sorted(bridge.latencies)
            info["listening"] = bridge.listening
            info["stats"] = dict(bridge.stats)
            info["latency_p50_ms"] = round(lat[len(lat) // 2] * 1000, 3) if lat else None
            return json(info)

        def api(router: Router) -> None:
            router.get("/bridge/nodes", nodes).name("bridge.nodes")
            router.get("/bridge/stats", stats).name("bridge.stats")

        r.api(api)
