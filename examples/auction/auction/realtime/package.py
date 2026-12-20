"""``Package`` bundling the realtime pieces: hub service, relay tick, WS route, shutdown hook."""

from __future__ import annotations

from auction.realtime import ws
from auction.realtime.hub import Realtime
from auction.realtime.relay import Relay, build_tick
from auction.settings import AuctionSettings
from karu import Registrar, builder
from karu.routing import Router


def _routes(router: Router) -> None:
    router.websocket("/ws", ws.handle).name("ws")


class RealtimePackage:
    """Registers everything realtime-related; keeps ``bootstrap.py`` readable."""

    def register(self, r: Registrar) -> None:
        realtime = builder(r, Realtime)
        relay = builder(r, Relay)
        settings = AuctionSettings.from_env(r.env)
        settings.validate()
        r.web(_routes)
        tick = build_tick(settings, relay)
        if tick is not None:
            r.ticks(tick)
        r.on_shutdown(realtime.seen_bids.clear)
