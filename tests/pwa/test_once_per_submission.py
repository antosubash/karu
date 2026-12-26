"""``OncePerSubmission()``: repeats, two at once, other users, and handlers that fail."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from pwa_helpers import LoginRoutes, People

from karu import App, Options, Routes
from karu.auth import Authenticate
from karu.cache import AtomicLock
from karu.config import read_testing_env
from karu.pwa import OncePerSubmission
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, Response, abort, html, redirect

FORM_ID = "3f0c5b52-1f0e-4c8e-9a55-0f7d3a0a1b2c"


class _Orders:
    """A route that counts how often its handler ran."""

    def __init__(self, answer: Callable[[], Awaitable[Response]] | None = None) -> None:
        self.runs = 0
        self.answer = answer

    async def handle(self, _request: Request) -> Response:
        self.runs += 1
        return await self.answer() if self.answer is not None else html("Order of this user")

    def app(self) -> App:
        def add(group: Router) -> None:
            group.post("/orders", self.handle)
            group.get("/orders", self.handle)
            group.post("/others", self.handle)
            group.middleware(Authenticate()).group(lambda own: own.post("/own", self.handle))

        routes = Routes(web=LoginRoutes(add))
        return App(Options(env=read_testing_env({}), users=People(), routes=routes))


async def _send(
    client: TestClient, path: str = "/orders", form: str = FORM_ID, accept: str = "text/html"
) -> Any:
    headers = {"X-Karu-Submission": form, "Accept": accept}
    return await client.without_csrf().post(path, headers=headers)


async def test_a_repeat_is_answered_without_running_again() -> None:
    orders = _Orders()
    async with TestClient(orders.app()) as client:
        (await _send(client)).assert_ok()
        repeat = await _send(client)
        repeat.assert_no_content()
        assert repeat.text == ""
        (await _send(client, form="another-form-0001")).assert_ok()
        (await _send(client, path="/others")).assert_ok()
        assert orders.runs == 3


async def test_requests_without_an_id_and_reads_pass_untouched() -> None:
    orders = _Orders()
    async with TestClient(orders.app()) as client:
        for _ in range(2):
            (await client.without_csrf().post("/orders")).assert_ok()
            (await client.get("/orders", headers={"X-Karu-Submission": FORM_ID})).assert_ok()
        assert orders.runs == 4
        (await _send(client, form="short")).assert_status(400)
        assert orders.runs == 4


async def test_another_user_with_the_same_id_gets_an_answer_of_their_own() -> None:
    orders = _Orders()
    async with TestClient(orders.app()) as client:
        for runs, path in enumerate(("/login/ada", "/login/bob", "/logout"), start=1):
            await client.get(path)
            (await _send(client)).assert_ok()
            (await _send(client)).assert_no_content()
            assert orders.runs == runs
        await client.get("/login/ada")  # in a new session it is still ada's form
        (await _send(client)).assert_no_content()


async def test_two_at_once_run_once() -> None:
    started, go_on = asyncio.Event(), asyncio.Event()

    async def slow() -> Response:
        started.set()
        await go_on.wait()
        return html("Done")

    orders = _Orders(slow)
    async with TestClient(orders.app()) as client:
        first = asyncio.create_task(_send(client))
        await asyncio.wait_for(started.wait(), 10)
        second = await _send(client)
        second.assert_status(409)
        assert second.headers["retry-after"]  # the browser keeps the form
        go_on.set()
        (await first).assert_ok()
        (await _send(client)).assert_no_content()
    assert orders.runs == 1


async def _error() -> Response:
    raise RuntimeError("broken")


async def _refused() -> Response:
    abort(422)


async def _answered_with_an_error() -> Response:
    return html("No", status=409)


@pytest.mark.parametrize("failure", [_error, _refused, _answered_with_an_error])
async def test_a_failed_form_can_be_sent_again(failure: Any) -> None:
    orders = _Orders(failure)
    async with TestClient(orders.app()) as client:
        assert (await _send(client)).status_code >= 400
        orders.answer = None
        (await _send(client)).assert_ok()
        (await _send(client)).assert_no_content()
    assert orders.runs == 2


async def test_a_visitor_sent_to_the_login_has_not_sent_the_form() -> None:
    orders = _Orders()
    async with TestClient(orders.app()) as client:
        for _ in range(2):
            (await _send(client, "/own")).assert_redirect("/login")
        (await _send(client, "/own", accept="application/json")).assert_unauthorized()
        await client.get("/login/ada")
        (await _send(client, "/own")).assert_ok()
    assert orders.runs == 1


async def test_a_redirect_of_the_handler_is_a_success() -> None:
    async def back() -> Response:
        return redirect("/orders")

    orders = _Orders(back)
    async with TestClient(orders.app()) as client:
        (await _send(client)).assert_redirect("/orders")
        (await _send(client)).assert_no_content()


async def test_a_cancelled_handler_frees_the_form() -> None:
    started = asyncio.Event()

    async def slow() -> Response:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError

    orders = _Orders(slow)
    async with TestClient(orders.app()) as client:
        first = asyncio.create_task(_send(client))
        await asyncio.wait_for(started.wait(), 10)
        first.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await first
        orders.answer = None
        (await _send(client)).assert_ok()


async def test_a_request_cancelled_while_it_takes_the_lock_frees_the_form(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orders = _Orders()
    taken = asyncio.Event()
    acquire = AtomicLock.acquire

    async def slow(lock: AtomicLock) -> bool:
        got = await acquire(lock)
        taken.set()
        await asyncio.Event().wait()  # the store's answer is still on its way
        return got

    async with TestClient(orders.app()) as client:
        with monkeypatch.context() as patch:
            patch.setattr(AtomicLock, "acquire", slow)
            first = asyncio.create_task(_send(client))
            await asyncio.wait_for(taken.wait(), 10)
            first.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await first
        (await _send(client)).assert_ok()


async def test_a_cache_that_fails_afterwards_does_not_hide_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orders = _Orders()
    app = orders.app()

    async def broken(*_: Any, **__: Any) -> bool:
        raise OSError("the cache is gone")

    async with TestClient(app) as client:
        monkeypatch.setattr(app.cache.use(), "put", broken)
        with contextlib.suppress(OSError):
            (await _send(client)).assert_ok()
        (await _send(client)).assert_status(409)
    assert orders.runs == 1


def test_times_must_be_above_zero() -> None:
    with pytest.raises(ValueError, match="above 0"):
        OncePerSubmission(keep_for=0)
