"""Authorization policies built on ``karu.auth.Ability`` (fail-closed)."""

from __future__ import annotations

from auction.models import CLOSED, OPEN, Auction, Bid, User
from karu import date, db, model
from karu.auth import Ability, Decision, GuestAbility, allow, deny, deny_as_not_found


def _can_bid(user: User, auction: Auction) -> Decision:
    if auction.status != OPEN:
        return deny("This auction is not open for bidding.")
    if auction.ends_at <= date.now():
        return deny("This auction has ended.")
    if auction.seller_id == user.id:
        return deny("Sellers cannot bid on their own auctions.")
    return allow()


def _can_manage(user: User, auction: Auction) -> Decision:
    if user.is_admin or auction.seller_id == user.id:
        return allow()
    return deny("Only the seller or an admin can do that.")


def _can_edit(user: User, auction: Auction) -> Decision:
    managed = _can_manage(user, auction)
    if not managed.allowed:
        return managed
    if auction.status != OPEN or auction.bid_count > 0:
        return deny("Auctions with bids (or closed auctions) cannot be edited.")
    return allow()


def _can_see_draft(_user: User | None, auction: Auction) -> Decision:
    # Guests may look at any auction; hiding unknown ids is done by 404 in the handler.
    return allow() if auction.status in (OPEN, CLOSED) else deny_as_not_found()


async def _can_join_private(user: User, auction: Auction) -> Decision:
    """Private channel: the seller, admins, watchers and anyone who has bid."""
    if user.is_admin or auction.seller_id == user.id:
        return allow()
    if await model.query(Bid).where("auction_id", auction.id).where("bidder_id", user.id).exists():
        return allow()
    return (
        allow()
        if await _is_watcher(user, auction)
        else deny("Bid or watch this auction to join its private channel.")
    )


async def _is_watcher(user: User, auction: Auction) -> bool:
    return await (
        db.table("auction_watchers")
        .where("auction_id", auction.id)
        .where("user_id", user.id)
        .exists()
    )


place_bid = Ability(_can_bid, user_type=User, name="auction.bid")
manage_auction = Ability(_can_manage, user_type=User, name="auction.manage")
edit_auction = Ability(_can_edit, user_type=User, name="auction.edit")
view_auction = GuestAbility(_can_see_draft, user_type=User, name="auction.view")
join_private = Ability(_can_join_private, user_type=User, name="auction.join_private")
