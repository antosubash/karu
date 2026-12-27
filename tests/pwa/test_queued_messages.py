"""Nobody sees the answer to a form that waited, so its messages don't show on the next page."""

from __future__ import annotations

from typing import Any

import pytest
from pwa_helpers import LoginRoutes, People

from karu import App, Options, Routes
from karu.config import read_testing_env
from karu.inertia import flash as inertia_flash
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, Response, json_response, redirect

_QUEUED = {"X-Karu-Queued": "1", "Accept": "application/json"}


async def _store(request: Request) -> Response:
    request.session.flash("status", "Saved.")
    request.session.flash_input({"item": "tea"})
    inertia_flash("status", "Saved.")
    request.session.put("last", "tea")
    return redirect("/page")


async def _welcome(request: Request) -> Response:
    request.session.flash("status", "Welcome back.")
    return redirect("/page")


async def _leave(request: Request) -> Response:
    request.session.invalidate()
    return redirect("/page")


async def _page(request: Request) -> Response:
    session = request.session
    names = ("status", "last", "_inertia_flash", "_old_input")
    return json_response({name: session.get(name) for name in names if session.get(name)})


def _app(driver: str) -> App:
    def add(group: Router) -> None:
        group.post("/orders", _store)
        group.post("/leave", _leave)
        group.get("/welcome", _welcome)
        group.get("/page", _page)

    env = read_testing_env({"SESSION_DRIVER": driver})
    return App(Options(env=env, users=People(), routes=Routes(web=LoginRoutes(add))))


async def _seen(client: TestClient) -> Any:
    return (await client.get("/page")).json()


@pytest.mark.parametrize("driver", ["memory", "cookie"])
async def test_a_queued_form_leaves_no_message(driver: str) -> None:
    async with TestClient(_app(driver)) as client:
        await client.without_csrf().post("/orders", headers=_QUEUED)
        assert await _seen(client) == {"last": "tea"}


async def test_a_form_that_the_person_sends_keeps_its_message() -> None:
    async with TestClient(_app("memory")) as client:
        # A script sends this header too, to be able to queue the form if that fails.
        headers = {"X-Karu-Submission": "3f0c5b52-1f0e-4c8e-9a55-0f7d3a0a1b2c"}
        await client.without_csrf().post("/orders", headers=headers)
        assert (await _seen(client))["status"] == "Saved."


async def test_a_form_whose_page_waits_keeps_its_message_and_names_the_next_page() -> None:
    async with TestClient(_app("memory")) as client:
        headers = {**_QUEUED, "X-Karu-Queued": "awaited"}
        res = await client.without_csrf().post("/orders", headers=headers)
        assert (res.status_code, res.text) == (204, "")
        assert res.headers["x-karu-location"] == "/page"
        assert "location" not in res.headers
        assert (await _seen(client))["status"] == "Saved."


async def test_the_message_of_another_page_waits_for_the_next_page() -> None:
    async with TestClient(_app("memory")) as client:
        await client.get("/welcome")
        for _ in range(2):
            await client.without_csrf().post("/orders", headers=_QUEUED)
        assert await _seen(client) == {"status": "Welcome back.", "last": "tea"}
        assert await _seen(client) == {"last": "tea"}


async def test_a_new_session_gets_no_message_of_the_old_one() -> None:
    async with TestClient(_app("memory")) as client:
        await client.get("/welcome")
        await client.without_csrf().post("/leave", headers=_QUEUED)
        assert await _seen(client) == {}
