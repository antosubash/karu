"""App lifecycle helpers: startup hooks, HTTP-startup warnings, and explicit tick runs."""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

from karu._boot_tracing import restart_tracer
from karu._internal.errors import StartupError
from karu.config.env import is_production_env

__all__ = ["log_app_warning", "run_startup_hooks", "run_tick", "start_app", "warn_wildcard_proxies"]


def log_app_warning(app_logger: Any, event: str, detail: str) -> None:
    """Emit a warning on either a structlog-style or stdlib ``logging.Logger``."""
    if app_logger is None or not callable(getattr(app_logger, "warning", None)):
        return
    try:
        app_logger.warning(event, detail=detail)
    except TypeError:
        app_logger.warning("%s: %s", event, detail)


async def run_startup_hooks(app: Any) -> None:
    """Run on_startup hooks in registration order inside one app UnitScope."""
    hooks = app._startup_hooks
    if not hooks:
        return
    async with app.scope():
        for index, hook in enumerate(hooks):
            try:
                outcome = hook.fn()
                if inspect.isawaitable(outcome):
                    await outcome
            except BaseException:
                # An owned shutdown hook follows its package's startup hooks (see Hook.owner):
                # keep it only if startup reached one of them.
                reached = {None, *(h.owner for h in hooks[: index + 1])}
                app._hooks_to_stop = tuple(h for h in app._hooks_to_stop if h.owner in reached)
                raise


def warn_wildcard_proxies(app: Any) -> None:
    """Warn once per HTTP startup (never per CLI command) about a production '*' proxy trust."""
    proxies = getattr(app, "_proxies", None)
    if proxies is not None and proxies.trust_all and is_production_env(app.config.app.env):
        msg = (
            "TRUSTED_PROXIES includes '*' in production; "
            "set explicit proxy IPs/CIDRs (e.g. '127.0.0.1,::1') or '' to prevent "
            "X-Forwarded-For spoofing."
        )
        log_app_warning(getattr(app, "logger", None), "security.trusted_proxies_wildcard", msg)


async def start_app(app: Any, *, hooks: bool = True) -> None:
    """Bring the app up: re-arm hooks, open the exit stack, run on_startup hooks in a scope.

    ``hooks=False`` (one-off console commands such as ``migrate``) skips the registrar's
    ``on_startup`` hooks and, symmetrically, its ``on_shutdown`` hooks."""
    from contextlib import AsyncExitStack

    app.stop_event.clear()
    restart_tracer(app)
    app._background.reopen()
    app._exit_stack = AsyncExitStack()
    await app._exit_stack.__aenter__()
    app._started = True
    app._hooks_to_stop = tuple(h for h in app._shutdown_hooks if hooks or h.framework)
    try:
        if hooks:
            await run_startup_hooks(app)
    except BaseException as exc:  # also a cancelled startup, which nothing else cleans up
        await asyncio.shield(app._shutdown())
        if isinstance(exc, StartupError) or not isinstance(exc, Exception):
            raise
        raise StartupError([exc]) from exc


async def run_tick(app: Any, name: str) -> None:
    """Run the named tick once inside an app scope, propagating its exceptions (tests)."""
    tick = next((t for t in app._ticks if t.name == name), None)
    if tick is None:
        known = ", ".join(sorted(t.name for t in app._ticks)) or "none"
        raise KeyError(f"Unknown tick {name!r} (registered: {known}).")
    async with app.scope():
        result = tick.fn()
        if inspect.isawaitable(result):
            await result
