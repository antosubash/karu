"""``live_server()``: run an App under uvicorn on a free loopback port for socket-level tests."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, Mapping
from dataclasses import dataclass

from karu.app import App
from karu.console._serve import serve_in_background, url_host
from karu.options import Options
from karu.testing._app import build_test_app

__all__ = ["LiveServer", "live_server"]


@dataclass(frozen=True, slots=True)
class LiveServer:
    """A running server: ``url`` is ``http://127.0.0.1:<port>``, ``ws_url`` the ``ws://`` form."""

    app: App
    host: str
    port: int

    @property
    def url(self) -> str:
        host = url_host(self.host)
        return f"http://{host}:{self.port}"

    @property
    def ws_url(self) -> str:
        return "ws" + self.url.removeprefix("http")

    def url_for(self, path: str) -> str:
        return f"{self.url}/{path.lstrip('/')}"


@contextlib.asynccontextmanager
async def live_server(
    options_or_app: Options | App,
    *,
    env: Mapping[str, str] | None = None,
    host: str = "127.0.0.1",
    port: int = 0,
    startup_timeout: float = 10.0,
) -> AsyncGenerator[LiveServer]:
    """Serve the app on a real socket (in-process, same event loop) until the block exits.

    ``Options`` get the same testing env as ``TestClient`` (``read_testing_env(env)``); the
    ASGI lifespan runs, readiness is awaited, and shutdown is graceful. ``port=0`` picks a free
    port. Use ``httpx2.AsyncClient(base_url=server.url)``, ``websockets`` or Playwright against it::

        async with live_server(create_options()) as server:
            async with httpx2.AsyncClient(base_url=server.url) as http:
                assert (await http.get("/up")).status_code == 200
    """
    app = build_test_app(options_or_app, env)
    async with serve_in_background(
        app, host=host, port=port, lifespan="on", timeout=startup_timeout
    ) as bound_port:
        yield LiveServer(app=app, host=host, port=bound_port)
