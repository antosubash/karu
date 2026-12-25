"""``TestClient.acting_as()`` logs in to ``via()`` guards, such as token guards."""

from __future__ import annotations

from typing import Any

from karu import App, Options, Routes
from karu.auth import user, via
from karu.config.env import read_testing_env
from karu.testing import TestClient
from karu.web import json_response


class _Client:
    def __init__(self, ident: int) -> None:
        self.ident = ident

    def auth_id(self) -> int:
        return self.ident


def _resolve(request: Any) -> Any:
    token = request.headers.get("authorization")
    return _Client(7) if token == "Bearer good" else None


class _Sessions:
    """A session guard that never finds anyone, as one that refused the user's type."""

    async def authenticate_request(self, request: Any) -> None:
        return None


def _app() -> App:
    def routes(router: Any) -> None:
        async def me(request: Any) -> Any:
            found = user(_Client)
            return json_response({"id": found and found.ident})

        router.middleware(via(_resolve)).group(lambda g: g.get("/me", me))
        either = via(_resolve).or_session(_Sessions())
        router.middleware(either).group(lambda g: g.get("/either", me))

    return App(Options(env=read_testing_env(), routes=Routes(bare=routes)))


async def test_acting_as_passes_a_token_guard() -> None:
    async with TestClient(_app()) as client:
        (await client.get("/me")).assert_unauthorized()
        with client.acting_as(_Client(3)):
            (await client.get("/me")).assert_ok().assert_json({"id": 3})
            # A real token wins over acting_as().
            res = await client.get("/me", headers={"Authorization": "Bearer good"})
            res.assert_json({"id": 7})
            # Without a session, the session fallback can't answer, so acting_as() does.
            (await client.get("/either")).assert_json({"id": 3})
        (await client.get("/me")).assert_unauthorized()


async def test_a_raw_id_cannot_pass_a_token_guard_and_the_failure_says_so() -> None:
    async with TestClient(_app()) as client:
        res = await client.acting_as(3).get("/me")
        res.assert_unauthorized()
        assert "the user object, not its id" in res.diagnostics()
