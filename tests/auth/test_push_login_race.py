"""A login that ends while its request stores a device: none may be left, whichever is first."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any

import pytest
from push_helpers import PASSWORD, Browser, Member, Site, push_site

from karu.auth import set_current_user
from karu.auth.passwords import PasswordBroker, create_password_reset_tokens_table
from karu.notification.push.store import MAX_DEVICES, SubscriptionStore
from karu.schema import Schema
from karu.session import MemorySessionStore
from karu.testing import postgres_schema

PATH = "/push-subscriptions"


@pytest.fixture(params=["sqlite", "postgres"])
async def site(request: Any, tmp_path: Any) -> AsyncGenerator[Site]:
    if request.param == "sqlite":
        async with push_site(f"sqlite:///{tmp_path / 'push.sqlite'}") as found:
            yield found
        return
    async with postgres_schema() as url, push_site(url) as found:
        yield found


async def _send(site: Site, method: str, path: str, body: Any = None, more: Any = None) -> Any:
    token = site.client.cookies.get("XSRF-TOKEN", "")
    headers = {"Accept": "application/json", "X-XSRF-TOKEN": token, **(more or {})}
    return await site.client.request(method, path, json=body or {}, headers=headers)


async def _log_in(site: Site, name: str = "ann") -> None:
    if "XSRF-TOKEN" not in site.client.cookies:
        await site.client.get("/login")
    (await _send(site, "POST", "/login", {"email": f"{name}@shop.test"})).assert_no_content()


async def _log_out(site: Site) -> None:
    (await _send(site, "POST", "/logout")).assert_no_content()


async def _change_password(site: Site) -> None:
    (await _send(site, "POST", "/password")).assert_no_content()


async def _reset_password(site: Site) -> None:
    async with site.app.scope():
        tokens: list[str] = []
        broker: PasswordBroker[Member] = PasswordBroker(
            site.app.db,
            site.app.users,
            site.app.hasher,
            on_send_reset=lambda user, token, url: tokens.append(token),
        )
        await create_password_reset_tokens_table(Schema(site.app.db))
        assert await broker.send_reset_link("ann@shop.test")
        assert await broker.reset("ann@shop.test", tokens[0], "another-horse")


async def _log_in_as_bob(site: Site) -> None:
    await _log_in(site, "bob")


ENDS = [_log_out, _change_password, _reset_password, _log_in_as_bob]
type End = Callable[[Site], Awaitable[None]]


def _run_once(patch: Any, owner: Any, name: str, when: str, event: Any) -> list[str]:
    """Run ``event`` before or after the next call of a method, in the middle of a request."""
    real = getattr(owner, name)
    ran: list[str] = []

    async def method(*args: Any, **kwargs: Any) -> Any:
        if ran:
            return await real(*args, **kwargs)
        ran.append(when)
        if when == "before":
            await event()
            return await real(*args, **kwargs)
        result = await real(*args, **kwargs)
        await event()
        return result

    patch.setattr(owner, name, method)
    return ran


@pytest.mark.parametrize("end", ENDS)
@pytest.mark.parametrize(
    ("step", "when", "status"),
    [("save", "before", 409), ("save", "after", 409), ("drop_oldest", "after", 204)],
)
async def test_a_login_that_ends_during_a_store_leaves_no_device(
    site: Site, end: End, step: str, when: str, status: int, monkeypatch: Any
) -> None:
    await _log_in(site)
    ran = _run_once(monkeypatch, SubscriptionStore, step, when, lambda: end(site))
    answer = await _send(site, "POST", PATH, Browser("phone").data)
    assert ran
    assert answer.status_code == status
    assert await site.rows() == []
    if end is not _reset_password or status == 409:
        assert not site.client.cookies.get("karu_push")


@pytest.mark.parametrize("end", [_log_out, _log_in_as_bob])
async def test_a_store_that_finishes_just_before_the_session_is_destroyed(
    site: Site, end: End, monkeypatch: Any
) -> None:
    """The logout has deleted the browser's device by then, but not yet the session."""
    await _log_in(site)
    statuses: list[int] = []

    async def store() -> None:
        answer = await _send(site, "POST", PATH, Browser("phone").data)
        statuses.append(answer.status_code)

    _run_once(monkeypatch, MemorySessionStore, "destroy", "before", store)
    await end(site)
    assert statuses == [204]
    assert await site.rows() == []


async def test_a_body_that_arrives_after_the_end_stores_nothing(site: Site) -> None:
    await _log_in(site)
    client = site.client
    body = json.dumps(Browser("phone").data).encode()
    headers = {
        "host": "localhost",
        "cookie": "; ".join(f"{name}={value}" for name, value in client.cookies.items()),
        "x-xsrf-token": client.cookies["XSRF-TOKEN"],
        "content-type": "application/json",
        "accept": "application/json",
        "content-length": str(len(body)),
    }
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": PATH, "raw_path": PATH.encode(), "query_string": b"",
        "headers": [(name.encode(), value.encode()) for name, value in headers.items()],
        "client": ("127.0.0.1", 1), "server": ("localhost", 80),
    }  # fmt: skip
    parts, asked, rest = [body[:1], body[1:]], asyncio.Event(), asyncio.Event()
    sent: list[Any] = []

    async def receive() -> Any:
        part = parts.pop(0)
        if not parts:
            asked.set()
            await rest.wait()
        return {"type": "http.request", "body": part, "more_body": bool(parts)}

    async def send(message: Any) -> None:
        sent.append(message)

    request = asyncio.create_task(site.app(scope, receive, send))
    await asyncio.wait_for(asked.wait(), 5)
    await _change_password(site)
    rest.set()
    await request
    assert sent[0]["status"] == 409
    assert not [value for name, value in sent[0]["headers"] if name == b"set-cookie"]
    assert await site.rows() == []


async def test_a_password_change_deletes_devices_after_its_commit() -> None:
    async with postgres_schema() as url, push_site(url) as site:
        await _log_in(site)
        async with site.app.scope(), site.app.db.transaction():
            await site.app.session_guard.change_password(site.ann, PASSWORD, "another-horse")
            # The old password still counts for everyone else.
            answer = await _send(site, "POST", PATH, Browser("phone").data)
            answer.assert_no_content()
            assert len(await site.rows()) == 1
        assert await site.rows() == []


async def test_a_device_stored_in_a_transaction_is_checked_after_it(site: Site) -> None:
    app, phone = site.app, Browser("phone")
    async with app.scope():
        set_current_user(site.ann)
        async with app.db.transaction():
            await app.push.subscribe(site.ann, phone.data)
    assert len(await site.rows()) == 1


async def test_a_logout_ends_what_the_session_stored_elsewhere(site: Site) -> None:
    """Someone with a copy of the session cookie has another ``karu_push`` cookie, or none."""
    await _log_in(site)
    await _send(site, "POST", PATH, Browser("thief").data)
    cookies = site.client.cookies
    site.client.clear_cookies()
    for name in cookies.keys() - {"karu_push"}:
        site.client.set_cookie(name, cookies[name])
    await site.app.push.subscribe(site.ann, Browser("laptop").data)
    await _log_out(site)
    (left,) = await site.rows()
    assert left["login"] is None


async def test_an_ended_login_leaves_alone_what_a_newer_one_stored(
    site: Site, monkeypatch: Any
) -> None:
    await _log_in(site)
    phone = Browser("phone").data

    async def next_login() -> None:
        await _log_out(site)
        await _log_in(site)
        (await _send(site, "POST", PATH, phone)).assert_no_content()

    _run_once(monkeypatch, SubscriptionStore, "save", "after", next_login)
    assert (await _send(site, "POST", PATH, phone)).status_code == 409
    assert len(await site.rows()) == 1


async def _be_remembered(site: Site) -> None:
    """Log in with a remember cookie, and let the session expire."""
    await site.client.get("/login")
    form = {"email": "ann@shop.test", "remember": True}
    (await _send(site, "POST", "/login", form)).assert_no_content()
    kept = site.client.cookies["karu_remember"]
    site.client.clear_cookies()
    await site.client.get("/login")
    site.client.set_cookie("karu_remember", kept)


async def test_a_remembered_login_stores_until_its_logout(site: Site) -> None:
    await _be_remembered(site)
    (await _send(site, "POST", PATH, Browser("phone").data)).assert_no_content()
    assert len(await site.rows()) == 1
    await _log_out(site)
    assert await site.rows() == []


async def test_a_remembered_login_that_is_cancelled_meanwhile(site: Site, monkeypatch: Any) -> None:
    async def cancel() -> None:
        async with site.app.scope():
            await site.app.users.update_remember_token(site.ann, None)

    await _be_remembered(site)
    _run_once(monkeypatch, SubscriptionStore, "save", "after", cancel)
    assert (await _send(site, "POST", PATH, Browser("phone").data)).status_code == 409
    assert await site.rows() == []


async def test_a_request_without_a_session_is_checked_by_password(
    site: Site, monkeypatch: Any
) -> None:
    await site.client.get("/login")
    path, phone, by_token = "/token" + PATH, Browser("phone").data, {"Authorization": "Bearer ann"}
    (await _send(site, "POST", path, phone, by_token)).assert_no_content()
    assert len(await site.rows()) == 1
    _run_once(monkeypatch, SubscriptionStore, "save", "after", lambda: _reset_password(site))
    assert (await _send(site, "POST", path, phone, by_token)).status_code == 409
    assert await site.rows() == []


async def test_a_failed_check_takes_the_device_back(site: Site, monkeypatch: Any) -> None:
    await _log_in(site)

    async def fail() -> None:
        raise RuntimeError("no database")

    _run_once(monkeypatch, SubscriptionStore, "save", "after", fail)
    assert (await _send(site, "POST", PATH, Browser("phone").data)).status_code == 500
    assert await site.rows() == []


async def test_simultaneous_devices_keep_the_limit(site: Site) -> None:
    async def add(number: int) -> None:
        async with site.app.scope():
            await site.app.push.subscribe(site.ann, Browser(f"b{number}").data)

    await asyncio.gather(*(add(number) for number in range(MAX_DEVICES + 6)))
    assert len(await site.rows()) == MAX_DEVICES
