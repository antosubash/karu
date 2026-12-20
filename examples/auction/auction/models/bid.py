"""Bid model."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from karu import model


@model.dataclass(kw_only=True, slots=True, table="bids")
class Bid(model.Model):
    """One accepted bid (amounts are integer cents)."""

    id: Annotated[int | None, model.pk()] = None
    auction_id: int
    bidder_id: int
    amount: int
    created_at: Annotated[datetime | None, model.created_at_col()] = None
