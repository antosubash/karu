"""Domain events dispatched through ``karu.event``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class BidPlaced:
    auction_id: int
    bid_id: int
    bidder_id: int
    amount: int
    bid_count: int
    ends_at: datetime
    extended: bool = False


@dataclass(frozen=True, slots=True)
class Outbid:
    auction_id: int
    title: str
    previous_bidder_id: int
    new_amount: int


@dataclass(frozen=True, slots=True)
class AuctionClosed:
    auction_id: int
    title: str
    seller_id: int
    winner_id: int | None
    amount: int | None
