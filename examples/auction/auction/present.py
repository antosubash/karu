"""JSON presenters (money is exposed both as cents and as a formatted string)."""

from __future__ import annotations

from typing import Any

from auction.models import Auction, Bid
from karu import number


def money(cents: int) -> str:
    return number.cents(cents)


def bid_dict(bid: Bid) -> dict[str, Any]:
    return {
        "id": bid.id,
        "auction_id": bid.auction_id,
        "bidder_id": bid.bidder_id,
        "amount": bid.amount,
        "amount_display": money(bid.amount),
        "created_at": bid.created_at.isoformat() if bid.created_at else None,
    }


def auction_dict(a: Auction) -> dict[str, Any]:
    return {
        "id": a.id,
        "seller_id": a.seller_id,
        "title": a.title,
        "slug": a.title.lower().replace(" ", "-"),
        "description": a.description,
        "status": a.status,
        "starting_price": a.starting_price,
        "min_increment": a.min_increment,
        "current_price": a.current_price,
        "current_price_display": money(a.current_price or a.starting_price),
        "minimum_next_bid": a.minimum_next_bid(),
        "minimum_next_bid_display": money(a.minimum_next_bid()),
        "highest_bidder_id": a.highest_bidder_id,
        "bid_count": a.bid_count,
        "ends_at": a.ends_at.isoformat(),
        "closed_at": a.closed_at.isoformat() if a.closed_at else None,
        "winner_id": a.winner_id,
        "closed_by": a.closed_by,
    }
