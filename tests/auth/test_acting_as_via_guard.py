"""``TestClient.acting_as()`` logs in to ``via()`` guards, such as token guards."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from karu import App, Options, Routes
from karu.auth import id as auth_id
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


async def test_acting_as_takes_any_principal_with_an_id() -> None:
    @dataclass
    class Principal:
        id: int | None

    async def me(request: Any) -> Any:
        return json_response({"id": auth_id()})

    def routes(router: Any) -> None:
        router.middleware(via(lambda request: None)).group(lambda g: g.get("/me", me))

    async with TestClient(
        App(Options(env=read_testing_env(), routes=Routes(bare=routes)))
    ) as client:
        with client.acting_as(Principal(5)):
            (await client.get("/me")).assert_ok().assert_json({"id": 5})
        with pytest.raises(TypeError, match="got Principal"):
            client.acting_as(Principal(None))


async def test_a_refused_request_is_told_to_send_a_token() -> None:
    async with TestClient(_app()) as client:
        missing = await client.get("/me")
        assert missing.headers["www-authenticate"] == "Bearer"
        wrong = await client.get("/me", headers={"Authorization": "bearer wrong"})
        assert wrong.headers["www-authenticate"] == 'Bearer error="invalid_token"'
