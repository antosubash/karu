"""Which devices get a user's push notifications: storing, renewing, and the end of a login."""

from __future__ import annotations

import sys
from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import Any

import pytest
from push_helpers import Browser, Site, push_options, push_site

from karu import App, Options, Routes, StartupError
from karu._internal.errors import ForbiddenError
from karu.auth import LoggedIn
from karu.db.errors import DBError
from karu.notification.push.store import MAX_DEVICES
from karu.pwa import PWA, push_subscriptions
from karu.testing import TestClient, postgres_schema
from karu.validation import ValidationError

PATH = "/push-subscriptions"
JSON = {"Accept": "application/json"}


@pytest.fixture(params=["sqlite", "postgres"])
async def site(request: Any, tmp_path: Any) -> AsyncGenerator[Site]:
    if request.param == "sqlite":
        async with push_site(f"sqlite:///{tmp_path / 'push.sqlite'}") as found:
            yield found
        return
    async with postgres_schema() as url, push_site(url) as found:
        yield found


async def _send(site: Site, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    """Send a request as Karu's script in the page does, with the token from the cookie."""
    client = site.client
    if "XSRF-TOKEN" not in client.cookies:
        await client.get("/login")
    headers = {**JSON, "X-XSRF-TOKEN": client.cookies.get("XSRF-TOKEN", "")}
    return await client.request(method, path, json=body or {}, headers=headers)


async def _log_in(site: Site, name: str) -> None:
    (await _send(site, "POST", "/login", {"email": f"{name}@shop.test"})).assert_no_content()


async def _owners(site: Site) -> list[str]:
    from karu.reverb.access import user_key

    names = {user_key(site.ann): "ann", user_key(site.bob): "bob"}
    return sorted(names[row["user_key"]] for row in await site.rows())


async def test_storing_needs_a_login_and_a_csrf_token(site: Site) -> None:
    body = Browser("phone").data
    for method in ("POST", "DELETE"):
        (await _send(site, method, PATH, body)).assert_status(401)
    await _log_in(site, "ann")
    for method in ("POST", "DELETE"):
        (await site.client.request(method, PATH, json=body, headers=JSON)).assert_status(419)
    assert await site.rows() == []
    (await _send(site, "POST", PATH, body)).assert_no_content()
    assert await _owners(site) == ["ann"]


async def test_the_table_has_nothing_that_can_be_sent_to(site: Site) -> None:
    browser = Browser("phone")
    await site.app.push.subscribe(site.ann, browser.data)
    (row,) = await site.rows()
    for secret in ("push.example.net", *browser.data["keys"].values(), "@shop.test"):
        assert secret not in str(row)


async def test_a_device_is_stored_once_and_moves_to_its_new_user(site: Site) -> None:
    push, phone = site.app.push, Browser("phone")
    first = await push.subscribe(site.ann, phone.data)
    assert await push.subscribe(site.ann, phone.data) == first
    assert await _owners(site) == ["ann"]
    await push.subscribe(site.bob, phone.data)
    assert await _owners(site) == ["bob"]
    assert not await push.unsubscribe(site.ann, phone.endpoint)
    assert await push.unsubscribe(site.bob, phone.endpoint)
    assert await site.rows() == []


async def test_the_device_unused_for_longest_makes_room(site: Site) -> None:
    push = site.app.push
    ids = []
    for number in range(MAX_DEVICES):
        site.client.travel(timedelta(minutes=1))
        ids.append(await push.subscribe(site.ann, Browser(f"b{number}").data))
    await push.subscribe(site.bob, Browser("other").data)
    site.client.travel(timedelta(minutes=1))
    await push.subscribe(site.ann, Browser("b0").data)
    await push.subscribe(site.ann, Browser("new").data)
    left = {row["id"] for row in await site.rows()}
    assert len(left) == MAX_DEVICES + 1
    assert ids[0] in left
    assert ids[1] not in left
    assert await push.forget(site.ann) == MAX_DEVICES
    assert await _owners(site) == ["bob"]


def _with(**changes: Any) -> dict[str, Any]:
    data = Browser("phone").data
    keys = {**data["keys"], **{k: v for k, v in changes.items() if k in ("auth", "p256dh")}}
    return {**data, "keys": keys, **{k: v for k, v in changes.items() if k not in keys}}


@pytest.mark.parametrize(
    ("field", "data"),
    [
        ("endpoint", _with(endpoint="http://push.example.net/1")),
        ("endpoint", _with(endpoint="https://me:pw@push.example.net/1")),
        ("endpoint", _with(endpoint="https:///1")),
        ("endpoint", _with(endpoint="https://256.256.256.256/x")),
        ("endpoint", _with(endpoint="https://[v1.a]/x")),
        ("endpoint", _with(endpoint="https://push.example.net:99999/1")),
        ("endpoint", _with(endpoint="https://push.example.net/\r\nX: 1")),
        ("endpoint", _with(endpoint="https://push.example.net/" + "x" * 2100)),
        ("keys.auth", _with(auth="c2hvcnQ")),
        ("keys.auth", _with(auth="%%%")),
        ("keys.p256dh", _with(p256dh="BA" + "A" * 85)),
        ("keys.p256dh", _with(p256dh="AAAA")),
        ("key", _with(key="B" * 87)),
    ],
)
async def test_what_no_browser_sends_is_refused(field: str, data: dict[str, Any]) -> None:
    app = App(push_options())
    async with app.scope():
        with pytest.raises(ValidationError) as refused:
            await app.push.subscribe(type("User", (), {"id": 1})(), data)
    assert list(refused.value.errors) == [field]
    assert "push.example.net" not in str(refused.value.errors)


async def test_a_logout_ends_push_on_this_device_only(site: Site) -> None:
    await site.app.push.subscribe(site.ann, Browser("laptop").data)
    await _log_in(site, "ann")
    (await _send(site, "POST", PATH, Browser("phone").data)).assert_no_content()
    assert site.client.cookies["karu_push"]
    assert len(await site.rows()) == 2
    await _send(site, "POST", "/logout")
    assert not site.client.cookies.get("karu_push")
    assert len(await site.rows()) == 1


async def test_a_new_password_ends_push_on_every_device(site: Site) -> None:
    await site.app.push.subscribe(site.ann, Browser("laptop").data)
    await site.app.push.subscribe(site.bob, Browser("other").data)
    await _log_in(site, "ann")
    phone = Browser("phone").data
    await _send(site, "POST", PATH, phone)
    before = site.client.cookies["karu_push"]
    (await _send(site, "POST", "/password")).assert_no_content()
    assert await _owners(site) == ["bob"]
    # The script sees that the cookie changed, and stores the device that is still logged in.
    assert site.client.cookies["karu_push"] != before
    (await _send(site, "POST", PATH, {**phone, "renew": True})).assert_no_content()
    assert await _owners(site) == ["ann", "bob"]


async def test_another_login_on_the_device_ends_push_for_the_one_before(site: Site) -> None:
    await _log_in(site, "ann")
    phone = Browser("phone").data
    await _send(site, "POST", PATH, phone)
    await _log_in(site, "bob")
    assert await site.rows() == []
    assert not site.client.cookies.get("karu_push")
    # Bob hasn't asked for notifications, so the script can't turn them on for him.
    await _send(site, "POST", PATH, {**phone, "renew": True})
    assert await site.rows() == []


async def test_a_refused_login_ends_push_with_the_login_it_replaced(
    site: Site, monkeypatch: Any
) -> None:
    await _log_in(site, "ann")
    await _send(site, "POST", PATH, Browser("phone").data)
    dispatch = site.app.events.dispatch

    async def refuse(event: Any) -> None:
        if isinstance(event, LoggedIn):
            raise ForbiddenError("Suspended.")
        await dispatch(event)

    monkeypatch.setattr(site.app.events, "dispatch", refuse)
    (await _send(site, "POST", "/login", {"email": "ann@shop.test"})).assert_status(403)
    assert await site.rows() == []
    assert not site.client.cookies.get("karu_push")


async def test_a_browsers_new_subscription_takes_the_place_of_its_old_one(site: Site) -> None:
    await _log_in(site, "ann")
    await _send(site, "POST", PATH, Browser("before").data)
    after = Browser("after")
    await _send(site, "POST", PATH, {**after.data, "renew": True})
    assert len(await site.rows()) == 1
    (await _send(site, "DELETE", PATH, {"endpoint": after.endpoint})).assert_no_content()
    assert await site.rows() == []
    assert not site.client.cookies.get("karu_push")


async def test_a_logout_works_when_the_device_cannot_be_deleted(site: Site) -> None:
    await _log_in(site, "ann")
    await _send(site, "POST", PATH, Browser("phone").data)
    await site.app.db.exec("DROP TABLE push_subscriptions")
    (await _send(site, "POST", "/logout")).assert_no_content()
    (await _send(site, "POST", PATH, Browser("phone").data)).assert_status(401)


async def test_a_missing_table_names_the_migration(tmp_path: Any) -> None:
    options = push_options({"DB_URL": f"sqlite:///{tmp_path / 'empty.sqlite'}"})
    async with TestClient(App(options)) as client, client.app.scope():
        with pytest.raises(DBError, match="push_subscriptions_migration"):
            await client.app.push.forget(type("User", (), {"id": 1})())


def test_startup_needs_an_app_key() -> None:
    with pytest.raises(StartupError, match="needs APP_KEY"):
        App(push_options({"APP_KEY": "", "APP_ENV": "local"}))
    # A deployed `migrate` runs without the key. The server refuses to start.
    app = App(push_options({"APP_KEY": "", "APP_ENV": "production"}))
    with pytest.raises(StartupError, match="without APP_KEY"):
        app.check_production()


def test_startup_checks_the_route_and_the_packages(monkeypatch: Any) -> None:
    with pytest.raises(StartupError, match="needs routes for POST and DELETE"):
        App(Options(pwa=PWA(push=PATH)))

    def only_store(router: Any) -> None:
        router.singleton("push-subscriptions", push_subscriptions, only=("store",))

    with pytest.raises(StartupError, match="needs routes for POST and DELETE"):
        App(Options(pwa=PWA(push=PATH), routes=Routes(web=only_store)))
    with pytest.raises(ValueError, match="path of this site"):
        PWA(push="https://example.com/")
    for name in ("http_ece", "joserfc"):
        monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.setattr(
        "importlib.util.find_spec", lambda name: None if name in ("http_ece", "joserfc") else name
    )
    with pytest.raises(StartupError, match=r'uv add "karu\[push\]"'):
        App(push_options())
