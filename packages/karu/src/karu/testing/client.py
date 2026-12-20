"""Tier-1 HTTP TestClient with explicit App lifespan entry and clock-aware cookie expiry."""

from __future__ import annotations

import contextvars
import dataclasses
from collections.abc import Mapping, MutableMapping, Sequence
from contextlib import AbstractAsyncContextManager, AbstractContextManager, AsyncExitStack
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from http.cookies import SimpleCookie
from typing import Any, Self

import httpx

from karu._internal.clock import FrozenClock, ensure_utc
from karu._internal.scope import UnitScope
from karu.app import App
from karu.config.env import Env, read_testing_env
from karu.config.models import Config
from karu.options import Options
from karu.session.session import SESSION_SNAPSHOT_SCOPE_KEY
from karu.testing._helpers import PrecognitionClient, fake_file, fake_image, merge_cookie_header
from karu.testing.command import CommandTester
from karu.testing.event import EventFake
from karu.testing.httpclient import HttpFake
from karu.testing.mail import MailFake
from karu.testing.process import ProcessFake
from karu.testing.queue import QueueFake
from karu.testing.refresh import RefreshDatabase
from karu.testing.refresh import seed_once as _seed_once
from karu.testing.storage import StorageFake
from karu.testing.web import TestResponse

__all__ = ["TestClient", "fake_file", "fake_image"]


def _parse_cookie_expiry(
    raw_header: str, now: datetime
) -> list[tuple[tuple[str, str, str], datetime]]:
    parsed: list[tuple[tuple[str, str, str], datetime]] = []
    jar = SimpleCookie()
    jar.load(raw_header)
    for name, morsel in jar.items():
        domain = morsel["domain"].strip().lower()
        path = morsel["path"].strip() or "/"
        key = (name, domain, path)
        max_age = morsel["max-age"].strip()
        expires = morsel["expires"].strip()
        if max_age:
            try:
                parsed.append((key, now + timedelta(seconds=int(max_age))))
                continue
            except ValueError:
                pass
        if expires:
            try:
                parsed.append((key, ensure_utc(parsedate_to_datetime(expires))))
            except (TypeError, ValueError):
                continue
    return parsed


class TestClient:
    """Async HTTP test client managing App lifespan, FrozenClock, and cookie expiration."""

    __test__ = False

    def __init__(
        self,
        options_or_app: Options | App,
        *,
        env: Mapping[str, str] | None = None,
        base_url: str = "http://localhost",
    ) -> None:
        if isinstance(options_or_app, App):
            if env is not None:
                raise TypeError("env overrides cannot be passed alongside an existing App.")
            self._app = options_or_app
        else:
            opts = options_or_app
            if opts.env is None:
                opts = dataclasses.replace(opts, env=read_testing_env(env))
            elif env:
                merged = opts.env.as_dict()
                merged.update(env)
                opts = dataclasses.replace(opts, env=Env(merged, root=opts.env.root))
            self._app = App(opts)

        self._base_url = base_url
        self._original_clock = self._app.clock
        self._clock = self._app.clock if isinstance(self._app.clock, FrozenClock) else FrozenClock()
        self._app.set_clock(self._clock)
        self._cookies = httpx.Cookies()
        self._cookie_expiries: dict[tuple[str, str, str], datetime] = {}
        self._http: httpx.AsyncClient | None = None
        self._stack: AsyncExitStack | None = None
        self._session_sink_var: contextvars.ContextVar[dict[str, Any] | None] = (
            contextvars.ContextVar("karu_test_session_sink", default=None)
        )

    @property
    def app(self) -> App:
        return self._app

    @property
    def cookies(self) -> dict[str, str]:
        """Return a snapshot mapping of cookie names to values from the client jar."""
        if self._http is not None:
            self._prune_expired_cookies()
            jar = self._http.cookies.jar
        else:
            jar = self._cookies.jar
        return {c.name: c.value for c in jar if c.value is not None}

    def set_cookie(self, name: str, value: str, *, domain: str = "", path: str = "/") -> None:
        (self._http.cookies if self._http is not None else self._cookies).set(
            name, value, domain=domain, path=path
        )

    def clear_cookies(self) -> None:
        (self._http.cookies if self._http is not None else self._cookies).clear()
        self._cookie_expiries.clear()

    def config(self) -> Config:
        return self._app.config

    def env(self) -> Env:
        return self._app.env

    def get_route(self, name: str, *params: Any, **named: Any) -> str:
        return self._app.url_for(name, *params, **named)

    def travel(self, delta_or_dt: timedelta | datetime) -> datetime:
        return self._clock.travel(delta_or_dt)

    def freeze_time(self, dt: datetime | None = None) -> datetime:
        return self._clock.freeze(dt)

    async def wait_background(self, timeout: float | None = None) -> bool:
        return await self._app.wait_background(timeout=timeout)

    def scope(self, *, with_finish: bool = True) -> AbstractAsyncContextManager[UnitScope]:
        return self._app.scope(with_finish=with_finish)

    def command(self) -> CommandTester:
        return CommandTester(self._app)

    def fake_events(self, *, except_: Sequence[type[Any]] = ()) -> EventFake:
        return EventFake(self._app.events, except_=except_)

    def fake_queue(self) -> QueueFake:
        return QueueFake(self._app.queue)

    def fake_disk(self, name: str = "local") -> StorageFake:
        return self._app.storage.fake(name)

    def fake_http(self) -> HttpFake:
        return HttpFake()

    def fake_process(self) -> ProcessFake:
        return ProcessFake()

    def fake_mail(self) -> MailFake:
        return MailFake(self._app.mail)

    def lottery(self, sequence: Sequence[bool]) -> AbstractContextManager[None]:
        from karu.lottery import fix

        return fix(sequence)

    def refresh_database(
        self,
        *,
        seed: bool = False,
        statement_savepoints: bool = True,
    ) -> RefreshDatabase:
        return RefreshDatabase(
            self,
            seed=seed,
            statement_savepoints=statement_savepoints,
        )

    async def seed_once(
        self,
        *,
        seeders: Sequence[Any] | None = None,
        mute_events: bool = False,
    ) -> list[str]:
        return await _seed_once(self, seeders=seeders, mute_events=mute_events)

    async def __aenter__(self) -> Self:
        stack = AsyncExitStack()
        await stack.enter_async_context(self._app)

        async def _capture_asgi(scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
            sink = self._session_sink_var.get()
            if sink is not None and scope.get("type") == "http":
                scope[SESSION_SNAPSHOT_SCOPE_KEY] = sink
            await self._app(scope, receive, send)

        transport = httpx.ASGITransport(app=_capture_asgi)
        http_client = httpx.AsyncClient(
            transport=transport,
            base_url=self._base_url,
            cookies=self._cookies,
            follow_redirects=False,
        )
        await stack.enter_async_context(http_client)
        self._stack = stack
        self._http = http_client
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._app.set_clock(self._original_clock)
        if self._stack is not None:
            stack, self._stack = self._stack, None
            self._http = None
            await stack.aclose()

    def _require_http(self) -> httpx.AsyncClient:
        if self._http is None:
            raise RuntimeError("TestClient must be used inside `async with TestClient(...) as c:`.")
        return self._http

    def _prune_expired_cookies(self) -> None:
        now = self._clock.now()
        expired_keys = [k for k, exp in self._cookie_expiries.items() if exp <= now]
        jar = self._require_http().cookies.jar
        for name, domain, path in expired_keys:
            self._cookie_expiries.pop((name, domain, path), None)
            for cookie in list(jar):
                c_dom = (cookie.domain or "").strip().lower()
                c_path = cookie.path or "/"
                dom_matches = not domain or c_dom == domain or c_dom.endswith(f".{domain}")
                if cookie.name == name and dom_matches and c_path == path:
                    jar.clear(cookie.domain, cookie.path, cookie.name)

    def _record_cookie_expiries(self, response: httpx.Response) -> None:
        now = self._clock.now()
        for header_val in response.headers.get_list("set-cookie"):
            for key, expires_at in _parse_cookie_expiry(header_val, now):
                self._cookie_expiries[key] = expires_at

    async def request(self, method: str, url: str, **kwargs: Any) -> TestResponse:
        client = self._require_http()
        self._prune_expired_cookies()
        if req_cookies := kwargs.pop("cookies", None):
            kwargs["headers"] = merge_cookie_header(
                self.cookies, kwargs.get("headers"), req_cookies
            )
        sink: dict[str, Any] = {}
        token = self._session_sink_var.set(sink)
        try:
            response = await client.request(method, url, **kwargs)
        finally:
            self._session_sink_var.reset(token)
        self._record_cookie_expiries(response)
        raw_session = sink.get("data")
        session_data = raw_session if isinstance(raw_session, Mapping) else None
        return TestResponse(response, session_data=session_data)

    async def get(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("POST", url, **kwargs)

    async def put(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("PUT", url, **kwargs)

    async def patch(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("PATCH", url, **kwargs)

    async def delete(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("DELETE", url, **kwargs)

    async def options(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("OPTIONS", url, **kwargs)

    async def head(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("HEAD", url, **kwargs)

    def with_precognition(
        self, validate_only: str | Sequence[str] | None = None
    ) -> PrecognitionClient:
        return PrecognitionClient(self, validate_only)

    def inertia_headers(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        """Return Inertia request headers matching the app's current asset version."""
        headers: dict[str, str] = {"X-Inertia": "true"}
        version = self._app.inertia.version()
        if version:
            headers["X-Inertia-Version"] = version
        if extra:
            headers.update(extra)
        return headers
