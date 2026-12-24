"""Tests for karu.inertia.live(), broadcast_live(), Reverb delivery, and useLiveProps."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from karu import Options, Routes
from karu import auth as karu_auth
from karu.app import App
from karu.broadcast import Channel, PrivateChannel, to_others
from karu.broadcast import routes as broadcast_routes
from karu.config.env import read_testing_env
from karu.crypt.encrypter import generate_key
from karu.inertia import (
    LIVE_EVENT_NAME,
    InertiaMiddleware,
    LiveProp,
    broadcast_live,
    live,
    render,
)
from karu.reverb import serve
from karu.routing import Router
from karu.session import EncryptCookies, MemorySessionStore, StartSession
from karu.testing import TestClient, fake_broadcast
from karu.web import json_response
from karu.web.request import Request
from karu.web.response import Response
from karu.web.websocket import WebSocket

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class _User:
    id: int
    name: str
    token: str | None = field(default=None)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return ""

    def remember_token(self) -> str | None:
        return self.token

    def set_remember_token(self, token: str | None) -> None:
        self.token = token


class _Users:
    def __init__(self) -> None:
        self.rows = {1: _User(1, "Ada"), 2: _User(2, "Linus")}

    async def find_by_id(self, user_id: int | str) -> _User | None:
        return self.rows.get(int(user_id))

    async def find_by_email(self, email: str) -> _User | None:
        return None

    async def find_by_remember_token(self, user_id: int | str, raw_token: str) -> _User | None:
        return None

    async def update_remember_token(self, user: _User, raw_token: str | None) -> None:
        return None


def _write_root_view(views_dir: Path) -> None:
    views_dir.mkdir(parents=True, exist_ok=True)
    (views_dir / "app.html").write_text(
        "<!doctype html><html><head>{{ inertia_head }}</head>"
        "<body>{{ inertia_body }}</body></html>",
        encoding="utf-8",
    )


def _make_app(
    tmp_path: Path,
    routes_web: Any,
    *,
    register_hook: Any = None,
    users: Any = None,
    env_extra: dict[str, str] | None = None,
) -> App:
    _write_root_view(tmp_path / "resources" / "views")
    (tmp_path / "public").mkdir(parents=True, exist_ok=True)
    env_values = {
        "APP_KEY": generate_key(),
        "APP_ENV": "testing",
        "SESSION_SECURE_COOKIE": "false",
    }
    if env_extra:
        env_values.update(env_extra)
    env = read_testing_env(env_values, root=tmp_path)
    return App(
        Options(
            env=env,
            routes=Routes(web=routes_web),
            register=register_hook,
            users=users,
            inertia_version="v1",
            session_store=MemorySessionStore(),
        )
    )


async def test_live_prop_initial_html_and_xhr_hydration_with_metadata(tmp_path: Path) -> None:
    async def load_metrics() -> dict[str, int]:
        return {"active": 7}

    def web(router: Router) -> None:
        async def dashboard(request: Request) -> Response:
            return await render(
                "Dashboard",
                {
                    "title": "Ops",
                    "metrics": live("metrics", load_metrics, throttle_ms=250),
                    "alerts": live(
                        [Channel("alerts"), PrivateChannel("ops.alerts")],
                        lambda: ["ok"],
                        event="ops.alert",
                    ),
                    "static_live": live("status", "green"),
                },
                request=request,
            )

        router.middleware(InertiaMiddleware()).get("/dashboard", dashboard)

    app = _make_app(tmp_path, web)
    async with TestClient(app) as client:
        html_resp = await client.get("/dashboard")
        html_resp.assert_ok()
        page_assert = (
            html_resp.assert_inertia("Dashboard")
            .where("title", "Ops")
            .where("metrics", {"active": 7})
            .where("alerts", ["ok"])
            .where("static_live", "green")
            .has_live("metrics", channel="metrics", event=LIVE_EVENT_NAME)
            .has_live("alerts", channel="private-ops.alerts", event="ops.alert")
            .has_live("static_live", channel="status", event=LIVE_EVENT_NAME)
        )
        assert page_assert.page["liveProps"] == {
            "metrics": {
                "channels": ["metrics"],
                "event": LIVE_EVENT_NAME,
                "throttleMs": 250,
            },
            "alerts": {
                "channels": ["alerts", "private-ops.alerts"],
                "event": "ops.alert",
                "throttleMs": 0,
            },
            "static_live": {
                "channels": ["status"],
                "event": LIVE_EVENT_NAME,
                "throttleMs": 0,
            },
        }

        xhr_resp = await client.inertia().get("/dashboard")
        xhr_resp.assert_ok()
        xhr_resp.assert_inertia("Dashboard").where("metrics.active", 7).has_live(
            "metrics", channel="metrics"
        )


async def test_live_prop_partial_reload_only_evaluates_requested_props(tmp_path: Path) -> None:
    calls: dict[str, int] = {"metrics": 0, "orders": 0, "summary": 0}

    async def load_metrics() -> int:
        calls["metrics"] += 1
        return calls["metrics"] * 10

    def load_orders() -> list[int]:
        calls["orders"] += 1
        return [calls["orders"]]

    def load_summary() -> str:
        calls["summary"] += 1
        return f"v{calls['summary']}"

    def web(router: Router) -> None:
        async def dashboard(request: Request) -> Response:
            return await render(
                "Dashboard",
                {
                    "metrics": live("metrics", load_metrics),
                    "orders": live("orders", load_orders, throttle_ms=100),
                    "summary": load_summary,
                },
                request=request,
            )

        router.middleware(InertiaMiddleware()).get("/dashboard", dashboard)

    app = _make_app(tmp_path, web)
    async with TestClient(app) as client:
        initial = await client.inertia().get("/dashboard")
        initial.assert_ok()
        initial.assert_inertia("Dashboard").where("metrics", 10).where("orders", [1]).where(
            "summary", "v1"
        )
        assert calls == {"metrics": 1, "orders": 1, "summary": 1}

        partial = await client.get(
            "/dashboard",
            headers={
                **client.inertia_headers(),
                "X-Inertia-Partial-Component": "Dashboard",
                "X-Inertia-Partial-Data": "metrics",
            },
        )
        partial.assert_ok()
        partial_inertia = (
            partial.assert_inertia("Dashboard")
            .where("metrics", 20)
            .missing("orders")
            .missing("summary")
            .has_live("metrics", channel="metrics")
            .has_live("orders", channel="orders")
        )
        assert partial_inertia.page["liveProps"]["orders"]["throttleMs"] == 100
        assert calls == {"metrics": 2, "orders": 1, "summary": 1}


async def test_broadcast_live_with_broadcast_fake(tmp_path: Path) -> None:
    def web(router: Router) -> None:
        async def notify(request: Request) -> Response:
            await broadcast_live("orders.42", props=["orders", "totals"])
            with to_others():
                await broadcast_live(
                    [PrivateChannel("orders.42"), "orders.42"],
                    event="orders.updated",
                )
            await broadcast_live("orders.42", except_socket_id="123.456")
            return json_response({"ok": True})

        router.post("/notify", notify)

    app = _make_app(tmp_path, web)
    async with TestClient(app) as client, fake_broadcast(client) as fake:
        resp = await client.post("/notify", headers={"X-Socket-ID": "999.111"})
        resp.assert_ok()

        first = fake.assert_broadcast(LIVE_EVENT_NAME, on="orders.42", times=2)[0]
        assert first.data == {"props": ["orders", "totals"]}
        assert first.except_socket is None

        custom = fake.assert_broadcast("orders.updated", on="private-orders.42", times=1)[0]
        assert custom.channels == ("private-orders.42", "orders.42")
        assert custom.data == {"props": None}
        assert custom.except_socket == "999.111"

        excluded = fake.assert_broadcast(
            LIVE_EVENT_NAME, on="orders.42", except_socket="123.456", times=1
        )[0]
        assert excluded.data == {"props": None}


async def test_broadcast_live_delivers_over_reverb_ws_with_private_auth(tmp_path: Path) -> None:
    store = MemorySessionStore()

    def web(router: Router) -> None:
        def group(g: Router) -> None:
            async def login(request: Request) -> Response:
                request.session.user_id = int(request.path_value("id"))
                return json_response({"ok": True})

            async def push(request: Request) -> Response:
                channel = request.path_value("channel")
                await broadcast_live(channel, props=["orders"])
                return json_response({"ok": True})

            async def ws_endpoint(ws: WebSocket) -> None:
                await serve(ws)

            g.get("/login/{id}", login)
            g.post("/push/{channel}", push)
            broadcast_routes(g)
            g.websocket("/app", ws_endpoint)

        router.middleware(EncryptCookies(), StartSession(store)).group(group)

    def register(reg: Any) -> None:
        reg.channel("private-orders.{user_id}", lambda _ws, user_id: karu_auth.id() == int(user_id))

    app = _make_app(tmp_path, web, register_hook=register, users=_Users())
    async with TestClient(app) as client:
        (await client.get("/login/1")).assert_ok()

        async with client.websocket("/app") as ws:
            established = await ws.receive_json()
            assert established["event"] == "karu:connection_established"
            socket_id = established["data"]["socket_id"]

            # Unauthorized private channel must be rejected.
            denied = await client.post(
                "/broadcasting/auth",
                json={"socket_id": socket_id, "channel_name": "private-orders.2"},
            )
            denied.assert_status(403)
            await ws.send_json({"event": "karu:subscribe", "data": {"channel": "private-orders.2"}})
            sub_err = await ws.receive_json()
            assert sub_err["event"] == "karu:subscription_error"
            assert sub_err["channel"] == "private-orders.2"

            # Authorized private channel receives inertia:live payload.
            auth_resp = await client.post(
                "/broadcasting/auth",
                json={"socket_id": socket_id, "channel_name": "private-orders.1"},
            )
            auth_resp.assert_ok()
            auth_token = auth_resp.json()["auth"]

            await ws.send_json(
                {
                    "event": "karu:subscribe",
                    "data": {"channel": "private-orders.1", "auth": auth_token},
                }
            )
            sub_ok = await ws.receive_json()
            assert sub_ok["event"] == "karu_internal:subscription_succeeded"
            assert sub_ok["channel"] == "private-orders.1"

            (await client.post("/push/private-orders.1")).assert_ok()
            delivered = await ws.receive_json()
            assert delivered["event"] == LIVE_EVENT_NAME
            assert delivered["channel"] == "private-orders.1"
            assert delivered["data"] == {"props": ["orders"]}


@pytest.mark.parametrize(
    "bad_channel",
    [
        "",
        "   ",
        "orders:42",
        "orders 42",
        "orders\n42",
        "orders\x0042",
        "a" * 201,
        [],
        ["valid", "bad:channel"],
    ],
)
def test_live_rejects_invalid_channel_names(bad_channel: Any) -> None:
    with pytest.raises(ValueError):
        live(bad_channel, lambda: 1)


@pytest.mark.parametrize(
    "bad_throttle",
    [-1, -100, float("nan"), float("inf"), float("-inf"), 1.5, True],
)
def test_live_rejects_invalid_throttle_ms(bad_throttle: Any) -> None:
    with pytest.raises(ValueError):
        live("metrics", lambda: 1, throttle_ms=bad_throttle)


@pytest.mark.parametrize("bad_event", ["", "   ", "bad\nevent", "bad\x00event"])
def test_live_rejects_invalid_event_name(bad_event: str) -> None:
    with pytest.raises(ValueError):
        live("metrics", lambda: 1, event=bad_event)


async def test_broadcast_live_rejects_invalid_inputs(tmp_path: Path) -> None:
    def web(router: Router) -> None:
        async def ping(_r: Request) -> Response:
            return json_response({"ok": True})

        router.get("/ping", ping)

    app = _make_app(tmp_path, web)
    async with TestClient(app), app.scope():
        with pytest.raises(ValueError):
            await broadcast_live("bad:channel")
        with pytest.raises(ValueError):
            await broadcast_live("")
        with pytest.raises(TypeError):
            await broadcast_live("orders", props="orders")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            await broadcast_live("orders", props=[""])


async def test_live_props_multi_app_isolation(tmp_path: Path) -> None:
    def make_routes(label: str) -> Any:
        def web(router: Router) -> None:
            async def page(request: Request) -> Response:
                return await render(
                    "Home",
                    {"feed": live(f"feed.{label}", lambda: label)},
                    request=request,
                )

            async def trigger(request: Request) -> Response:
                await broadcast_live(f"feed.{label}", props=["feed"])
                return json_response({"app": label})

            router.middleware(InertiaMiddleware()).get("/", page)
            router.post("/trigger", trigger)

        return web

    app_a = _make_app(tmp_path / "a", make_routes("a"))
    app_b = _make_app(tmp_path / "b", make_routes("b"))

    async with (
        TestClient(app_a) as client_a,
        TestClient(app_b) as client_b,
        fake_broadcast(client_a) as fake_a,
        fake_broadcast(client_b) as fake_b,
    ):
        (await client_a.inertia().get("/")).assert_inertia("Home").where("feed", "a").has_live(
            "feed", channel="feed.a"
        )
        (await client_b.inertia().get("/")).assert_inertia("Home").where("feed", "b").has_live(
            "feed", channel="feed.b"
        )

        (await client_a.post("/trigger")).assert_ok()
        fake_a.assert_broadcast(LIVE_EVENT_NAME, on="feed.a", times=1)
        fake_b.assert_nothing_broadcast()


async def test_broadcast_live_is_sequenced_and_replayed_with_history(tmp_path: Path) -> None:
    def web(router: Router) -> None:
        async def push(_r: Request) -> Response:
            await broadcast_live("orders", props=["orders"])
            return json_response({"ok": True})

        async def ws_endpoint(ws: WebSocket) -> None:
            await serve(ws)

        router.post("/push", push)
        router.websocket("/app", ws_endpoint)

    app = _make_app(tmp_path, web, env_extra={"BROADCAST_HISTORY": "10"})
    async with TestClient(app) as client:
        async with client.websocket("/app") as ws1:
            established1 = await ws1.receive_json()
            assert established1["event"] == "karu:connection_established"

            await ws1.send_json({"event": "karu:subscribe", "data": {"channel": "orders"}})
            sub1 = await ws1.receive_json()
            assert sub1["event"] == "karu_internal:subscription_succeeded"

            (await client.post("/push")).assert_ok()
            delivered = await ws1.receive_json()
            assert delivered["event"] == LIVE_EVENT_NAME
            assert delivered["channel"] == "orders"
            assert delivered["data"] == {"props": ["orders"]}
            assert isinstance(delivered.get("seq"), int)
            assert delivered["seq"] >= 1

        async with client.websocket("/app") as ws2:
            established2 = await ws2.receive_json()
            assert established2["event"] == "karu:connection_established"

            await ws2.send_json(
                {
                    "event": "karu:subscribe",
                    "data": {"channel": "orders", "since_seq": delivered["seq"] - 1},
                }
            )
            sub2 = await ws2.receive_json()
            assert sub2["event"] == "karu_internal:subscription_succeeded"

            replayed = await ws2.receive_json()
            assert replayed["event"] == LIVE_EVENT_NAME
            assert replayed["channel"] == "orders"
            assert replayed["data"] == {"props": ["orders"]}
            assert replayed["seq"] == delivered["seq"]


def test_assertable_inertia_has_live_rejects_string_channels() -> None:
    from karu.testing._inertia import AssertableInertia

    page = {
        "component": "Orders",
        "props": {},
        "liveProps": {"orders": {"channels": "orders.42", "event": LIVE_EVENT_NAME}},
    }
    with pytest.raises(AssertionError):
        AssertableInertia(page).has_live("orders", channel="orders")


def test_use_live_props_hook_identical_in_starter_and_template() -> None:
    starter_hook = REPO_ROOT / "starter" / "resources" / "js" / "hooks" / "useLiveProps.ts"
    template_hook = (
        REPO_ROOT
        / "packages"
        / "karu"
        / "src"
        / "karu"
        / "_starter_template"
        / "resources"
        / "js"
        / "hooks"
        / "useLiveProps.ts"
    )
    assert starter_hook.is_file()
    assert template_hook.is_file()
    assert starter_hook.read_text(encoding="utf-8") == template_hook.read_text(encoding="utf-8")
    assert isinstance(live("orders", 1), LiveProp)
