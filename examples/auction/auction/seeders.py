"""Seeders: demo users (known password) and a handful of auctions."""

from __future__ import annotations

from datetime import timedelta

from auction.factories import DEFAULT_PASSWORD, AuctionFactory, UserFactory
from auction.models import User
from karu import date, model, require_app
from karu.db import DB
from karu.seed import seeder


async def _seed(db: DB) -> None:
    app = require_app("auction.seed")
    hashed = await app.hasher.make(DEFAULT_PASSWORD)
    admin = await model.create(
        User,
        {"name": "Admin", "email": "admin@auction.test", "password": hashed, "is_admin": True},
        db=db,
    )
    sellers = await UserFactory().count(3).create(db=db, password=hashed)
    await UserFactory().count(5).create(db=db, password=hashed)
    for i, seller in enumerate(sellers):
        await (
            AuctionFactory()
            .count(3)
            .state({"seller_id": seller.id})
            .create(db=db, ends_at=date.now() + timedelta(hours=1 + i))
        )
    del admin


AuctionSeeder = seeder("auctions", _seed)
