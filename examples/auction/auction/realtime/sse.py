"""SSE fallback: a per-auction bid feed that polls the database (works across processes)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

from auction.models import CLOSED, Auction, Bid
from auction.present import auction_dict, bid_dict
from auction.settings import AuctionSettings
from karu import model
from karu.web import NotFoundError, Request, Response, SSEEvent, event_stream


async def _frames(r: Request, auction_id: int, after: int) -> AsyncIterator[SSEEvent]:
    app = r.app
    settings = app.services_of(AuctionSettings)
    deadline = time.monotonic() + settings.sse_max_seconds
    yield SSEEvent(comment="auction feed", retry=2000)
    while True:
        async with app.scope():
            bids = await (
                model.query(Bid)
                .where("auction_id", auction_id)
                .where("id", ">", after)
                .order_by("id")
                .get()
            )
            auction = await model.find(Auction, auction_id)
        for bid in bids:
            after = int(bid.id or after)
            yield SSEEvent(event="bid", id=str(after), data=bid_dict(bid))
        if auction is None or auction.status == CLOSED:
            data: dict[str, Any] = auction_dict(auction) if auction else {}
            yield SSEEvent(event="closed", data=data)
            return
        if time.monotonic() >= deadline or r.disconnected.is_set():
            return
        await asyncio.sleep(settings.sse_poll_interval)
        if not bids:
            yield SSEEvent(comment="keepalive")


async def feed(r: Request) -> Response:
    """``GET /api/auctions/{auction}/feed`` — honours ``Last-Event-ID`` and ``?after=``."""
    auction_id = r.path_int("auction")
    if await model.find(Auction, auction_id) is None:
        raise NotFoundError("Auction not found.")
    raw = r.headers.get("last-event-id") or r.query_params.get("after") or "0"
    after = int(raw) if raw.isdigit() else 0
    return event_stream(_frames(r, auction_id, after))
