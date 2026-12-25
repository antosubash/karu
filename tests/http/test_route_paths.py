"""Links that stay on the host the visitor is on."""

from __future__ import annotations

from pathlib import Path

import pytest

from karu import App, Options, Routes
from karu.config import read_testing_env
from karu.routing import Router
from karu.testing import TestClient
from karu.view import view
from karu.web import Request, Response, text


async def _show(request: Request) -> Response:
    return text(request.path)


def _routes(router: Router) -> None:
    router.get("/posts/{post}", _show).name("posts.show")
    router.domain("api.example.com").group(lambda r: r.get("/v1", _show).name("api.index"))
    router.get("/page", _page).name("page")


async def _page(request: Request) -> Response:
    del request
    return view("page")


def _options(app_url: str, views_path: str | None = None) -> Options:
    env = read_testing_env({"APP_URL": app_url})
    return Options(env=env, routes=Routes(web=_routes), views_path=views_path)


@pytest.mark.parametrize(
    ("app_url", "prefix"),
    [("http://localhost:8000", ""), ("https://example.com/shop", "/shop")],
)
def test_a_route_path_has_no_host(app_url: str, prefix: str) -> None:
    urls = App(_options(app_url)).urls
    assert urls.route_path("posts.show", "a b", page=2) == f"{prefix}/posts/a%20b?page=2"


def test_a_route_path_never_leads_to_another_host() -> None:
    routes = Routes(web=lambda r: r.get("/{team}/{page}", _show).name("pages.show"))
    urls = App(Options(env=read_testing_env(), routes=routes)).urls
    assert urls.route_path("pages.show", "", "evil.com") == "/evil.com"


def test_a_route_with_its_own_domain_keeps_its_address() -> None:
    urls = App(_options("https://example.com")).urls
    assert urls.route_path("api.index") == urls.route("api.index") == "https://api.example.com/v1"


async def test_templates_can_link_without_the_host(tmp_path: Path) -> None:
    (tmp_path / "page.html").write_text("""<a href="{{ route_path('posts.show', 5) }}">""")
    async with TestClient(_options("http://elsewhere.test", views_path=str(tmp_path))) as client:
        (await client.get("/page")).assert_see('<a href="/posts/5">')
