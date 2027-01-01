"""Boot-time validation and per-App wiring for broadcasting (hub, driver, event hook)."""

from __future__ import annotations

import re
from typing import Any

from karu._internal.redis_config import configured_urls
from karu.broadcast.broadcaster import Broadcaster
from karu.broadcast.context import broadcast_on_app, excluded_socket
from karu.broadcast.drivers import (
    UNSHARED,
    LocalDriver,
    LogDriver,
    NullDriver,
    UnsharedDriver,
)
from karu.broadcast.redis_driver import RedisDriver
from karu.config._models_broadcast import BROADCAST_DRIVERS
from karu.package import Hook
from karu.reverb import ChannelHub

__all__ = ["BroadcastAppMixin", "init_broadcast_state", "validate_broadcast_config"]

_PREFIX_RE = re.compile(r"[A-Za-z0-9_.:{}\-]{1,64}")


def validate_broadcast_config(
    opts: Any, cfg: Any, env: Any, registrar: Any, errors: list[Exception]
) -> None:
    """Fail fast on unknown drivers, bad sizes, missing Redis, and local + workers > 1.

    With several workers, ``local`` is refused when the app chose it or registers a channel.
    Otherwise it is only the default, and the app may not broadcast at all: see UnsharedDriver.
    """
    bcfg, workers = cfg.broadcast, int(cfg.server.workers)
    driver = bcfg.driver
    if workers < 1:
        errors.append(ValueError(f"SERVER_WORKERS must be >= 1, got {workers}."))
    if driver not in BROADCAST_DRIVERS:
        errors.append(
            ValueError(f"Unsupported BROADCAST_DRIVER {driver!r}; use one of {BROADCAST_DRIVERS}.")
        )
    if int(bcfg.outbox_size) < 1:
        errors.append(ValueError(f"BROADCAST_OUTBOX_SIZE must be >= 1, got {bcfg.outbox_size}."))
    if int(bcfg.history) < 0:
        errors.append(ValueError(f"BROADCAST_HISTORY must be >= 0, got {bcfg.history}."))
    if not 0 < float(bcfg.presence_heartbeat) < float(bcfg.presence_ttl):
        errors.append(
            ValueError(
                "BROADCAST_PRESENCE_HEARTBEAT must be > 0 and below BROADCAST_PRESENCE_TTL "
                f"(got {bcfg.presence_heartbeat}s / {bcfg.presence_ttl}s)."
            )
        )
    chosen = opts.config is not None or bool(env.string("BROADCAST_DRIVER").strip())
    if (
        driver == "local"
        and (workers > 1 or cfg.app.cluster)
        and (chosen or registrar.channel_items)
    ):
        reason = (
            "APP_CLUSTER=true (multi-node mode)"
            if cfg.app.cluster and workers <= 1
            else f"the server runs {workers} workers (SERVER_WORKERS/WEB_CONCURRENCY)"
        )
        errors.append(
            ValueError(
                f"BROADCAST_DRIVER='local' only reaches sockets in its own process, but {reason}; "
                "set BROADCAST_DRIVER=redis so every worker and node receives every broadcast."
            )
        )
    if driver == "redis":
        if not _PREFIX_RE.fullmatch(bcfg.prefix):
            errors.append(
                ValueError(
                    f"BROADCAST_PREFIX {bcfg.prefix!r} is invalid: use 1-64 characters from "
                    "letters, digits and _ - . : { }."
                )
            )
        conn = bcfg.redis_connection or "default"
        if conn not in configured_urls(opts, cfg):
            errors.append(
                ValueError(
                    f"BROADCAST_DRIVER is 'redis' but Redis connection {conn!r} is not configured "
                    "(set REDIS_URL or options.redis_urls)."
                )
            )


def _build_driver(app: Any, hub: ChannelHub) -> Any:
    bcfg = app.config.broadcast
    if bcfg.driver == "redis":
        conn = bcfg.redis_connection or "default"
        return RedisDriver(
            lambda: app.redis.from_(conn),
            hub,
            channel=bcfg.prefix,
            history=bcfg.history,
            history_ttl=bcfg.history_ttl,
            presence_ttl=bcfg.presence_ttl,
            presence_heartbeat=bcfg.presence_heartbeat,
            clock=lambda: app.clock.now(),
        )
    if bcfg.driver == "log":
        return LogDriver(app.logger)
    if bcfg.driver == "null":
        return NullDriver()
    local = (
        UnsharedDriver if (app.config.server.workers > 1 or app.config.app.cluster) else LocalDriver
    )
    return local(hub, history=bcfg.history, history_ttl=bcfg.history_ttl)


def init_broadcast_state(app: Any, registrar: Any) -> None:
    """Create the App hub and Broadcaster, hook event dispatch, and stop the driver on exit."""
    bcfg = app.config.broadcast
    hub = ChannelHub(outbox_size=bcfg.outbox_size, clock=lambda: app.clock.now())
    for pattern, fn in getattr(registrar, "channel_items", ()):
        hub.authorize(pattern, fn)
    driver = _build_driver(app, hub)
    start_soon = getattr(driver, "start_soon", None)
    if callable(start_soon):
        hub.on_connect = lambda _conn: start_soon()
    if isinstance(driver, UnsharedDriver):
        # Also no sockets: ending a user's access could not reach those of another worker.
        hub.refusal = UNSHARED
    app._reverb = hub
    app._broadcaster = Broadcaster(
        app, driver, hub=hub, queue=bcfg.queue, queue_connection=bcfg.queue_connection
    )

    async def _hook(event: Any) -> None:
        await broadcast_on_app(app, event, excluded_socket())

    app.events.broadcast_hook = _hook

    async def _stop_broadcasting() -> None:
        await hub.close()  # graceful presence leave is announced before the driver stops
        await app._broadcaster.stop()

    app._shutdown_hooks = (Hook(_stop_broadcasting, framework=True), *app._shutdown_hooks)


class BroadcastAppMixin:
    """App accessors for the per-App channel hub and broadcaster."""

    _reverb: ChannelHub
    _broadcaster: Broadcaster

    @property
    def reverb(self) -> ChannelHub:
        """This App's in-process channel hub (local delivery engine for every driver)."""
        return self._reverb

    @property
    def broadcaster(self) -> Broadcaster:
        """This App's Broadcaster (driver from BROADCAST_DRIVER)."""
        return self._broadcaster
