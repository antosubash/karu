"""Slot-backed Karu HTTP Request object with lazy input transforms and lifecycle hooks."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any, overload

from starlette.datastructures import FormData, Headers, QueryParams, UploadFile
from starlette.requests import cookie_parser

from karu._internal.routepattern import normalize_path
from karu.web._request_ext import RequestExtMixin, UnreadOnShareable
from karu.web.body import BoundedReceive, Limits
from karu.web.form import (
    coerce_raw_bytes,
    coerce_raw_path,
    decode_request_json,
    extract_hostname,
    form_uploads,
    is_blank_file,
    lookup_dot,
    match_path_patterns,
    merge_request_input,
    parse_form_data,
    parse_path_int,
    parse_query_int,
    report_request_error,
    route_body_limit,
)
from karu.web.input import (
    InputTransform,
    build_full_url_with_query,
    expects_json_request,
    extract_bearer_token,
    format_full_url,
    format_request_root,
    is_json_media_type,
    media_type,
    negotiate_media_type,
    wants_json_accept,
)
from karu.web.proxy import ip_network as compute_ip_network

type LifecycleHook = Callable[[], Awaitable[Any] | Any]

__all__ = ["LifecycleHook", "Request"]


_DEFAULT_LIMITS = Limits()


class Request(RequestExtMixin):
    """Per-request view over an ASGI scope and streaming BoundedReceive."""

    __slots__ = (
        "_content_type", "_exchange", "_headers", "_host", "_ip", "_is_secure", "_json_loaded",
        "_json_only", "_json_value", "_limits", "_method", "_path", "_path_params",
        "_query_params", "_raw_path", "_raw_query", "_receive", "_route_domain", "_route_name",
        "_route_pattern", "_scope", "_transforms",
    )  # fmt: skip

    def __init__(
        self,
        scope: Mapping[str, Any],
        receive: BoundedReceive,
        *,
        headers: Headers,
        ip: str,
        is_secure: bool,
        host: str,
        app: Any = None,
        limits: Limits | None = None,
        path: str | None = None,
        request_id: str = "",
        json_only: bool = False,
    ) -> None:
        self._scope = scope
        self._receive = receive
        self._headers = headers
        self._content_type: str | None = None
        self._exchange: Any = None
        self._ip = ip
        self._is_secure = is_secure
        self._host = host
        self._app = app
        self._request_id = request_id
        self._limits = limits if limits is not None else _DEFAULT_LIMITS
        self._method = str(scope.get("method", "GET")).upper()
        self._raw_path = coerce_raw_path(scope.get("raw_path"), str(scope.get("path", "/")))
        self._raw_query = coerce_raw_bytes(scope.get("query_string"), "")
        self._path = normalize_path(path if path is not None else str(scope.get("path", "/")))
        self._cookies: dict[str, str] | None = None
        self._query_params: QueryParams | None = None
        self._path_params: dict[str, str] = {}
        self._route_name = self._route_pattern = self._route_domain = ""
        self._error_views = ""
        self._json_only = json_only
        self._json_loaded = self._precognitive = self._is_shareable = False
        self._reason: str | None = None
        self._session: Any = None
        self._vary: tuple[str, ...] = ()
        self._transforms: list[InputTransform] = []
        self._json_value: Any = None
        self._form_data: FormData | None = None
        self._after_response: list[LifecycleHook] = []
        self._background_tasks: list[LifecycleHook] = []

    @property
    def scope(self) -> Mapping[str, Any]:
        return self._scope

    @property
    def method(self) -> str:
        return self._method

    @property
    def path(self) -> str:
        return self._path

    @property
    def raw_path(self) -> bytes:
        return self._raw_path

    @property
    def raw_query(self) -> bytes:
        return self._raw_query

    @property
    def query_string(self) -> str:
        return self._raw_query.decode("latin-1")

    @property
    def root(self) -> str:
        return format_request_root(self._is_secure, self._host)

    @property
    def full_url(self) -> str:
        """Return the URL as sent: still percent-encoded, so it is safe in a ``Location``."""
        return format_full_url(self.root, self._raw_path.decode("latin-1"), self.query_string)

    @property
    def is_inertia(self) -> bool:
        """Whether Inertia's client sent this request (``X-Inertia: true``)."""
        return self._headers.get("x-inertia", "").lower() == "true"

    @property
    def host(self) -> str:
        return self._host

    @property
    def hostname(self) -> str:
        return extract_hostname(self._host)

    @property
    def is_secure(self) -> bool:
        return self._is_secure

    @property
    def ip(self) -> str:
        return self._ip

    @property
    def ip_network(self) -> str:
        return compute_ip_network(self._ip)

    @property
    def headers(self) -> Headers:
        return self._headers

    @property
    def cookies(self) -> dict[str, str]:
        if self._cookies is None:
            self._cookies = self.sent_cookies()
        return self._cookies

    def sent_cookies(self) -> dict[str, str]:
        """The cookies as the browser sent them, also those ``EncryptCookies`` can't decrypt."""
        return cookie_parser("; ".join(self._headers.getlist("cookie")))

    @property
    def query_params(self) -> QueryParams:
        if self._query_params is None:
            self._query_params = QueryParams(self._raw_query)
        return self._query_params

    @property
    def path_params(self) -> dict[str, str]:
        return self._path_params

    @property
    def route_name(self) -> str:
        return self._route_name

    @property
    def route_pattern(self) -> str:
        return self._route_pattern

    @property
    def route_domain(self) -> str:
        """The ``domain(...)`` of the matched route, or "" when it answers on any host."""
        return self._route_domain

    @property
    def limits(self) -> Limits:
        return self._limits

    @property
    def disconnected(self) -> asyncio.Event:
        return self._receive.disconnected

    def set_method(self, method: str) -> None:
        self._method = method.upper()

    def set_route_info(
        self,
        *,
        name: str,
        pattern: str,
        path_params: dict[str, str],
        domain: str = "",
        limits: Limits | None = None,
        json_only: bool | None = None,
        precognitive: bool = False,
        error_views: str = "",
    ) -> None:
        """Record the matched route and enforce its body limits before the body is read.

        ``json_only=None`` keeps what the API prefix decided.
        """
        self._route_name, self._route_pattern, self._path_params = name, pattern, path_params
        self._route_domain, self._precognitive = domain, precognitive
        self._error_views = error_views
        if json_only is not None:
            self._json_only = json_only
        cap = None
        if limits is not None:
            self._limits = limits
            cap = route_body_limit(limits, self.content_type)
        if cap is not None:
            self._receive.set_limit(cap)
        else:
            self._receive.check_limit()

    def make_shareable(self, headers: Headers) -> None:
        """Go on with ``headers``, the ones that don't tell visitors apart, and no cookies."""
        self._is_shareable = True
        # Such as from SetLocale in the global stack, which ran before the route was known.
        self._vary = tuple(h for h in self._vary if not isinstance(h, UnreadOnShareable))
        self._headers, self._cookies, self._content_type = headers, {}, None
        self._scope = {**self._scope, "headers": headers.raw}

    @property
    def content_type(self) -> str:
        """Lowercase media type of the request body, without parameters."""
        if self._content_type is None:
            self._content_type = media_type(self._headers)
        return self._content_type

    @property
    def is_json(self) -> bool:
        """True when the body is declared as JSON (``application/json`` or ``*/*+json``)."""
        return is_json_media_type(self.content_type)

    def path_value(self, name: str, default: str = "") -> str:
        return self._path_params.get(name, default)

    def path_int(self, name: str) -> int:
        return parse_path_int(self._path_params, name)

    @overload
    def query_int(self, name: str, default: int) -> int: ...
    @overload
    def query_int(self, name: str, default: None = None) -> int | None: ...

    def query_int(self, name: str, default: int | None = None) -> int | None:
        """Return ``?name=`` as an integer; anything else than a whole number is a ``400``."""
        return parse_query_int(self.query_params, name, default)

    def is_(self, *patterns: str) -> bool:
        return match_path_patterns(self._path, patterns)

    def full_url_with_query(self, overrides: Mapping[str, Any]) -> str:
        return build_full_url_with_query(self.full_url, self.query_params, overrides)

    def bearer_token(self) -> str | None:
        return extract_bearer_token(self._headers.get("authorization", ""))

    def accepts(self, *types: str) -> bool:
        return self.prefers(*types) is not None

    def prefers(self, *types: str) -> str | None:
        return negotiate_media_type(self._headers.get("accept", ""), types)

    def wants_json(self) -> bool:
        return wants_json_accept(self._headers.get("accept", ""))

    def expects_json(self) -> bool:
        return expects_json_request(
            self._json_only,
            self._headers.get("x-requested-with", ""),
            self._headers.get("accept", ""),
            is_inertia=self.is_inertia,
        )

    def transform(self, fn: InputTransform) -> None:
        """Register a lazy (dot_path, value) input transform without reading the body."""
        self._transforms.append(fn)

    async def peek_body(self, limit: int = 65536) -> bytes:
        return await self._receive.peek(limit)

    async def body(self) -> bytes:
        return await self._receive.read_all()

    def stream(self) -> AsyncIterator[bytes]:
        return self._receive.iter_chunks()

    def stream_limited(self, max_bytes: int) -> AsyncIterator[bytes]:
        self._receive.set_limit(min(self._receive.max_bytes, max_bytes))
        return self._receive.iter_chunks()

    async def json(self) -> Any:
        if not self._json_loaded:
            self._json_value = await decode_request_json(self.body, self._transforms, self._limits)
            self._json_loaded = True
        return self._json_value

    async def form(self) -> FormData:
        if self._form_data is None:
            self._form_data = await parse_form_data(
                self._headers, self._receive, self.content_type, self._limits, self._transforms
            )
        return self._form_data

    async def file(self, name: str) -> UploadFile | None:
        """Return an uploaded file, or ``None`` when there is none or its input was left empty."""
        form = await self.form()
        plain = [item for item in form.getlist(name) if isinstance(item, UploadFile)]
        # Of a repeated plain key the last one counts, and before any with brackets.
        uploads = [*reversed(plain), *form_uploads(form, name)]
        return next((item for item in uploads if not is_blank_file(item)), None)

    async def files(self, name: str) -> list[UploadFile]:
        return form_uploads(await self.form(), name)

    async def all_input(self) -> dict[str, Any]:
        return await merge_request_input(
            self.query_params,
            self.content_type,
            self._transforms,
            self._json_input,
            self.form,
            self._limits,
        )

    async def _json_input(self) -> Any:
        return await self.json() if await self.body() else {}  # no body is no input, not a 400

    async def input(self, key: str, default: Any = None) -> Any:
        return lookup_dot(await self.all_input(), key, default)

    def after_response(self, fn: LifecycleHook) -> None:
        self._after_response.append(fn)

    def background(self, fn: LifecycleHook) -> None:
        hook = getattr(self._app, "background", None) if self._app is not None else None
        if callable(hook):
            hook(fn)
        else:
            self._background_tasks.append(fn)

    async def report(self, exc: BaseException, **ctx: Any) -> None:
        await report_request_error(self._app, exc, ctx)
