"""Auction model and its relations."""

from __future__ import annotations

from dataclasses import field
from datetime import datetime
from typing import Annotated

from auction.models.bid import Bid
from auction.models.user import User
from karu import model

OPEN = "open"
CLOSED = "closed"
CANCELLED = "cancelled"


@model.dataclass(kw_only=True, slots=True, table="auctions")
class Auction(model.Model):
    """An item up for bid. Money columns are integer cents."""

    id: Annotated[int | None, model.pk()] = None
    seller_id: int
    title: str
    description: str | None = None
    starting_price: int
    min_increment: int = 100
    current_price: int = 0
    highest_bidder_id: int | None = None
    bid_count: int = 0
    status: str = OPEN
    ends_at: datetime
    closed_at: datetime | None = None
    winner_id: int | None = None
    closed_by: str | None = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None

    seller: Annotated[User | None, model.BelongsTo(target=User, foreign_key="seller_id")] = field(
        default=None, init=False, repr=False
    )
    bids: Annotated[list[Bid], model.HasMany(target=Bid, foreign_key="auction_id")] = field(
        default_factory=list, init=False, repr=False
    )
    top_bid: Annotated[
        Bid | None,
        model.HasOneOfMany(
            target=Bid, foreign_key="auction_id", order_by="amount", direction="desc"
        ),
    ] = field(default=None, init=False, repr=False)
    watchers: Annotated[
        list[User],
        model.BelongsToMany(
            target=User,
            table="auction_watchers",
            foreign_pivot_key="auction_id",
            related_pivot_key="user_id",
        ),
    ] = field(default_factory=list, init=False, repr=False)

    def minimum_next_bid(self) -> int:
        """Smallest amount (cents) that would be accepted right now."""
        if self.bid_count == 0:
            return self.starting_price
        return self.current_price + self.min_increment
