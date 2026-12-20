"""Auction CRUD, watchlist and manual close."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from auction import policies
from auction.errors import BidRejected
from auction.models import CANCELLED, OPEN, Auction, User
from auction.present import auction_dict, bid_dict
from auction.services.closing import close_auction
from auction.validation import CreateAuctionForm, UpdateAuctionForm, WatchForm, watch_rules
from karu import date, db, model
from karu.auth import authorize
from karu.auth import user as auth_user
from karu.validation import validate_request
from karu.web import NotFoundError, Request, Response, created, no_content
from karu.web import json as json_response


def _me() -> User:
    user = auth_user(User)
    if user is None:
        raise NotFoundError("Unauthenticated.")  # unreachable behind the auth middleware
    return user


def _int(raw: str | None, default: int, *, lo: int = 1, hi: int = 100) -> int:
    return max(lo, min(hi, int(raw))) if raw and raw.isdigit() else default


async def index(r: Request) -> Response:
    status = r.query_params.get("status") or OPEN
    q = r.query_params.get("q") or None
    sort = r.query_params.get("sort", "ending")
    query = (
        model.query(Auction)
        .where("status", status)
        .where_contains_if("title", q)
        .where_eq_if("seller_id", r.query_params.get("seller_id"))
    )
    query = (
        query.order_by("current_price", "desc") if sort == "price" else query.order_by("ends_at")
    )
    page = await query.paginate(
        page=_int(r.query_params.get("page"), 1, hi=10_000),
        per_page=_int(r.query_params.get("per_page"), 15),
    )
    data = page.to_dict()
    data["items"] = [auction_dict(a) for a in page.items]
    return json_response(data)


async def show(r: Request) -> Response:
    auction = (
        await model.query(Auction).with_("seller", "top_bid").find_or_fail(r.path_int("auction"))
    )
    await authorize(policies.view_auction, auction, user=auth_user(User))
    body: dict[str, Any] = auction_dict(auction)
    body["seller"] = {
        "id": auction.seller_id,
        "name": auction.seller.name if auction.seller else None,
    }
    body["top_bid"] = bid_dict(auction.top_bid) if auction.top_bid else None
    return json_response(body)


async def store(r: Request) -> Response:
    form = await validate_request(r, CreateAuctionForm)
    seller = _me()
    auction = await model.create(
        Auction,
        {
            "seller_id": seller.id,
            "title": form.title.strip(),
            "description": form.description,
            "starting_price": form.starting_price,
            "min_increment": form.min_increment,
            "current_price": form.starting_price,
            "ends_at": date.now() + timedelta(minutes=form.duration_minutes),
        },
    )
    return created(auction_dict(auction), location=f"/api/auctions/{auction.id}")


async def update(r: Request) -> Response:
    auction = await model.from_route(Auction, r, "auction")
    await authorize(policies.edit_auction, auction, user=_me())
    form = await validate_request(r, UpdateAuctionForm)
    changes: dict[str, Any] = {}
    for name in ("title", "description", "min_increment"):
        field_value = getattr(form, name)
        if field_value.is_set:  # omitted keys are left alone; explicit null clears
            changes[name] = field_value.value
    if changes:
        auction = await model.update(auction, changes)
    return json_response(auction_dict(auction))


async def cancel(r: Request) -> Response:
    auction = await model.from_route(Auction, r, "auction")
    await authorize(policies.edit_auction, auction, user=_me())
    await model.update(auction, {"status": CANCELLED, "closed_at": date.now()})
    return no_content()


async def close(r: Request) -> Response:
    """Seller/admin may end an auction early."""
    try:
        closed = await close_auction(r.path_int("auction"), actor=_me(), force=True)
    except BidRejected as exc:
        return json_response(exc.payload(), status=exc.status)
    if closed is None:
        return json_response({"error": "Auction is not open.", "code": "not_open"}, status=409)
    return json_response(auction_dict(closed))


async def watch(r: Request) -> Response:
    form = await validate_request(r, WatchForm, *watch_rules())
    auction = await model.find_or_fail(Auction, form.auction_id)
    await model.attach_missing(auction, _me(), relation="watchers")
    return created({"watching": auction.id})


async def unwatch(r: Request) -> Response:
    auction = await model.from_route(Auction, r, "auction")
    await model.detach(auction, _me(), relation="watchers")
    return no_content()


async def watchlist(r: Request) -> Response:
    me = _me()
    ids = await db.table("auction_watchers").where("user_id", me.id).pluck("auction_id")
    auctions = await model.query(Auction).where_in("id", list(ids)).order_by("ends_at").get()
    return json_response({"items": [auction_dict(a) for a in auctions]})
