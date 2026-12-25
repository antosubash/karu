"""``/metrics`` for a process that serves no web requests, such as a queue worker."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from typing import Any

from karu._boot import resolve_metrics_config
from karu._internal.routepattern import normalize_uri
from karu.console._serve import serve_in_background, url_host
from karu.metrics.collectors import mount_metrics_route
from karu.middleware.base import MiddlewareStacks
from karu.routing.router import Router
from karu.web.kernel import Kernel

__all__ = ["serve_metrics"]


@contextlib.asynccontextmanager
async def serve_metrics(app: Any, *, host: str, port: int) -> AsyncGenerator[str]:
    """Serve only the metrics of ``app`` until the block exits; yield their URL.

    ``app`` must have metrics on. An address that can't be used raises ``OSError``.
    """
    config = resolve_metrics_config(app.options, app.config)
    router = Router(stack="bare")
    mount_metrics_route(router, config)
    # Without the app's middleware: TrustHosts, for example, only knows the host of the website.
    kernel = Kernel(
        app, router.compile(health_path=None), MiddlewareStacks(), health_path=None, api_prefix=None
    )
    async with serve_in_background(kernel, host=host, port=port, lifespan="off") as bound:
        yield f"http://{url_host(host)}:{bound}{normalize_uri(config.path)}"
