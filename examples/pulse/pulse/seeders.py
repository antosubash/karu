"""Development seeders (``python main.py db:seed``)."""

from __future__ import annotations

from karu import model
from karu.db import DB
from karu.seed import seeder
from pulse.keys import KEY_PREFIX, hash_key
from pulse.models import AlertRule, ApiKey

__all__ = ["DEMO_KEY", "DemoSeeder"]

DEMO_KEY = f"{KEY_PREFIX}demo_local_development_key"


async def _seed_demo(db: DB) -> None:
    await model.first_or_create(
        ApiKey,
        {"key_hash": hash_key(DEMO_KEY)},
        {"name": "demo", "key_prefix": DEMO_KEY[:8], "rate_limit": 6000, "active": True},
        db=db,
    )
    await model.first_or_create(
        AlertRule,
        {"name": "High CPU", "metric": "cpu.load"},
        {"agg": "avg", "op": "gt", "threshold": 90.0, "active": True},
        db=db,
    )


DemoSeeder = seeder("demo", _seed_demo)
