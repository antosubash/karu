"""Slot-backed Karu HTTP Request object with lazy input transforms and lifecycle hooks."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from starlette.datastructures import FormData, Headers, QueryParams, UploadFile

from karu._internal.errors import BadRequestError
from karu._internal.json import decode_json
from karu._internal.routepattern import normalize_uri
from karu.web.body import BoundedReceive, Limits
from karu.web.form import (
    coerce_raw_bytes,
    extract_hostname,
    lookup_dot,
    match_path_patterns,
    multidict_to_dict,
    parse_form_data,
    parse_path_int,
)
from karu.web.input import (
    InputTransform,
    apply_transforms,
    build_full_url_with_query,
    negotiate_media_type,
    parse_cookies,
)
from karu.web.proxy import ip_network as compute_ip_network

type LifecycleHook = Callable[[], Awaitable[Any] | Any]

__all__ = ["LifecycleHook", "Request"]


class Request:
    """Per-request view over an ASGI scope and streaming BoundedReceive."""

    __slots__ = (
        "_after_response", "_app", "_background_tasks", "_cookies", "_form_data",
        "_headers", "_host", "_ip", "_is_secure", "_json_loaded", "_json_only",
        "_json_value", "_limits", "_method", "_path", "_path_params", "_query_params",
        "_raw_path", "_raw_query", "_receive", "_route_name", "_route_pattern",
        "_scope", "_transforms",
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
    ) -> None:
        self._scope = scope
        self._receive = receive
        self._headers = headers
        self._ip = ip
        self._is_secure = is_secure
        self._host = host
        self._app = app
        self._limits = limits if limits is not None else Limits()
        self._method = str(scope.get("method", "GET")).upper()
        self._raw_path = coerce_raw_bytes(scope.get("raw_path"), str(scope.get("path", "/")))
        self._raw_query = coerce_raw_bytes(scope.get("query_string"), "")
        self._path = normalize_uri(path if path is not None else str(scope.get("path", "/")))
        self._cookies: dict[str, str] | None = None
        self._query_params: QueryParams | None = None
        self._path_params: dict[str, str] = {}
        self._route_name = self._route_pattern = ""
        self._json_only = self._json_loaded = False
        self._transforms: list[InputTransform] = []
        self._json_value: Any = None
        self._form_data: FormData | None = None
        self._after_response: list[LifecycleHook] = []
        self._background_tasks: list[LifecycleHook] = []

    @property
    def scope(self) -> Mapping[str, Any]:
        return self._scope

    @property
    def app(self) -> Any:
        return self._app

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
        return f"{'https' if self._is_secure else 'http'}://{self._host}"

    @property
    def full_url(self) -> str:
        return (
            f"{self.root}{self._path}?{self.query_string}"
            if self._raw_query
            else f"{self.root}{self._path}"
        )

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
            self._cookies = parse_cookies(self._headers.getlist("cookie"))
        return self._cookies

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
        limits: Limits | None = None,
        json_only: bool = False,
    ) -> None:
        self._route_name, self._route_pattern = name, pattern
        self._path_params, self._json_only = path_params, json_only
        if limits is not None:
            self._limits = limits
            cap = limits.uploads if self._content_type() == "multipart/form-data" else limits.body
            if cap is not None:
                self._receive.set_limit(cap)

    def _content_type(self) -> str:
        return self._headers.get("content-type", "").split(";", 1)[0].strip().lower()

    def path_value(self, name: str, default: str = "") -> str:
        return self._path_params.get(name, default)

    def path_int(self, name: str) -> int:
        return parse_path_int(self._path_params, name)

    def is_(self, *patterns: str) -> bool:
        return match_path_patterns(self._path, patterns)

    def full_url_with_query(self, overrides: Mapping[str, Any]) -> str:
        return build_full_url_with_query(self.full_url, self.query_params, overrides)

    def bearer_token(self) -> str | None:
        scheme, _, token = self._headers.get("authorization", "").partition(" ")
        return (token.strip() or None) if scheme.lower() == "bearer" else None

    def accepts(self, *types: str) -> bool:
        return self.prefers(*types) is not None

    def prefers(self, *types: str) -> str | None:
        return negotiate_media_type(self._headers.get("accept", ""), types)

    def wants_json(self) -> bool:
        accept = self._headers.get("accept", "")
        if not accept:
            return False
        if negotiate_media_type(accept, ("application/json", "text/html")) == "application/json":
            return True
        lowered = accept.lower()
        return "+json" in lowered or "application/json" in lowered

    def expects_json(self) -> bool:
        return (
            self._json_only
            or self._headers.get("x-requested-with", "").lower() == "xmlhttprequest"
            or self.wants_json()
        )

    def transform(self, fn: InputTransform) -> None:
        """Register a lazy (dot_path, value) input transform without reading the body."""
        self._transforms.append(fn)

    async def peek_body(self, limit: int = 65536) -> bytes:
        return await self._receive.peek(limit)

    async def body(self) -> bytes:
        return await self._receive.read_all()

    async def json(self) -> Any:
        if not self._json_loaded:
            raw = await self.body()
            if not raw:
                raise BadRequestError("Request body is empty.")
            try:
                parsed = decode_json(raw)
            except ValueError as exc:
                raise BadRequestError("Invalid JSON request body.") from exc
            self._json_value = apply_transforms(parsed, self._transforms)
            self._json_loaded = True
        return self._json_value

    async def form(self) -> FormData:
        if self._form_data is None:
            self._form_data = await parse_form_data(
                self._headers, self._receive, self._content_type(), self._limits, self._transforms
            )
        return self._form_data

    async def file(self, name: str) -> UploadFile | None:
        item = (await self.form()).get(name)
        return item if isinstance(item, UploadFile) else None

    async def files(self, name: str) -> list[UploadFile]:
        return [item for item in (await self.form()).getlist(name) if isinstance(item, UploadFile)]

    async def all_input(self) -> dict[str, Any]:
        merged = multidict_to_dict(list(self.query_params.multi_items()), self._transforms)
        ctype = self._content_type()
        if ctype == "application/json" or ctype.endswith("+json"):
            payload = await self.json()
            if isinstance(payload, Mapping):
                merged.update(payload)
        elif ctype in ("multipart/form-data", "application/x-www-form-urlencoded"):
            merged.update(multidict_to_dict(list((await self.form()).multi_items()), ()))
        return merged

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
        reporter = getattr(self._app, "error_reporter", None) if self._app is not None else None
        if reporter is not None and callable(getattr(reporter, "report", None)):
            with contextlib.suppress(Exception):
                await reporter.report(exc, **ctx)

    def pop_after_response(self) -> list[LifecycleHook]:
        hooks, self._after_response = self._after_response, []
        return hooks

    def pop_background_tasks(self) -> list[LifecycleHook]:
        tasks, self._background_tasks = self._background_tasks, []
        return tasks
