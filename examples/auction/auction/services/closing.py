"""Closing expired auctions (idempotent; safe to run from several processes)."""

from __future__ import annotations

import os
import socket

from auction import policies
from auction.errors import BidRejected
from auction.events import AuctionClosed
from auction.models import CLOSED, OPEN, Auction, User
from auction.services.locking import auction_lock
from auction.settings import AuctionSettings
from karu import date, db, model, require_app
from karu.auth import check_ability
from karu.event import dispatch


def node_id() -> str:
    """Identify this process (hostname:pid) for ``closed_by`` audit evidence."""
    return f"{socket.gethostname()}:{os.getpid()}"


async def close_auction(
    auction_id: int, *, actor: User | None = None, force: bool = False
) -> Auction | None:
    """Close one auction. Returns ``None`` when it was already closed / not yet expired.

    ``actor`` (seller/admin) may close early with ``force=True``; the scheduler passes neither.
    """
    app = require_app("auction.close")
    settings = app.services_of(AuctionSettings)
    async with auction_lock(auction_id), db.transaction():
        query = model.query(Auction)
        if settings.uses_row_lock:
            query = query.lock_for_update()
        auction = await query.find(auction_id)
        if auction is None or auction.status != OPEN:
            return None
        if actor is not None:
            decision = await check_ability(policies.manage_auction, auction, user=actor)
            if not decision.allowed:
                raise BidRejected("not_allowed", decision.message, 403)
        if not force and auction.ends_at > date.now():
            return None
        amount = auction.current_price if auction.highest_bidder_id else None
        auction = await model.update(
            auction,
            {
                "status": CLOSED,
                "closed_at": date.now(),
                "winner_id": auction.highest_bidder_id,
                "closed_by": node_id(),
            },
        )
        await dispatch(
            AuctionClosed(auction_id, auction.title, auction.seller_id, auction.winner_id, amount)
        )
    return auction


async def close_expired(limit: int = 100) -> list[int]:
    """Close every open auction whose ``ends_at`` has passed; return the ids this call closed."""
    due = await (
        db.table("auctions")
        .where("status", OPEN)
        .where("ends_at", "<=", date.now())
        .order_by("ends_at")
        .limit(limit)
        .pluck("id")
    )
    closed: list[int] = []
    for auction_id in due:
        if await close_auction(int(auction_id)) is not None:
            closed.append(int(auction_id))
    return closed
