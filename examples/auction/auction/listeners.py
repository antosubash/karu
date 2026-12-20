"""Event listeners: realtime fan-out, queued mail, auth audit logging."""

from __future__ import annotations

from auction.events import AuctionClosed, BidPlaced, Outbid
from auction.mail import OutbidMail, SoldMail, WonMail
from auction.models import User
from auction.realtime.hub import Realtime
from karu import log, model, require_app, services_of
from karu.auth import LoginFailed, LoginThrottled


async def broadcast_bid(event: BidPlaced) -> None:
    """Push the accepted bid to this node's sockets (runs after the transaction commits)."""
    await services_of(Realtime).publish_bid(event)


async def broadcast_closed(event: AuctionClosed) -> None:
    await services_of(Realtime).publish_closed(event)


async def mail_outbid(event: Outbid) -> None:
    """Queued *listener* (runs in the worker): mail the previous high bidder directly."""
    app = require_app("auction.listeners")
    user = await model.find(User, event.previous_bidder_id)
    if user is None:
        return
    url = app.urls.to(f"/auctions/{event.auction_id}")
    await app.mail.send(OutbidMail(user.name, event.title, event.new_amount, url), to=[user.email])


async def mail_closed(event: AuctionClosed) -> None:
    """Queue ``SendMailJob`` mails: "you won" for the winner, "sold / no bids" for the seller."""
    app = require_app("auction.listeners")
    seller = await model.find(User, event.seller_id)
    if seller is not None:
        await app.mail.queue(SoldMail(seller.name, event.title, event.amount), to=[seller.email])
    if event.winner_id is not None and event.amount is not None:
        winner = await model.find(User, event.winner_id)
        if winner is not None:
            await app.mail.queue(WonMail(winner.name, event.title, event.amount), to=[winner.email])


def audit_login_failed(event: LoginFailed) -> None:
    log.warning("auth.login_failed", email=event.email)


def audit_login_throttled(event: LoginThrottled) -> None:
    log.warning("auth.login_throttled", email=event.email, retry_after=event.retry_after)
