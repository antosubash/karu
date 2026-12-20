"""Bid endpoints."""

from __future__ import annotations

from auction.errors import BidRejected
from auction.models import Bid, User
from auction.present import auction_dict, bid_dict
from auction.services.bidding import place_bid
from auction.validation import BidForm
from karu import model
from karu.auth import user as auth_user
from karu.validation import validate_request
from karu.web import NotFoundError, Request, Response, created
from karu.web import json as json_response


async def place(r: Request) -> Response:
    form = await validate_request(r, BidForm)
    bidder = auth_user(User)
    if bidder is None:
        raise NotFoundError("Unauthenticated.")
    try:
        result = await place_bid(r.path_int("auction"), bidder, form.amount)
    except BidRejected as exc:
        return json_response(exc.payload(), status=exc.status)
    return created(
        {
            "bid": bid_dict(result.bid),
            "auction": auction_dict(result.auction),
            "extended": result.extended,
        }
    )


async def index(r: Request) -> Response:
    page = await (
        model.query(Bid)
        .where("auction_id", r.path_int("auction"))
        .order_by("id", "desc")
        .simple_paginate(page=1, per_page=50)
    )
    return json_response(
        {"items": [bid_dict(b) for b in page.items], "has_more": page.has_more_pages}
    )
