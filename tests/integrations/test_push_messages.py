"""What the ``push`` channel sends: format, encryption, signature, failures and retries."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import Any

import httpcore2
import httpx2
import pytest
from joserfc import jwt
from joserfc.jwk import ECKey
from push_helpers import PUSH_SERVICE, Browser, QueuedShipped, Shipped, base64url, push_site

from karu import App, Options
from karu._internal.scope import current_unit
from karu.crypt import generate_key
from karu.dates import now
from karu.httpclient import Client
from karu.httpclient._public_only import PublicOnlyTransport
from karu.notification import (
    NotificationError,
    PushAction,
    PushMessage,
    PushNotificationChannel,
    SendNotificationJob,
)
from karu.notification.push.message import MAX_BYTES
from karu.pwa import PWA
from karu.queue import MemoryDriver, Worker
from karu.testing import HttpFake, RecordingTracer
from karu.testing.contracts import contract_notification_channel
from karu.urls.generator import Generator

URLS = Generator("https://shop.test")


@pytest.fixture
def url(tmp_path: Any) -> str:
    return f"sqlite:///{tmp_path / 'push.sqlite'}"


def _status(code: int) -> httpx2.Response:
    return HttpFake.response(status=code)


def _sent(http: HttpFake) -> list[httpx2.Request]:
    return [request for request, _ in http.recorded()]


def test_the_message_is_declarative_web_push() -> None:
    message = PushMessage(
        "Order shipped",
        body="It is on its way",
        url="/orders/1?from=push",
        tag="order-1",
        icon="/static/box.png",
        badge=3,
        actions=(PushAction("Track", "/orders/1/track"),),
    )
    assert json.loads(message.encode(URLS)) == {
        "web_push": 8030,
        "notification": {
            "title": "Order shipped",
            "body": "It is on its way",
            "navigate": "https://shop.test/orders/1?from=push",
            "tag": "order-1",
            "icon": "https://shop.test/static/box.png",
            "actions": [
                {"action": "0", "title": "Track", "navigate": "https://shop.test/orders/1/track"}
            ],
            "app_badge": "3",
        },
        "app_badge": "3",
    }
    assert PushMessage.from_json_dict(json.loads(json.dumps(message.to_json_dict()))) == message


def test_messages_that_cannot_be_sent_are_refused() -> None:
    room = MAX_BYTES - len(PushMessage("Hi").encode(URLS))
    assert len(PushMessage("Hi", body="x" * room).encode(URLS)) == MAX_BYTES
    with pytest.raises(NotificationError, match=f"has {MAX_BYTES + 1} bytes"):
        PushMessage("Hi", body="x" * (room + 1)).encode(URLS)
    for address in ("https://evil.test/", "http://shop.test/", "https://shop.test:8443/"):
        with pytest.raises(NotificationError, match="only open pages of this app"):
            PushMessage("Hi", url=address).encode(URLS)
    wrong: list[dict[str, Any]] = [
        {"title": " "}, {"url": "javascript:alert(1)"}, {"url": "//evil.test"}, {"badge": -1},
        {"urgency": "soon"}, {"ttl": -1}, {"ttl": 10**9},
    ]  # fmt: skip
    for values in wrong:
        with pytest.raises(ValueError):
            values.setdefault("title", "Hi")
            PushMessage(**values)


async def test_a_browser_can_read_it_and_the_push_service_can_check_who_sent_it(url: str) -> None:
    import dataclasses

    browser = Browser("phone")
    async with push_site(
        url,
        configure=lambda cfg, _: dataclasses.replace(
            cfg, mail=dataclasses.replace(cfg.mail, from_address="shop@orders.dev")
        ),
    ) as site:
        await site.app.push.subscribe(site.ann, browser.data)
        earliest = int(now().timestamp()) + 12 * 3600
        with site.client.fake_http() as http:
            http.fake(browser.endpoint, _status(201))
            await site.app.notifications.send([site.ann, site.bob], Shipped())
        (request,) = _sent(http)
        notification = browser.read(request)["notification"]
        assert notification["title"] == "Order shipped"
        assert notification["tag"]

        headers = request.headers
        assert headers["content-encoding"] == "aes128gcm"
        assert headers["content-type"] == "application/octet-stream"
        assert (headers["ttl"], headers["urgency"]) == ("86400", "normal")
        assert len(headers["topic"]) == 32
        assert notification["tag"] not in headers["topic"]

        scheme, token, key = headers["authorization"].replace(",", "").split(" ")
        public = key.removeprefix("k=")
        assert scheme == "vapid"
        assert public == site.app.push.public_key
        x, y = _coordinates(public)
        jwk = ECKey.import_key({"kty": "EC", "crv": "P-256", "x": x, "y": y})
        claims = jwt.decode(token.removeprefix("t="), jwk, algorithms=["ES256"]).claims
        assert claims["aud"] == PUSH_SERVICE
        assert claims["sub"] == "mailto:shop@orders.dev"
        assert earliest <= claims["exp"] <= int(now().timestamp()) + 12 * 3600


def _coordinates(public: str) -> tuple[str, str]:
    from karu.notification.push._encryption import decode_base64url

    point = decode_base64url(public)
    assert (len(point), point[0]) == (65, 4)
    return base64url(point[1:33]), base64url(point[33:])


@pytest.mark.parametrize(
    ("env", "from_address", "contact"),
    [
        ({}, None, "https://shop.test"),
        ({}, "me@localhost", "https://shop.test"),
        ({"APP_URL": "http://localhost:8000"}, None, None),
    ],
)
def test_the_contact_is_a_real_address(
    env: dict[str, str], from_address: str | None, contact: str | None
) -> None:
    import dataclasses

    from push_helpers import push_options

    from karu.notification.push.manager import _contact

    configure = (
        (
            lambda cfg, _: dataclasses.replace(
                cfg, mail=dataclasses.replace(cfg.mail, from_address=from_address)
            )
        )
        if from_address is not None
        else None
    )
    assert _contact(App(push_options(env, configure=configure))) == contact


async def test_devices_that_are_gone_are_deleted_and_the_others_get_it(url: str) -> None:
    good, gone, broken = Browser("good"), Browser("gone"), Browser("broken")
    async with push_site(url) as site:
        for browser in (gone, broken, good):
            await site.app.push.subscribe(site.ann, browser.data)

        def unreachable(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("no route", request=request)

        with site.client.fake_http() as http:
            http.fake(good.endpoint, _status(201))
            http.fake(gone.endpoint, _status(410))
            http.fake(broken.endpoint, unreachable)
            channel = site.app.notifications.channel("push")
            assert await channel.send(site.ann, Shipped()) == 1
            assert good.read(_sent(http)[-1])["notification"]["body"] == "It is on its way"
        assert len(await site.rows()) == 2


async def test_the_queue_tries_only_the_failed_devices_again(url: str) -> None:
    good, busy = Browser("good"), Browser("busy")
    driver = MemoryDriver()
    async with push_site(url, queue_connections={"memory": driver}) as site:
        notification = QueuedShipped()
        notification.connection = "memory"
        for browser in (good, busy):
            await site.app.push.subscribe(site.ann, browser.data)
        await site.app.notifications.send(site.ann, notification)

        async def work() -> Worker:
            worker = Worker(
                site.app.queue, queues=["alerts"], connection="memory", stop_when_empty=True
            )
            await worker.run()
            return worker

        with site.client.fake_http() as http:
            http.fake(good.endpoint, _status(201))
            http.fake(busy.endpoint, _status(503))
            assert (await work()).succeeded_count == 1
            assert len(_sent(http)) == 2
            await work()
            assert len(_sent(http)) == 2, "the first retry waits for the backoff"
            site.client.travel(timedelta(seconds=4))
            assert (await work()).released_count == 1
            site.client.travel(timedelta(seconds=4))
            assert (await work()).failed_count == 1
            to_good = [r for r in _sent(http) if str(r.url) == good.endpoint]
            to_busy = [r for r in _sent(http) if str(r.url) == busy.endpoint]
            assert (len(to_good), len(to_busy)) == (1, 3)
            tags = {busy.read(request)["notification"]["tag"] for request in to_busy}
            assert len(tags) == 1
            assert tags == {good.read(to_good[0])["notification"]["tag"]}
        (failed,) = await driver.failed_jobs()
        for secret in ("push.example.net", "secret", busy.data["keys"]["auth"]):
            assert secret not in str(failed)


@pytest.mark.parametrize("answer", [400, 403, 301, 413])
async def test_a_refusal_is_not_tried_again(url: str, answer: int, caplog: Any) -> None:
    browser = Browser("phone")
    async with push_site(url) as site:
        await site.app.push.subscribe(site.ann, browser.data)
        channel = PushNotificationChannel(site.app)
        payload = channel.prepare_queued(site.ann, QueuedShipped())
        with site.client.fake_http() as http:
            http.fake(
                browser.endpoint,
                HttpFake.response(status=answer, headers={"Location": "https://127.0.0.1/"}),
            )
            assert await channel.send_queued(payload) == 0
            assert len(_sent(http)) == 1
        assert len(await site.rows()) == 1
    assert f"status {answer}" in caplog.text


async def test_a_long_answer_is_cut_off_without_sending_again(url: str) -> None:
    browser = Browser("phone")
    async with push_site(url) as site:
        await site.app.push.subscribe(site.ann, browser.data)
        with site.client.fake_http() as http:
            http.fake(browser.endpoint, HttpFake.response(b"x" * 200_000, status=201))
            assert await site.app.notifications.channel("push").send(site.ann, Shipped()) == 1


async def _broken_gzip() -> AsyncGenerator[bytes]:
    yield b"not gzip"


def _undecodable(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(
        201, headers={"Content-Encoding": "gzip"}, content=_broken_gzip(), request=request
    )


def _raising(error: Exception) -> Any:
    def answer(request: httpx2.Request) -> httpx2.Response:
        raise error

    return answer


@pytest.mark.parametrize(
    ("bad", "got_it"),
    [
        (_undecodable, True),
        (_raising(httpx2.InvalidURL("phone-secret")), False),
        (_raising(httpx2.DecodingError("phone-secret")), False),
        (_raising(RuntimeError("phone-secret")), False),
        (_raising(ExceptionGroup("phone-secret", [OSError()])), False),
    ],
)
async def test_one_bad_device_keeps_the_message_from_nobody(
    url: str, bad: Any, got_it: bool, caplog: Any
) -> None:
    phone, laptop, other = Browser("phone"), Browser("laptop"), Browser("other")
    async with push_site(url) as site:
        await site.app.push.subscribe(site.ann, phone.data)
        await site.app.push.subscribe(site.ann, laptop.data)
        await site.app.push.subscribe(site.bob, other.data)
        with site.client.fake_http() as http:
            http.fake(phone.endpoint, bad)
            http.fake(laptop.endpoint, _status(201))
            http.fake(other.endpoint, _status(201))
            await site.app.notifications.send([site.ann, site.bob], Shipped())
            assert [str(r.url) for r in _sent(http)].count(other.endpoint) == 1
            channel = PushNotificationChannel(site.app)
            payload = channel.prepare_queued(site.ann, QueuedShipped())
            # The job is done, so the queue doesn't repeat it.
            assert await channel.send_queued(payload) == (2 if got_it else 1)
        assert len(await site.rows()) == 3
    logs = "\n".join(r.getMessage() for r in caplog.records if r.name != "httpx2")
    assert "phone-secret" not in logs
    assert ("push.example.net raised" in logs) is not got_it


async def test_a_stored_address_that_cannot_be_parsed_stops_nobody(
    url: str, monkeypatch: Any
) -> None:
    """Such as one from before the client became stricter."""
    from karu.notification.push.store import SubscriptionStore

    phone, other = Browser("phone"), Browser("other")
    real = SubscriptionStore.open

    def open_device(self: Any, device: Any) -> dict[str, str]:
        found = real(self, device)
        if "phone" in found["endpoint"]:
            found["endpoint"] = "https://256.256.256.256/x"
        return found

    monkeypatch.setattr(SubscriptionStore, "open", open_device)
    async with push_site(url) as site:
        await site.app.push.subscribe(site.ann, phone.data)
        await site.app.push.subscribe(site.bob, other.data)
        with site.client.fake_http() as http:
            http.fake(other.endpoint, _status(201))
            await site.app.notifications.send([site.ann, site.bob], Shipped())
            assert len(_sent(http)) == 1


async def test_a_failed_cleanup_does_not_repeat_the_message(
    url: str, monkeypatch: Any, caplog: Any
) -> None:
    from karu.notification.push.store import SubscriptionStore

    async def fail(*_: Any) -> int:
        raise OSError("no database")

    good, gone = Browser("good"), Browser("gone")
    async with push_site(url) as site:
        for browser in (good, gone):
            await site.app.push.subscribe(site.ann, browser.data)
        monkeypatch.setattr(SubscriptionStore, "delete", fail)
        with site.client.fake_http() as http:
            http.fake(good.endpoint, _status(201))
            http.fake(gone.endpoint, _status(410))
            assert await site.app.notifications.channel("push").send(site.ann, Shipped()) == 1
    assert "were not deleted: OSError" in caplog.text


async def test_a_private_address_is_not_called(url: str, caplog: Any) -> None:
    browser = Browser("phone")
    browser.endpoint = "https://127.0.0.1:1/secret"
    async with push_site(url) as site:
        await site.app.push.subscribe(site.ann, browser.data)
        assert await site.app.notifications.channel("push").send(site.ann, Shipped()) == 0
    assert "127.0.0.1 is not a public address" in caplog.text


async def test_addresses_and_keys_stay_out_of_logs_and_traces(url: str, caplog: Any) -> None:
    caplog.set_level(logging.DEBUG)
    queries: list[Any] = []
    tracer = RecordingTracer()
    browser = Browser("phone")
    async with push_site(url, tracer=tracer, query_listeners=(queries.append,)) as site:
        await site.app.push.subscribe(site.ann, browser.data)
        with site.client.fake_http() as http:
            http.fake(browser.endpoint, _status(500))
            await site.app.notifications.send(site.ann, Shipped())
        with pytest.raises(Exception) as refused:
            await site.app.push.subscribe(site.ann, {**browser.data, "keys": {"auth": "secret"}})
        assert "phone-secret" not in repr(refused.value.__dict__) + str(refused.value)
    spans = [(span.attributes, [str(e) for e in span.exceptions]) for span in tracer.spans]
    assert any("push.example.net" in str(span) for span in spans)
    keys = browser.data["keys"]
    # httpx2 itself logs the address with the fake transport, see the test below for the real one.
    logs = "\n".join(r.getMessage() for r in caplog.records if r.name != "httpx2")
    for place in (logs, str(spans), str(queries)):
        for secret in ("phone-secret", keys["auth"], keys["p256dh"]):
            assert secret not in place


async def test_httpx2_logs_a_hidden_address_without_its_path(caplog: Any) -> None:
    class Pool:
        async def handle_async_request(self, request: Any) -> Any:
            assert request.url.target == b"/send/phone-secret?t=1"
            return httpcore2.Response(201, content=b"")

        async def aclose(self) -> None: ...

    caplog.set_level(logging.DEBUG)
    transport = PublicOnlyTransport(hide_urls=True)
    transport._pool = Pool()  # ty: ignore[invalid-assignment]
    async with httpx2.AsyncClient(transport=transport) as client:
        response = await client.post(f"{PUSH_SERVICE}/send/phone-secret?t=1")
    assert "phone-secret" not in caplog.text + str(response.request.url)
    assert PUSH_SERVICE in caplog.text
    with pytest.raises(ValueError, match="can't follow redirects"):
        Client().public_only(hide_urls=True).with_follow_redirects()


async def test_a_new_app_key_keeps_the_devices_until_it_is_dropped(url: str, caplog: Any) -> None:
    old, new = generate_key(), generate_key()
    browser = Browser("phone")
    async with push_site(url, {"APP_KEY": old}) as site:
        first = site.app.push.public_key
        await site.app.push.subscribe(site.ann, browser.data)
    async with push_site(url, {"APP_KEY": new, "APP_PREVIOUS_KEYS": old}) as site:
        assert site.app.push.public_key != first
        with site.client.fake_http() as http:
            http.fake(browser.endpoint, _status(201))
            await site.app.notifications.send(site.ann, Shipped())
            assert _sent(http)[0].headers["authorization"].endswith(f"k={first}")
            # The browser renews with the new key, or with the old one from an open page.
            await site.app.push.subscribe(site.ann, {**browser.data, "key": first})
            assert [row["server_key"] for row in await site.rows()] == [first]
            await site.app.push.subscribe(site.ann, browser.data)
            assert [row["server_key"] for row in await site.rows()] == [site.app.push.public_key]
    async with push_site(url, {"APP_KEY": old}) as site:
        with site.client.fake_http() as http:
            await site.app.notifications.send(site.ann, Shipped())
            http.assert_nothing_sent()
    assert "needs a former APP_KEY" in caplog.text


async def test_the_channel_keeps_the_contract_and_the_fake_records_it(url: str) -> None:
    async with push_site(url) as site:
        with site.client.fake_push() as push:
            await contract_notification_channel(
                PushNotificationChannel(site.app),
                notifiable=site.ann,
                notification=QueuedShipped(),
                verify_delivered=lambda: push.pushed(site.ann),
            )
            await site.app.notifications.send(site.ann, QueuedShipped())  # on the sync queue
            push.assert_count(2)
            push.assert_pushed_to(site.ann, lambda message: message.url == "/orders/1")
            push.assert_not_pushed_to(site.bob)
            with pytest.raises(AssertionError):
                push.assert_nothing_pushed()
            with pytest.raises(AssertionError):
                push.assert_pushed_to(site.bob)


async def test_another_notifiable_routes_to_a_user(url: str) -> None:
    async with push_site(url) as site:

        class Team:
            def route_notification_for(self, channel: str) -> Any:
                return site.ann if channel == "push" else None

        with site.client.fake_push() as push:
            await site.app.notifications.send(Team(), Shipped())
            push.assert_pushed_to(site.ann)


async def test_push_that_is_off_says_how_to_turn_it_on() -> None:
    app = App(Options(pwa=PWA()))
    async with app.scope():
        assert current_unit() is not None
        user = type("User", (), {"id": 1})()
        with pytest.raises(NotificationError, match=r"PWA\(push="):
            await app.notifications.send(user, Shipped())


def test_the_job_has_no_address_in_it() -> None:
    from push_helpers import Member, push_options

    app = App(push_options())
    member = Member(email="ann@shop.test", password="x")
    member.id = 1
    payload = PushNotificationChannel(app).prepare_queued(member, QueuedShipped())
    job = SendNotificationJob("push", payload["notification_type"], payload)
    assert set(json.loads(json.dumps(job.to_payload()))["payload"]) == {
        "user_key", "message", "notification_type", "job",
    }  # fmt: skip
    assert "ann@shop.test" not in str(payload)
