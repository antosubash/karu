"""Typed application settings read from the Karu ``Env`` snapshot."""

from __future__ import annotations

from dataclasses import dataclass

from karu.config import Env

LOCK_MODES = ("both", "redis", "row", "none")


@dataclass(frozen=True, slots=True)
class AuctionSettings:
    """Tunables for bidding, realtime and tokens (registered as an app service)."""

    lock_mode: str = "both"
    lock_ttl: float = 10.0
    lock_wait: float = 5.0
    bid_rate_per_minute: int = 120
    snipe_window: int = 30
    snipe_extension: int = 60
    token_ttl: int = 3600
    api_throttle: int = 2400
    relay_interval: float = 0.5
    sse_poll_interval: float = 0.25
    sse_max_seconds: float = 300.0

    @classmethod
    def from_env(cls, env: Env) -> AuctionSettings:
        d = cls()
        return cls(
            lock_mode=env.string("AUCTION_LOCK_MODE", d.lock_mode),
            lock_ttl=env.duration("AUCTION_LOCK_TTL", d.lock_ttl),
            lock_wait=env.duration("AUCTION_LOCK_WAIT", d.lock_wait),
            bid_rate_per_minute=env.int_("AUCTION_BID_RATE_PER_MINUTE", d.bid_rate_per_minute),
            snipe_window=env.int_("AUCTION_SNIPE_WINDOW", d.snipe_window),
            snipe_extension=env.int_("AUCTION_SNIPE_EXTENSION", d.snipe_extension),
            token_ttl=env.int_("AUCTION_TOKEN_TTL", d.token_ttl),
            api_throttle=env.int_("AUCTION_API_THROTTLE", d.api_throttle),
            relay_interval=env.duration("AUCTION_RELAY_INTERVAL", d.relay_interval),
            sse_poll_interval=env.duration("AUCTION_SSE_POLL_INTERVAL", d.sse_poll_interval),
            sse_max_seconds=env.duration("AUCTION_SSE_MAX_SECONDS", d.sse_max_seconds),
        )

    def validate(self) -> None:
        """Raise ``ValueError`` on nonsense settings (collected into StartupError at boot)."""
        if self.lock_mode not in LOCK_MODES:
            raise ValueError(
                f"AUCTION_LOCK_MODE must be one of {LOCK_MODES}, got {self.lock_mode!r}."
            )
        if self.bid_rate_per_minute < 0:
            raise ValueError("AUCTION_BID_RATE_PER_MINUTE must be >= 0.")
        if self.token_ttl <= 0:
            raise ValueError("AUCTION_TOKEN_TTL must be > 0.")

    @property
    def uses_redis_lock(self) -> bool:
        return self.lock_mode in ("both", "redis")

    @property
    def uses_row_lock(self) -> bool:
        return self.lock_mode in ("both", "row")
