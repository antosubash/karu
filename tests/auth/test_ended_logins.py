"""What a visitor sees who sends a form after their login ended."""

from __future__ import annotations

import pytest

from karu import Options, Routes, inertia
from karu.auth import Authenticate, redirect_intended
from karu.config import Config
from karu.inertia import InertiaMiddleware
from karu.routing import Router
from karu.session import MemorySessionStore, StartSession, ValidateCSRFToken, current_session
from karu.testing import TestClient
from karu.web import Request, Response, json_response

BOARD = {"Referer": "http://localhost/boards/1?tab=open"}
INERTIA = {"X-Inertia": "true", "Accept": "text/html, application/xhtml+xml"}
MESSAGE = "Please log in to continue."


async def _login_page(request: Request) -> Response:
    if request.is_inertia:
        return await inertia.render("Login", {}, request=request)
    session = current_session()
    assert session is not None
    return json_response({"error": session.get("error")})


async def _log_in(request: Request) -> Response:
    return redirect_intended(request, "/home")


async def _board(_: Request) -> Response:
    return json_response({})


def _web(router: Router, _cfg: Config) -> None:
    stack = (StartSession(MemorySessionStore()), InertiaMiddleware(render_errors=True))
    router.middleware(*stack, ValidateCSRFToken()).group(_pages)


def _pages(router: Router) -> None:
    router.get("/login", _login_page)
    router.post("/login", _log_in)
    router.middleware(Authenticate()).get("/boards/{id}", _board)
    router.middleware(Authenticate()).post("/cards", _board)


def _client() -> TestClient:
    return TestClient(Options(routes=Routes(web=_web)))


async def test_a_page_leads_to_the_login_without_a_message() -> None:
    async with _client() as client:
        with client.as_browser(), client.without_csrf():
            (await client.get("/boards/1")).assert_redirect("/login")
            (await client.get("/login")).assert_json({"error": None})
            (await client.post("/login")).assert_redirect("/boards/1")


async def test_a_form_leads_to_the_login_with_a_message_and_back_to_its_page() -> None:
    async with _client() as client:
        with client.as_browser(), client.without_csrf():
            (await client.post("/cards", headers=BOARD)).assert_redirect("/login")
            (await client.get("/login")).assert_json({"error": MESSAGE})
            (await client.post("/login")).assert_redirect("/boards/1?tab=open")


async def test_a_form_from_another_site_does_not_choose_the_page() -> None:
    async with _client() as client:
        with client.as_browser(), client.without_csrf():
            elsewhere = {"Referer": "https://evil.example/boards/1"}
            (await client.post("/cards", headers=elsewhere)).assert_redirect("/login")
            (await client.post("/login")).assert_redirect("/home")


@pytest.mark.parametrize("bag", [{}, {"X-Inertia-Error-Bag": "createCard"}])
async def test_an_inertia_form_says_so_when_the_whole_session_is_gone(bag: dict[str, str]) -> None:
    async with _client() as client:
        headers = INERTIA | BOARD | bag
        expired = await client.post("/cards", headers=headers)  # no session, so no CSRF token
        expired.assert_redirect("/boards/1?tab=open")
        (await client.get("/boards/1?tab=open", headers=INERTIA)).assert_redirect("/login")
        page = (await client.get("/login", headers=INERTIA)).assert_inertia("Login")
        page.flash("error", MESSAGE)
        with client.without_csrf():
            (await client.post("/login", headers=INERTIA)).assert_redirect("/boards/1?tab=open")


async def test_an_expired_inertia_form_says_so_after_a_new_deployment() -> None:
    async with _client() as client:
        await client.post("/cards", headers=INERTIA | BOARD)
        # The page has old assets, so the browser loads it in full, without Inertia's header.
        with client.as_browser():
            (await client.get("/boards/1?tab=open")).assert_redirect("/login")
        page = (await client.get("/login", headers=INERTIA)).assert_inertia("Login")
        page.flash("error", MESSAGE)
