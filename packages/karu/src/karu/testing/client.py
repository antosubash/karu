"""Tier-1 HTTP TestClient with explicit App lifespan entry and clock-aware cookie expiry."""

from __future__ import annotations

import contextvars
import warnings
from collections.abc import Mapping, MutableMapping, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from datetime import datetime
from typing import Any, Never, Self

import httpx2

from karu._internal.clock import FrozenClock
from karu._internal.scope import UnitScope
from karu.app import App
from karu.config.env import Env
from karu.config.models import Config
from karu.options import Options
from karu.session.session import SESSION_SNAPSHOT_SCOPE_KEY
from karu.testing._app import build_test_app
from karu.testing._client_extras import ClientExtrasMixin
from karu.testing._client_fakes import ClientFakesMixin
from karu.testing._cookies import (
    CookieKey,
    ScopedCookieJar,
    build_request_with_cookies,
    clear_matching_expiries,
    parse_cookie_expiry_updates,
    prune_expired_cookie_jar,
)
from karu.testing._fakes import track
from karu.testing._helpers import (
    JSON_UNSET,
    build_post_json_kwargs,
    fake_file,
    fake_image,
    refuse_positional_body,
)
from karu.testing._modes import ClientModes
from karu.testing._secure_context import insecure_secure_cookie_name
from karu.testing.command import CommandTester
from karu.testing.refresh import RefreshDatabase
from karu.testing.refresh import seed_once as _seed_once
from karu.testing.web import TestResponse

__all__ = ["TestClient", "fake_file", "fake_image"]


class TestClient(ClientModes, ClientExtrasMixin, ClientFakesMixin):
    """Async HTTP test client managing App lifespan, FrozenClock, and cookie expiration."""

    __test__ = False

    def __init__(
        self,
        options_or_app: Options | App,
        *,
        env: Mapping[str, str] | None = None,
        base_url: str = "http://localhost",
    ) -> None:
        self._app = build_test_app(options_or_app, env)

        self._base_url = base_url
        self._original_clock = self._app.clock
        self._clock = self._app.clock if isinstance(self._app.clock, FrozenClock) else FrozenClock()
        self._app.set_clock(self._clock)
        self._cookies = httpx2.Cookies(ScopedCookieJar())
        self._cookie_expiries: dict[CookieKey, datetime] = {}
        self._warned_secure: set[str] = set()
        self._pending_fakes: list[Any] = []
        self._http: httpx2.AsyncClient | None = None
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
        clear_matching_expiries(self._cookie_expiries, name, domain, path)

    def clear_cookies(self) -> None:
        self._cookies.clear()
        if self._http is not None:
            self._http.cookies.clear()
        self._cookie_expiries.clear()

    async def tick(self, name: str) -> None:
        """Run the named registered Tick once inside an app scope (ticks never autostart here)."""
        self._require_fakes_entered()
        await self._app.run_tick(name)

    def config(self) -> Config:
        return self._app.config

    def env(self) -> Env:
        return self._app.env

    def get_route(self, name: str, *params: Any, **named: Any) -> str:
        return self._app.url_for(name, *params, **named)

    async def wait_background(self, timeout: float | None = None) -> bool:
        return await self._app.wait_background(timeout=timeout)

    def scope(self, *, with_finish: bool = True) -> AbstractAsyncContextManager[UnitScope]:
        self._require_fakes_entered()
        return self._app.scope(with_finish=with_finish)

    def command(self) -> CommandTester:
        self._require_fakes_entered()
        return CommandTester(self._app)

    def refresh_database(
        self,
        *,
        seed: bool = False,
        statement_savepoints: bool = True,
        fresh: bool = False,
        scope: bool = True,
    ) -> RefreshDatabase:
        """Roll back each test; also binds ``client.scope()`` for model calls in the block."""
        self._require_fakes_entered()  # ``seed=True`` runs seeders
        refresh = RefreshDatabase(
            self,
            seed=seed,
            statement_savepoints=statement_savepoints,
            fresh=fresh,
            scope=scope,
        )
        return track(self, refresh, "refresh_database")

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

        transport = httpx2.ASGITransport(app=self._asgi_entry)
        http_client = httpx2.AsyncClient(
            transport=transport,
            base_url=self._base_url,
            cookies=self._cookies.jar,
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
        if exc_type is None:  # a fake that nothing ran after: don't let the test pass unnoticed
            self._require_fakes_entered()

    async def _asgi_entry(self, scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        scope_type = scope.get("type")
        if scope_type in ("http", "websocket"):
            self._apply_request_modes(scope)
        if scope_type == "http":
            sink = self._session_sink_var.get()
            if sink is not None:
                scope[SESSION_SNAPSHOT_SCOPE_KEY] = sink
        await self._app(scope, receive, send)

    def _require_http(self) -> httpx2.AsyncClient:
        if self._http is None:
            raise RuntimeError("TestClient must be used inside `async with TestClient(...) as c:`.")
        return self._http

    def _prune_expired_cookies(self) -> None:
        prune_expired_cookie_jar(
            self._cookie_expiries, self._require_http().cookies.jar, self._clock.now()
        )

    def _record_cookie_expiries(self, response: httpx2.Response) -> None:
        now = self._clock.now()
        for resp in (*response.history, response):
            try:
                req_url = resp.request.url
            except RuntimeError:
                req_url = httpx2.URL(self._base_url)
            for header_val in resp.headers.get_list("set-cookie"):
                self._warn_dropped_secure_cookie(header_val, req_url)
                for key, expires_at in parse_cookie_expiry_updates(header_val, now, req_url):
                    if expires_at is None:
                        self._cookie_expiries.pop(key, None)
                    else:
                        self._cookie_expiries[key] = expires_at

    def _warn_dropped_secure_cookie(self, header_val: str, req_url: httpx2.URL) -> None:
        name = insecure_secure_cookie_name(header_val, req_url)
        if name is None or name in self._warned_secure:
            return
        self._warned_secure.add(name)
        warnings.warn(
            f"TestClient received Secure cookie {name!r} over plain http://{req_url.host}; it "
            "will not be sent back (only localhost/loopback hosts count as secure over http). "
            "Use base_url='https://...' or 'http://localhost', or SESSION_SECURE_COOKIE=false.",
            UserWarning,
            stacklevel=4,
        )

    async def request(self, method: str, url: str, **kwargs: Any) -> TestResponse:
        client = self._require_http()
        self._require_fakes_entered()
        self._prune_expired_cookies()
        req_cookies = kwargs.pop("cookies", None)
        sink: dict[str, Any] = {}
        token = self._session_sink_var.set(sink)
        try:
            if req_cookies:
                send_kwargs = {
                    k: kwargs.pop(k) for k in ("auth", "follow_redirects") if k in kwargs
                }
                req = build_request_with_cookies(client, method, url, req_cookies, kwargs)
                response = await client.send(req, **send_kwargs)
            else:
                response = await client.request(method, url, **kwargs)
        finally:
            self._session_sink_var.reset(token)
        self._record_cookie_expiries(response)
        raw_session = sink.get("data")
        session_data = raw_session if isinstance(raw_session, Mapping) else None
        return TestResponse(
            response, session_data=session_data, hint=self._acting_as_hint(response.status_code)
        )

    async def get(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, *body: Never, **kwargs: Any) -> TestResponse:
        refuse_positional_body("post", body)
        return await self.request("POST", url, **kwargs)

    async def post_json(self, url: str, data: Any = JSON_UNSET, **kwargs: Any) -> TestResponse:
        """POST JSON via ``data`` or ``json=`` (``None`` -> ``null``, omitted -> ``{}``)."""
        return await self.post(url, **build_post_json_kwargs(data, kwargs))

    async def put(self, url: str, *body: Never, **kwargs: Any) -> TestResponse:
        refuse_positional_body("put", body)
        return await self.request("PUT", url, **kwargs)

    async def put_json(self, url: str, data: Any = JSON_UNSET, **kwargs: Any) -> TestResponse:
        """PUT JSON via ``data`` or ``json=`` (``None`` -> ``null``, omitted -> ``{}``)."""
        return await self.put(url, **build_post_json_kwargs(data, kwargs))

    async def patch(self, url: str, *body: Never, **kwargs: Any) -> TestResponse:
        refuse_positional_body("patch", body)
        return await self.request("PATCH", url, **kwargs)

    async def patch_json(self, url: str, data: Any = JSON_UNSET, **kwargs: Any) -> TestResponse:
        """PATCH JSON via ``data`` or ``json=`` (``None`` -> ``null``, omitted -> ``{}``)."""
        return await self.patch(url, **build_post_json_kwargs(data, kwargs))

    async def delete(self, url: str, *body: Never, **kwargs: Any) -> TestResponse:
        refuse_positional_body("delete", body)
        return await self.request("DELETE", url, **kwargs)

    async def delete_json(self, url: str, data: Any = JSON_UNSET, **kwargs: Any) -> TestResponse:
        """DELETE JSON via ``data`` or ``json=`` (omitted sends no body unless ``json=`` given)."""
        return await self.delete(
            url, **build_post_json_kwargs(data, kwargs, default_empty_object=False)
        )

    async def options(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("OPTIONS", url, **kwargs)

    async def head(self, url: str, **kwargs: Any) -> TestResponse:
        return await self.request("HEAD", url, **kwargs)
