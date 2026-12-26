"""The plain JavaScript client of channels, which pages without a build step load."""

from __future__ import annotations

from karu import App, Options, Routes, broadcast
from karu.config import Env
from karu.routing import Router
from karu.testing import TestClient
from karu.web import KaruWebSocket

_ADDRESS = "/vendor/karu-live/channels.js"


async def _serve(ws: KaruWebSocket) -> None:
    await ws.close()


def _with_socket(router: Router) -> None:
    router.websocket("/ws", _serve)


def _app(routes: Routes) -> App:
    return App(Options(env=Env({"APP_ENV": "testing"}), routes=routes))


async def test_an_app_with_a_websocket_route_serves_the_client() -> None:
    async with TestClient(_app(Routes(web=_with_socket))) as client:
        served = (await client.get(_ADDRESS)).assert_ok().assert_see("window.karuChannels")
    assert served.headers["content-type"].startswith("text/javascript")


async def test_an_app_with_only_the_auth_route_serves_it_too() -> None:
    """Its socket is another process, ``reverb:start``."""
    async with TestClient(_app(Routes(web=broadcast.routes))) as client:
        (await client.get(_ADDRESS)).assert_ok()


async def test_an_app_without_either_does_not() -> None:
    async with TestClient(_app(Routes())) as client:
        (await client.get(_ADDRESS)).assert_not_found()
