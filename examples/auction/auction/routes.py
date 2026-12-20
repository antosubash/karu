"""Route registration (web + JSON API)."""

from __future__ import annotations

from collections.abc import Callable

from auction.handlers import auctions, auth, bids
from auction.realtime import sse
from auction.settings import AuctionSettings
from auction.tokens import resolve_bearer
from karu.auth import via
from karu.config import Config
from karu.rate import Throttle
from karu.routing import Router
from karu.validation import HandlePrecognition
from karu.web import Request, Response, json


def web(router: Router) -> None:
    router.view("/", "welcome", {"title": "Auction House"}).name("home")


def make_api(settings: AuctionSettings) -> Callable[[Router, Config], None]:
    """Build the API route hook; ``api_throttle`` (per IP network / minute) 0 disables it."""

    def api(router: Router, cfg: Config) -> None:
        del cfg
        if settings.api_throttle > 0:
            throttle = Throttle(max_attempts=settings.api_throttle, decay_seconds=60.0)
            router.middleware(throttle).group(_api_routes)
        else:
            _api_routes(router)

    return api


def _api_routes(router: Router) -> None:
    router.get("/ping", _ping).name("api.ping")
    precog = HandlePrecognition()
    router.middleware(precog).precognitive().post("/auth/register", auth.register).name(
        "auth.register"
    )
    router.post("/auth/login", auth.login).name("auth.login")
    router.where("auction", r"\d+").group(_auction_routes)
    router.middleware(via(resolve_bearer)).group(_account_routes)


def _auction_routes(router: Router) -> None:
    # Public reads: a valid token is optional (policies decide what a guest may see).
    router.middleware(via(resolve_bearer).optional()).group(_public_reads)
    router.middleware(via(resolve_bearer)).group(_auction_writes)


def _public_reads(router: Router) -> None:
    router.get("/auctions", auctions.index).name("auctions.index")
    router.get("/auctions/{auction}", auctions.show).name("auctions.show")
    router.get("/auctions/{auction}/bids", bids.index).name("bids.index")
    router.get("/auctions/{auction}/feed", sse.feed).name("auctions.feed")


def _auction_writes(router: Router) -> None:
    router.middleware(HandlePrecognition()).precognitive().post("/auctions", auctions.store).name(
        "auctions.store"
    )
    router.patch("/auctions/{auction}", auctions.update).name("auctions.update")
    router.delete("/auctions/{auction}", auctions.cancel).name("auctions.cancel")
    router.post("/auctions/{auction}/bids", bids.place).name("bids.place")
    router.post("/auctions/{auction}/close", auctions.close).name("auctions.close")
    router.delete("/watchlist/{auction}", auctions.unwatch).name("watchlist.remove")


def _account_routes(router: Router) -> None:
    router.get("/auth/me", auth.me).name("auth.me")
    router.get("/watchlist", auctions.watchlist).name("watchlist.index")
    router.post("/watchlist", auctions.watch).name("watchlist.add")


async def _ping(_r: Request) -> Response:
    return json({"status": "ok", "app": "auction"})
