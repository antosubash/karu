"""The address that login middleware sends a visitor to."""

from __future__ import annotations

from karu import Options, Routes, require_app
from karu.auth import Authenticate
from karu.config import read_testing_env
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, Response, json_response


async def _page(_: Request) -> Response:
    return json_response({})


def _login() -> str:
    return require_app("test").urls.route_path("login")


def _routes(router: Router) -> None:
    router.get("/sign-in", _page).name("login")
    router.middleware(Authenticate(redirect_to=_login)).get("/private", _page)


async def test_the_address_can_come_from_a_route() -> None:
    env = read_testing_env({"APP_URL": "https://example.com/shop"})
    async with TestClient(Options(env=env, routes=Routes(web=_routes))) as client:
        page = await client.get("/private", headers={"Accept": "text/html"})
        page.assert_redirect("/shop/sign-in")
