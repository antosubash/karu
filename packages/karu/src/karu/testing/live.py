"""``live_server()``: run an App under uvicorn on a free loopback port for socket-level tests."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import socket
from collections.abc import AsyncGenerator, Generator, Mapping
from dataclasses import dataclass

import uvicorn

from karu.app import App
from karu.config.env import Env, read_testing_env
from karu.options import Options

__all__ = ["LiveServer", "live_server"]


@dataclass(frozen=True, slots=True)
class LiveServer:
    """A running server: ``url`` is ``http://127.0.0.1:<port>``, ``ws_url`` the ``ws://`` form."""

    app: App
    host: str
    port: int

    @property
    def url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}"

    @property
    def ws_url(self) -> str:
        return "ws" + self.url.removeprefix("http")

    def url_for(self, path: str) -> str:
        return f"{self.url}/{path.lstrip('/')}"


class _TestServer(uvicorn.Server):
    """uvicorn server that leaves the test runner's signal handlers alone."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


def _build_app(options_or_app: Options | App, env: Mapping[str, str] | None) -> App:
    if isinstance(options_or_app, App):
        if env is not None:
            raise TypeError("env overrides cannot be passed alongside an existing App.")
        return options_or_app
    opts = options_or_app
    if opts.env is None:
        opts = dataclasses.replace(opts, env=read_testing_env(env))
    elif env:
        merged = opts.env.as_dict()
        merged.update(env)
        opts = dataclasses.replace(opts, env=Env(merged, root=opts.env.root))
    return App(opts)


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
    app = _build_app(options_or_app, env)
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    bound_port = int(sock.getsockname()[1])
    config = uvicorn.Config(
        app,
        lifespan="on",
        proxy_headers=False,
        log_config=None,
        log_level="warning",
        access_log=False,
    )
    server = _TestServer(config)
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(startup_timeout):
            while not server.started:
                if task.done():
                    task.result()
                    raise RuntimeError("live_server: uvicorn exited during startup.")
                await asyncio.sleep(0.01)
        yield LiveServer(app=app, host=host, port=bound_port)
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, timeout=startup_timeout)
        except TimeoutError:
            server.force_exit = True
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        finally:
            sock.close()
