"""Round-5 web regressions: un-awaited authorization fails closed, auth.id() fallbacks."""

from __future__ import annotations

import gc
import warnings
from dataclasses import dataclass
from typing import Any

import pytest

from karu import Options, Routes
from karu.auth import Ability, allows, authorize, denies, set_current_user
from karu.auth import id as auth_id
from karu.config.env import read_testing_env
from karu.testing import TestClient
from karu.web import Request, json

JSON = {"Accept": "application/json"}


@dataclass
class _Student:
    name: str = "stu"

    def auth_id(self) -> str:
        return self.name


def _deny_all(_user: Any) -> bool:
    return False


DENY = Ability(_deny_all)


def _app(handlers: dict[str, Any], *, env: dict[str, str] | None = None) -> Options:
    def routes(r: Any) -> None:
        for path, fn in handlers.items():
            r.post(path, fn)

    async def bind_user(req: Request, nxt: Any) -> Any:
        set_current_user(_Student())
        return await nxt(req)

    def middleware(stacks: Any) -> None:
        stacks.api.append(bind_user)

    return Options(
        env=read_testing_env(env or {}),
        routes=Routes(web=None, api=routes),
        middleware=middleware,
    )


# --- classroom#4: a missing `await authorize(...)` must never allow the request --------------


async def test_unawaited_authorize_fails_closed_with_500() -> None:
    ran: list[str] = []

    async def store(r: Request) -> Any:
        authorize(DENY)  # type: ignore[unused-awaitable]  # the footgun under test
        ran.append("wrote")
        return json({"ok": True}, status=201)

    async with TestClient(_app({"/courses": store})) as client:
        resp = await client.post("/api/courses", headers=JSON)
    assert resp.status_code == 500
    assert resp.headers.get("x-karu-reason") == "authorization-not-awaited"
    assert "await" in resp.json()["message"]


async def test_unawaited_authorize_fails_closed_in_production() -> None:
    async def store(r: Request) -> Any:
        authorize(DENY)  # type: ignore[unused-awaitable]
        return json({"ok": True}, status=201)

    env = {"APP_ENV": "production", "APP_DEBUG": "false"}
    async with TestClient(_app({"/courses": store}, env=env)) as client:
        resp = await client.post("/api/courses", headers=JSON)
    assert resp.status_code == 500


async def test_awaited_authorize_still_denies_and_allows() -> None:
    async def denied(r: Request) -> Any:
        await authorize(DENY)
        return json({"ok": True})

    async def allowed(r: Request) -> Any:
        await authorize(Ability(lambda u: True))
        return json({"ok": True})

    async with TestClient(_app({"/d": denied, "/a": allowed})) as client:
        assert (await client.post("/api/d", headers=JSON)).status_code == 403
        assert (await client.post("/api/a", headers=JSON)).status_code == 200


async def test_unawaited_allows_cannot_be_used_as_a_bool() -> None:
    async def store(r: Request) -> Any:
        if allows(DENY):  # type: ignore[truthy-bool]
            return json({"ok": True})
        return json({"ok": False})

    async def store2(r: Request) -> Any:
        return json({"denied": await denies(DENY), "allowed": await allows(DENY)})

    async with TestClient(_app({"/x": store, "/y": store2})) as client:
        assert (await client.post("/api/x", headers=JSON)).status_code == 500
        assert (await client.post("/api/y", headers=JSON)).json() == {
            "denied": True,
            "allowed": False,
        }


async def test_handler_returning_a_coroutine_names_the_missing_await() -> None:
    async def make() -> Any:
        return json({"ok": True})

    async def store(r: Request) -> Any:
        return make()

    async with TestClient(_app({"/c": store})) as client:
        resp = await client.post("/api/c", headers=JSON)
    assert resp.status_code == 500
    assert "forget" in resp.json()["message"] and "await" in resp.json()["message"]


def test_unawaited_authorize_outside_a_request_warns() -> None:
    pending = authorize(DENY)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        del pending
        gc.collect()
    assert any("never awaited" in str(w.message) for w in caught)


# --- polls#4 / ledger#9: auth.id() for minimal principals ---------------------------------------


async def test_auth_id_uses_auth_id_or_id_for_any_bound_principal() -> None:
    @dataclass
    class _HasId:
        id: int

    @dataclass
    class _Opaque:
        name: str

    async def who(r: Request) -> Any:
        out: dict[str, Any] = {}
        set_current_user(_Student("g1"))
        out["auth_id"] = auth_id()
        set_current_user(_HasId(7))
        out["id"] = auth_id()
        set_current_user(None)
        out["none"] = auth_id()
        set_current_user(_Opaque("x"))
        with pytest.raises(TypeError, match="auth_id"):
            auth_id()
        return json(out)

    async with TestClient(_app({"/who": who})) as client:
        resp = await client.post("/api/who", headers=JSON)
    assert resp.json() == {"auth_id": "g1", "id": 7, "none": None}
