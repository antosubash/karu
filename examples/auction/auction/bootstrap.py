"""Explicit application wiring. Everything the app registers is visible in this file."""

from __future__ import annotations

from pathlib import Path

from auction import listeners, routes
from auction.commands import CloseExpiredCommand, StatsCommand
from auction.events import AuctionClosed, BidPlaced, Outbid
from auction.handlers.auth import user_provider
from auction.migrations import MIGRATIONS
from auction.realtime.package import RealtimePackage
from auction.schedule import define_schedule
from auction.seeders import AuctionSeeder
from auction.settings import AuctionSettings
from karu import Options, Routes
from karu.auth import LoginFailed, LoginThrottled
from karu.config import Env, read_env
from karu.event import ListenerRegistration

ROOT = Path(__file__).resolve().parent.parent


def create_options(env: Env | None = None) -> Options:
    """Build ``Options``. ``env=None`` reads ``examples/auction/.env`` + ``os.environ``."""
    env = env if env is not None else read_env(ROOT)
    settings = AuctionSettings.from_env(env)
    return Options(
        env=env,
        routes=Routes(web=routes.web, api=routes.make_api(settings)),
        packages=[RealtimePackage()],
        services=[settings],
        users=user_provider(),
        migrations=MIGRATIONS,
        seeders=[AuctionSeeder],
        commands=[CloseExpiredCommand(), StatsCommand()],
        schedule=define_schedule,
        views_path=str(ROOT / "resources" / "views"),
        listeners=[
            # Realtime fan-out must see the *committed* bid, hence after_commit.
            (BidPlaced, listeners.broadcast_bid, True),
            (AuctionClosed, listeners.broadcast_closed, True),
            (AuctionClosed, listeners.mail_closed, True),
            # Queued listener: serialised onto the queue, executed by `queue:work`.
            ListenerRegistration(
                Outbid,
                listeners.mail_outbid,
                after_commit=True,
                queued=True,
                queue="mail",
                name="auction.mail_outbid",
            ),
            (LoginFailed, listeners.audit_login_failed),
            (LoginThrottled, listeners.audit_login_throttled),
        ],
    )
