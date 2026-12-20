"""The per-process ChannelHub plus channel naming/authorization."""

from __future__ import annotations

from typing import Any

from auction import policies
from auction.events import AuctionClosed, BidPlaced
from auction.models import Auction
from karu import model
from karu.auth import allows
from karu.reverb import Reverb

PUBLIC_CHANNEL = "auctions"


def private_channel(auction_id: int) -> str:
    return f"private-auction.{auction_id}"


def presence_channel(auction_id: int) -> str:
    return f"presence-auction.{auction_id}"


class Realtime:
    """Wraps a ``Reverb`` hub and remembers which bids this node already broadcast."""

    def __init__(self) -> None:
        self.hub = Reverb()
        self.seen_bids: set[int] = set()
        self.seen_closed: set[int] = set()
        self.hub.authorize("private-auction.{id}", self._authorize_private)
        self.hub.authorize("presence-auction.{id}", self._authorize_presence)

    @staticmethod
    async def _load(ws: Any, auction_id: str) -> tuple[Any, Auction | None]:
        user = getattr(ws.state, "user", None)
        if user is None or not auction_id.isdigit():
            return None, None
        return user, await model.find(Auction, int(auction_id))

    async def _authorize_private(self, ws: Any, id: str) -> bool:
        user, auction = await self._load(ws, id)
        return auction is not None and await allows(policies.join_private, auction, user=user)

    async def _authorize_presence(self, ws: Any, id: str) -> bool | dict[str, Any]:
        user, auction = await self._load(ws, id)
        if auction is None or not await allows(policies.view_auction, auction, user=user):
            return False
        return {"id": str(user.id), "name": user.name}

    async def publish_bid(self, e: BidPlaced) -> int:
        self.seen_bids.add(e.bid_id)
        public = {
            "auction_id": e.auction_id,
            "bid_id": e.bid_id,
            "amount": e.amount,
            "bid_count": e.bid_count,
            "ends_at": e.ends_at.isoformat(),
        }
        sent = await self.hub.broadcast(PUBLIC_CHANNEL, "bid.placed", public)
        private = {**public, "bidder_id": e.bidder_id, "extended": e.extended}
        sent += await self.hub.broadcast(private_channel(e.auction_id), "bid.placed", private)
        return sent

    async def publish_closed(self, e: AuctionClosed) -> int:
        self.seen_closed.add(e.auction_id)
        payload = {"auction_id": e.auction_id, "winner_id": e.winner_id, "amount": e.amount}
        sent = await self.hub.broadcast(PUBLIC_CHANNEL, "auction.closed", payload)
        sent += await self.hub.broadcast(private_channel(e.auction_id), "auction.closed", payload)
        return sent
