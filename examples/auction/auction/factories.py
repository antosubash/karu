"""Model factories (Faker-backed via the ``karu[testing]`` extra)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from auction.models import Auction, Bid, User
from karu import date
from karu.factory import Factory

DEFAULT_PASSWORD = "secret-password-1"  # noqa: S105 - sample data only


class UserFactory(Factory[User]):
    model = User

    def definition(self, fake: Any) -> dict[str, Any]:
        return {
            "name": fake.name(),
            "email": fake.unique.email(),
            # Callers pass ``password=<argon2 hash>``; a placeholder keeps ``make()`` cheap.
            "password": "!unhashed",
        }


class AuctionFactory(Factory[Auction]):
    model = Auction

    def definition(self, fake: Any) -> dict[str, Any]:
        start = fake.random_int(min=5, max=500) * 100
        return {
            "seller_id": 1,
            "title": fake.sentence(nb_words=3).rstrip("."),
            "description": fake.paragraph(),
            "starting_price": start,
            "current_price": start,
            "min_increment": 100,
            "ends_at": date.now() + timedelta(hours=fake.random_int(min=1, max=72)),
        }

    def expired(self, ago: timedelta = timedelta(minutes=5)) -> Factory[Auction]:
        """State: already past ``ends_at`` (so the scheduler should close it)."""
        return self.state(lambda _attrs: {"ends_at": date.now() - ago})


class BidFactory(Factory[Bid]):
    model = Bid

    def definition(self, fake: Any) -> dict[str, Any]:
        return {"auction_id": 1, "bidder_id": 1, "amount": fake.random_int(min=1, max=1000) * 100}
