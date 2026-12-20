"""Cross-node relay: a ``Tick`` that replays rows written by *other* processes.

``karu.reverb.ChannelHub`` is in-process only, so a bid accepted by node A never reaches a
socket held by node B. Every node therefore polls the database for new bids / closures and
broadcasts the ones it did not already broadcast itself (clients de-duplicate on ``bid_id``).
"""

from __future__ import annotations

from datetime import datetime

from auction.events import AuctionClosed, BidPlaced
from auction.models import CLOSED, Auction, Bid
from auction.realtime.hub import Realtime
from auction.settings import AuctionSettings
from karu import db, model, services_of
from karu.task import Tick


class Relay:
    def __init__(self) -> None:
        self.last_bid_id: int | None = None
        self.last_closed_at: datetime | None = None

    async def poll(self) -> int:
        """Broadcast rows this node did not write itself. Returns the number of sends."""
        rt = services_of(Realtime)
        if self.last_bid_id is None:  # first run: start from "now", replay nothing
            self.last_bid_id = int(await db.table("bids").max("id") or 0)
            newest = await model.query(Auction).where("status", CLOSED).latest("closed_at").first()
            self.last_closed_at = newest.closed_at if newest else None
            return 0
        sent = 0
        bids = await model.query(Bid).where("id", ">", self.last_bid_id).order_by("id").get()
        for bid in bids:
            self.last_bid_id = int(bid.id or self.last_bid_id)
            if self.last_bid_id in rt.seen_bids:  # already pushed by the local listener
                rt.seen_bids.discard(self.last_bid_id)
                continue
            auction = await model.find(Auction, bid.auction_id)
            if auction is None:
                continue
            event = BidPlaced(
                bid.auction_id, self.last_bid_id, bid.bidder_id, bid.amount,
                auction.bid_count, auction.ends_at,
            )  # fmt: skip
            sent += await rt.publish_bid(event)
            rt.seen_bids.discard(self.last_bid_id)
        closed = model.query(Auction).where("status", CLOSED)
        if self.last_closed_at is not None:
            closed = closed.where("closed_at", ">", self.last_closed_at)
        for auction in await closed.order_by("closed_at").get():
            self.last_closed_at = auction.closed_at
            if auction.id in rt.seen_closed:
                rt.seen_closed.discard(auction.id)
                continue
            amount = auction.current_price if auction.winner_id else None
            event_closed = AuctionClosed(
                int(auction.id or 0), auction.title, auction.seller_id, auction.winner_id, amount
            )
            sent += await rt.publish_closed(event_closed)
        return sent


def build_tick(settings: AuctionSettings, relay: Relay) -> Tick | None:
    """Return the relay tick, or ``None`` when ``AUCTION_RELAY_INTERVAL`` is 0."""
    if settings.relay_interval <= 0:
        return None
    return Tick("auction.relay", settings.relay_interval, relay.poll)
