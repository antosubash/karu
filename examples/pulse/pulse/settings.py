"""Pulse-specific settings parsed from the immutable Karu ``Env`` snapshot."""

from __future__ import annotations

from dataclasses import dataclass

from karu.config import Env

__all__ = ["PulseSettings"]


@dataclass(frozen=True, slots=True)
class PulseSettings:
    """Tunable knobs (registered as an app service; resolve with ``services_of``)."""

    admin_token: str = ""
    trusted_hosts: tuple[str, ...] = ("localhost", "127.0.0.1")
    default_rate_limit: int = 600
    rate_window_seconds: float = 60.0
    sample_chances: int = 1
    sample_out_of: int = 20
    prune_chances: int = 1
    prune_out_of: int = 200
    retention_days: int = 7
    rollup_interval: float = 5.0
    rollup_lookback_minutes: int = 15
    alert_cooldown: float = 60.0
    webhook_timeout: float = 3.0
    max_batch: int = 500
    throttle_impl: str = "atomic"
    ticks_enabled: bool = True
    share_ttl_seconds: float = 3600.0
    sse_keepalive: float = 15.0

    @classmethod
    def from_env(cls, env: Env) -> PulseSettings:
        odds = env.string("PULSE_SAMPLE_ODDS", "1/20")
        chances, _, out_of = odds.partition("/")
        prune_chances, _, prune_out_of = env.string("PULSE_PRUNE_ODDS", "1/200").partition("/")
        return cls(
            admin_token=env.string("PULSE_ADMIN_TOKEN", ""),
            trusted_hosts=env.list_("PULSE_TRUSTED_HOSTS", ("localhost", "127.0.0.1")),
            default_rate_limit=env.int_("PULSE_DEFAULT_RATE_LIMIT", 600),
            rate_window_seconds=env.duration("PULSE_RATE_WINDOW", 60.0),
            sample_chances=int(chances or 1),
            sample_out_of=int(out_of or 20),
            prune_chances=int(prune_chances or 1),
            prune_out_of=int(prune_out_of or 200),
            retention_days=env.int_("PULSE_RETENTION_DAYS", 7),
            rollup_interval=env.duration("PULSE_ROLLUP_INTERVAL", 5.0),
            rollup_lookback_minutes=env.int_("PULSE_ROLLUP_LOOKBACK_MINUTES", 15),
            alert_cooldown=env.duration("PULSE_ALERT_COOLDOWN", 60.0),
            webhook_timeout=env.duration("PULSE_WEBHOOK_TIMEOUT", 3.0),
            max_batch=env.int_("PULSE_MAX_BATCH", 500),
            throttle_impl=env.string("PULSE_THROTTLE", "atomic"),
            ticks_enabled=env.bool_("PULSE_TICKS", True),
            share_ttl_seconds=env.duration("PULSE_SHARE_TTL", 3600.0),
            sse_keepalive=env.duration("PULSE_SSE_KEEPALIVE", 15.0),
        )
