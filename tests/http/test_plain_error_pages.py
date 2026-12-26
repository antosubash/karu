"""What a visitor reads on Karu's own error pages."""

from __future__ import annotations

import pytest

from karu import Options, Routes, errors
from karu.config.env import read_testing_env
from karu.routing import Router
from karu.session import MemorySessionStore, StartSession
from karu.testing import TestClient
from karu.web import Request, Response, html
from karu.web._error_views import server_error_message, visitor_message


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (errors.NotFoundError(), "Page not found."),
        (errors.InvalidSignatureError(), "This link is invalid or has expired."),
        (errors.ExpiredSignatureError(), "This link is invalid or has expired."),
        (errors.InvalidSignatureError("Ask for a new invitation."), "Ask for a new invitation."),
    ],
)
def test_an_error_page_says_what_happened_in_plain_words(
    error: errors.HttpError, shown: str
) -> None:
    assert visitor_message(error) == shown


def test_a_server_error_says_that_the_visitor_can_try_again() -> None:
    assert "try again" in server_error_message()


async def test_a_link_that_was_cut_off_says_the_same() -> None:
    async def target(request: Request) -> Response:
        request.app.urls.verify_request(request)
        return html("ok")

    def routes(router: Router) -> None:
        router.get("/target", target)

    async with TestClient(Options(env=read_testing_env(), routes=Routes(web=routes))) as client:
        for address in ("/target", "/target?signature=abc", "/target?signature=a&signature=b"):
            refused = await client.get(address, headers={"Accept": "text/html"})
            refused.assert_status(403)
            assert "This link is invalid or has expired." in refused.text


async def test_a_locked_out_form_gets_its_values_back() -> None:
    async def locked(request: Request) -> Response:
        error = errors.TooManyAttemptsError(retry_after=60, field="email")
        error.old_input = {"email": "ada@example.com"}
        raise error

    async def form(request: Request) -> Response:
        assert request.session is not None
        return html(str(request.session.old("email")))

    def routes(router: Router) -> None:
        def pages(group: Router) -> None:
            group.get("/login", form)
            group.post("/login", locked)

        router.middleware(StartSession(MemorySessionStore(), lottery=(0, 100))).group(pages)

    async with TestClient(Options(env=read_testing_env(), routes=Routes(web=routes))) as client:
        sent = await client.post("/login", headers={"Accept": "text/html", "Referer": "/login"})
        sent.assert_status(303)
        assert (await client.get("/login")).text == "ada@example.com"
