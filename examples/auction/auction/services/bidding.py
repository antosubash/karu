"""Bid placement: rate limit -> Redis lock -> DB transaction with row lock -> events."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import timedelta

from auction import policies
from auction.errors import BidRejected
from auction.events import BidPlaced, Outbid
from auction.models import Auction, Bid, User
from auction.services.locking import auction_lock
from auction.settings import AuctionSettings
from karu import date, db, model, require_app
from karu.auth import check_ability
from karu.event import dispatch
from karu.web import NotFoundError, TooManyAttemptsError


@dataclass(frozen=True, slots=True)
class BidResult:
    bid: Bid
    auction: Auction
    extended: bool


async def place_bid(auction_id: int, bidder: User, amount: int) -> BidResult:
    """Place ``amount`` (cents) on an auction; raises ``BidRejected`` / ``TooManyAttemptsError``."""
    app = require_app("auction.bid")
    settings = app.services_of(AuctionSettings)
    if settings.bid_rate_per_minute > 0:
        quota = await app.rate_limiter.attempt(
            f"bid:{bidder.id}", settings.bid_rate_per_minute, 60.0
        )
        if not quota.allowed:
            raise TooManyAttemptsError(retry_after=max(1, math.ceil(quota.retry_after)))
    async with auction_lock(auction_id):
        return await _place_locked(settings, auction_id, bidder, amount)


async def _place_locked(
    settings: AuctionSettings, auction_id: int, bidder: User, amount: int
) -> BidResult:
    async with db.transaction():
        query = model.query(Auction)
        if settings.uses_row_lock:
            query = query.lock_for_update()
        auction = await query.find(auction_id)
        if auction is None:
            raise NotFoundError("Auction not found.")
        decision = await check_ability(policies.place_bid, auction, user=bidder)
        if not decision.allowed:
            raise BidRejected("not_allowed", decision.message, 403)
        minimum = auction.minimum_next_bid()
        if amount < minimum:
            raise BidRejected(
                "too_low",
                "Bid is below the minimum.",
                422,
                minimum=minimum,
                current=auction.current_price,
            )
        now = date.now()
        ends_at, extended = auction.ends_at, False
        if (ends_at - now).total_seconds() <= settings.snipe_window:
            ends_at, extended = ends_at + timedelta(seconds=settings.snipe_extension), True
        previous = auction.highest_bidder_id
        bid = await model.create(
            Bid, {"auction_id": auction.id, "bidder_id": bidder.id, "amount": amount}
        )
        auction = await model.update(
            auction,
            {
                "current_price": amount,
                "highest_bidder_id": bidder.id,
                "bid_count": auction.bid_count + 1,
                "ends_at": ends_at,
            },
        )
        if auction.id is None or bid.id is None or bidder.id is None:
            raise RuntimeError("persisted rows must have ids")
        await dispatch(
            BidPlaced(auction.id, bid.id, bidder.id, amount, auction.bid_count, ends_at, extended)
        )
        if previous is not None and previous != bidder.id:
            await dispatch(Outbid(auction.id, auction.title, previous, amount))
    return BidResult(bid, auction, extended)
